"""Turns the Sysmon log a guest exports (`sysmon/sysmon.xml`) into process, file, registry and
network events.

The log is read twice and never held whole: a first pass collects the process creations (EID 1) to
learn the sample's process tree, a second judges each event (`app.ingest.sysmon_noise`) and keeps
the sample's. Only those are buffered, to emit them oldest first: the guest's exporter writes
oldest first, CAPE's own newest first, and the rest of the pipeline sorts by time anyway.

Times: `UtcTime` is the guest's clock, brought to true UTC with the offset capemon's times get.
Event ids follow the position of the record in the file, so they do not move when a noise rule
changes. Rules and mapping: docs/specs/data-model.md, "Sysmon".
"""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.ingest.capemon_calls import calls_in_sequence_order, read_processes
from app.ingest.capemon_rules import created_children
from app.ingest.clock import analysis_clock_offset
from app.ingest.ecs import EventFactory, Phase, SourceRecord, truncate
from app.ingest.protocol import IngestContext
from app.ingest.reading import sample_file_name
from app.ingest.sysmon_mapping import MAPPERS, SERVICE_EVENTS, user_section
from app.ingest.sysmon_noise import NoiseFilter, sample_tree_of
from app.ingest.sysmon_processes import (
    EventFields,
    ProcessLedger,
    ProcessResolver,
    SampleProcesses,
    guest_time,
)
from app.ingest.sysmon_services import registered_commands
from app.ingest.windows_events import WindowsEvent, read_windows_events

SOURCE = "sysmon"
SOURCE_FILE = "sysmon"
EXPORT = ("sysmon", "sysmon.xml")
SUMMARY_LIMIT = 300
SYSMON_SERVICE = "sysmon-service"
UNMAPPED = "unmapped-event"
BEFORE_THE_RUN = "before-the-run"


@dataclass(frozen=True)
class _Kept:
    position: int
    moment: datetime
    event: WindowsEvent
    fields: EventFields


class SysmonNormalizer:
    """The sample's events from the Sysmon export.

    `dropped` counts what the last `normalise` call left out, by reason (`cape-tooling`,
    `windows-background`, `monitor-artefact`, `sysmon-service`, `unmapped-event`,
    `before-the-run`); it is complete once the iterator is exhausted, and belongs to one ingest at
    a time.

    The live front-end (`app.ingest.live_sysmon`) runs the same code over the file the guest
    appends during the run: `export` names it, `phase` marks the events, and `clock_offset` is
    the live clock capemon's events already got, in place of one derived from a finished report.
    """

    source = SOURCE

    def __init__(
        self,
        *,
        export: tuple[str, ...] = EXPORT,
        phase: Phase = "final",
        clock_offset: timedelta | None = None,
    ) -> None:
        self.dropped: Counter[str] = Counter()
        self._export = export
        self._phase: Phase = phase
        self._clock_offset = clock_offset

    def normalise(
        self, report: Mapping[str, Any], context: IngestContext
    ) -> Iterator[dict[str, Any]]:
        dropped: Counter[str] = Counter()
        self.dropped = dropped
        if context.analysis_dir is None:
            return
        path = context.analysis_dir.joinpath(*self._export)
        offset = (
            analysis_clock_offset(report, context)
            if self._clock_offset is None
            else self._clock_offset
        )
        processes = read_processes(report, offset)
        calls = calls_in_sequence_order(processes, offset, context.started_at)
        sample = SampleProcesses(
            (process.identity for process in processes), created_children(calls)
        )
        ledger = ProcessLedger.read(read_windows_events(path), offset)
        tree = sample_tree_of(sample, ledger, sample_file_name(report), registered_commands(calls))
        noise = NoiseFilter(tree, ledger)
        screened = list(
            _screened(read_windows_events(path), noise, offset, context.started_at, dropped)
        )
        kept = sorted(
            _without_records_before_the_run(screened, context.started_at),
            key=lambda item: (item.moment, item.position),
        )
        if before_the_run := len(screened) - len(kept):
            dropped[BEFORE_THE_RUN] = before_the_run
        resolver = ProcessResolver(sample, ledger, context.analysis_id)
        factory = EventFactory(
            context, source=SOURCE, source_file=SOURCE_FILE, module=SOURCE, phase=self._phase
        )
        for item in kept:
            if (built := _build(factory, resolver, item)) is None:
                dropped[UNMAPPED] += 1
            else:
                yield built


def _screened(
    events: Iterable[WindowsEvent],
    noise: NoiseFilter,
    offset: timedelta,
    fallback: datetime,
    dropped: Counter[str],
) -> Iterator[_Kept]:
    for position, event in enumerate(events):
        if event.event_id in SERVICE_EVENTS:
            dropped[SYSMON_SERVICE] += 1
        elif event.event_id not in MAPPERS:
            dropped[UNMAPPED] += 1
        else:
            fields = EventFields(event.data)
            if reason := noise.reason_to_drop(event.event_id, fields):
                dropped[reason] += 1
                continue
            guest = guest_time(event, fields)
            yield _Kept(position, fallback if guest is None else guest + offset, event, fields)


def _without_records_before_the_run(kept: list[_Kept], started_at: datetime) -> list[_Kept]:
    """Leaves out what the guest logged on its snapshot's clock, before CAPE set the time.

    The time alone is not enough: a sample that sets the clock back also logs early times, but
    after the run's first record, and a log with no record inside the run has a clock that could
    not be calibrated. Record ids tell these apart; the file's order does not (the export may be
    newest first).
    """
    first_of_the_run = min(
        (
            item.event.record_id
            for item in kept
            if item.moment >= started_at and item.event.record_id is not None
        ),
        default=None,
    )
    if first_of_the_run is None:
        return kept
    return [
        item
        for item in kept
        if item.moment >= started_at
        or item.event.record_id is None
        or item.event.record_id > first_of_the_run
    ]


def _build(factory: EventFactory, resolver: ProcessResolver, item: _Kept) -> dict[str, Any] | None:
    event_id, fields = item.event.event_id, item.fields
    mapped = MAPPERS[event_id](fields)
    if mapped is None:
        return None
    sections = dict(mapped.sections)
    if process := resolver.section(event_id, fields, item.moment):
        sections["process"] = process
    if user := user_section(event_id, fields):
        sections["user"] = user
    raw = {
        "EventID": event_id,
        "EventRecordID": item.event.record_id,
        "EventData": dict(item.event.data),
    }
    return factory.build(
        mapped.shape,
        SourceRecord(item.position, item.moment, raw),
        truncate(mapped.summary, SUMMARY_LIMIT),
        tartarus=mapped.tartarus or None,
        **sections,
    )
