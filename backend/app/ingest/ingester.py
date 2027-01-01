import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import datetime
from functools import partial
from itertools import chain
from pathlib import Path
from typing import Any, Protocol

from app.analyses.defender import DefenderVerdict
from app.analyses.entry_hash import entry_sha256
from app.analyses.lan_summary import lan_summary
from app.analyses.ports import IngestFailedError, IngestResult, ReportUnreadableError
from app.analyses.summary import SEVERITY_ORDER, load_report, process_count_of
from app.db.models.analysis import Severity
from app.ingest.cape_network import CapeNetworkNormalizer
from app.ingest.cape_signatures import CapeSignaturesNormalizer
from app.ingest.capemon import CapemonNormalizer
from app.ingest.clock import (
    analysis_dir_of,
    analysis_started,
    read_host_registrations,
    task_log_of,
)
from app.ingest.defender import DefenderNormalizer
from app.ingest.defender_verdict import verdict_of_export
from app.ingest.lan_sim import LanSimNormalizer
from app.ingest.protocol import IngestContext, LanHost, Normalizer
from app.ingest.sigma import RulesProvider, can_match_a_rule, final_detections, no_rules
from app.ingest.sysmon import SysmonNormalizer
from app.ingest.sysmon_mapping import DATASET as SYSMON_DATASET
from app.ingest.sysmon_mapping import PROCESS_CREATED
from app.ingest.volatility import VolatilityNormalizer
from app.rules.rule import Rule
from app.search.index import IndexingError

logger = logging.getLogger(__name__)

SETTLED_REFRESH_INTERVAL = "30s"
ALERT_KIND = "alert"

type Reading = Callable[[], tuple[IngestContext, dict[str, Any]]]


class EventStore(Protocol):
    """The part of `EventIndex` the ingester uses."""

    async def ensure_template(self) -> None: ...

    async def drop(self, analysis_id: int) -> None: ...

    async def create(self, analysis_id: int) -> None: ...

    async def bulk_index(self, analysis_id: int, events: Iterable[dict[str, Any]]) -> int: ...

    async def set_refresh_interval(self, analysis_id: int, interval: str) -> None: ...

    async def refresh(self, analysis_id: int) -> None: ...


def default_normalizers() -> list[Normalizer]:
    return [
        CapemonNormalizer(),
        CapeNetworkNormalizer(),
        CapeSignaturesNormalizer(),
        SysmonNormalizer(),
        DefenderNormalizer(),
        VolatilityNormalizer(),
        LanSimNormalizer(),
    ]


class ReportIngester:
    """Indexes the events of a CAPE `report.json` into the analysis's own index.

    Satisfies `app.analyses.ports.EventIngester`.

    `rules` is asked for the Sigma rules to run once per ingest, so a rule switched off since
    the last ingest is not applied. The detections are matched over the complete, time-ordered
    event set after the normalisers are done and indexed after the other events, numbered
    with them. Only the events a rule could apply to are held back for that (a small part of
    a report, which is mostly API calls); the rest is streamed into the index as before.

    Without injected normalisers every ingest builds its own, because a normaliser keeps what it
    counted in itself and ingests of different analyses run at the same time.
    """

    def __init__(
        self,
        index: EventStore,
        normalizers: Sequence[Normalizer] | None = None,
        *,
        rules: RulesProvider = no_rules,
    ) -> None:
        self._index = index
        self._injected_normalizers = normalizers
        self._rules = rules

    async def ingest(
        self,
        analysis_id: int,
        report_path: Path,
        *,
        started_at: datetime | None = None,
        archive_entry: str | None = None,
        lan_hosts: Mapping[str, LanHost] | None = None,
    ) -> IngestResult:
        return await self._ingest(
            analysis_id,
            partial(_read, analysis_id, report_path, started_at, lan_hosts or {}),
            archive_entry=archive_entry,
        )

    async def ingest_memory_image(
        self, analysis_id: int, analysis_dir: Path, *, started_at: datetime
    ) -> IngestResult:
        """Indexes the findings in `analysis_dir/memory/` of an imported image, which has no
        report: the memory normaliser is the only source with anything to say.
        """
        return await self._ingest(
            analysis_id, partial(_image_without_report, analysis_id, analysis_dir, started_at)
        )

    async def _ingest(
        self, analysis_id: int, read: Reading, *, archive_entry: str | None = None
    ) -> IngestResult:
        try:
            return await self._rebuild(analysis_id, read, archive_entry)
        except IngestFailedError:
            raise
        except Exception as error:
            raise IngestFailedError(_reason(error)) from error

    async def _rebuild(
        self, analysis_id: int, read: Reading, archive_entry: str | None
    ) -> IngestResult:
        await self._index.ensure_template()
        await self._index.drop(analysis_id)
        context, report = await asyncio.to_thread(read)
        try:
            await self._index.create(analysis_id)
            return await self._fill(analysis_id, report, context, archive_entry)
        except BaseException:
            await self._discard_partial_index(analysis_id)
            raise

    async def _fill(
        self,
        analysis_id: int,
        report: dict[str, Any],
        context: IngestContext,
        archive_entry: str | None,
    ) -> IngestResult:
        injected = self._injected_normalizers
        normalizers = injected if injected is not None else default_normalizers()
        lane_counts: Counter[str] = Counter()
        alert_severities: set[int] = set()
        sysmon_starts: list[dict[str, Any]] = []
        lan_events: list[dict[str, Any]] = []
        events = self._numbered(
            _noting_lan_events(
                _noting_sysmon_starts(
                    self._with_detections(normalizers, report, context),
                    sysmon_starts if archive_entry is not None else None,
                ),
                lan_events if context.lan_hosts else None,
            ),
            lane_counts,
            alert_severities,
        )
        event_count = await self._index.bulk_index(analysis_id, events)
        await self._index.set_refresh_interval(analysis_id, SETTLED_REFRESH_INTERVAL)
        await self._index.refresh(analysis_id)
        return IngestResult(
            event_count=event_count,
            lane_counts=dict(lane_counts),
            defender=_defender_verdict(normalizers, report),
            hidden_events=_hidden_events(normalizers),
            max_alert_severity=_severity_of_level(max(alert_severities, default=None)),
            entry_sha256=(
                None if archive_entry is None else entry_sha256(sysmon_starts, archive_entry)
            ),
            lan=lan_summary(
                lan_events, context.lan_hosts, log_truncated=_log_truncated(normalizers)
            ),
        )

    def _with_detections(
        self, normalizers: Iterable[Normalizer], report: dict[str, Any], context: IngestContext
    ) -> Iterator[dict[str, Any]]:
        """The sources' events as they come, then the Sigma alerts over all of them."""
        merged = chain.from_iterable(n.normalise(report, context) for n in normalizers)
        rules = list(self._rules())
        if not rules:
            return merged
        matchable: list[dict[str, Any]] = []
        return chain(_remembering(merged, matchable), _detections(rules, context, matchable))

    @staticmethod
    def _numbered(
        events: Iterable[dict[str, Any]], lane_counts: Counter[str], alert_severities: set[int]
    ) -> Iterator[dict[str, Any]]:
        """Numbers events in stream order, counts them per lane and notes the severities of the
        alerts.

        Each normaliser numbers its own events from zero, so the numbers only become unique
        across sources here.
        """
        for sequence, event in enumerate(events):
            event["event"]["sequence"] = sequence
            lane_counts[event["tartarus"]["lane"]] += 1
            if event["event"]["kind"] == ALERT_KIND:
                alert_severities.add(event["event"]["severity"])
            yield event

    async def _discard_partial_index(self, analysis_id: int) -> None:
        with contextlib.suppress(Exception):
            await self._index.drop(analysis_id)


def _severity_of_level(level: int | None) -> Severity | None:
    return None if level is None else SEVERITY_ORDER[level]


def _first_of[N: Normalizer](normalizers: Iterable[Normalizer], kind: type[N]) -> N | None:
    return next((n for n in normalizers if isinstance(n, kind)), None)


def _defender_verdict(
    normalizers: Iterable[Normalizer], report: dict[str, Any]
) -> DefenderVerdict | None:
    defender = _first_of(normalizers, DefenderNormalizer)
    if defender is None:
        return None
    return verdict_of_export(defender.export, process_count_of(report))


def _hidden_events(normalizers: Iterable[Normalizer]) -> dict[str, int]:
    hidden: Counter[str] = Counter()
    if (sysmon := _first_of(normalizers, SysmonNormalizer)) is not None:
        hidden.update(sysmon.dropped)
    if (network := _first_of(normalizers, CapeNetworkNormalizer)) is not None:
        hidden.update(network.dropped)
    return dict(hidden)


def _log_truncated(normalizers: Iterable[Normalizer]) -> bool:
    lan_sim = _first_of(normalizers, LanSimNormalizer)
    session_end = None if lan_sim is None else lan_sim.session_end
    return session_end is not None and session_end.log_truncated


def _remembering(
    events: Iterable[dict[str, Any]], matchable: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    for event in events:
        if can_match_a_rule(event):
            matchable.append(event)
        yield event


def _noting_sysmon_starts(
    events: Iterable[dict[str, Any]], starts: list[dict[str, Any]] | None
) -> Iterator[dict[str, Any]]:
    for event in events:
        if starts is not None and _is_sysmon_process_start(event):
            starts.append(event)
        yield event


def _noting_lan_events(
    events: Iterable[dict[str, Any]], noted: list[dict[str, Any]] | None
) -> Iterator[dict[str, Any]]:
    for event in events:
        if noted is not None and event.get("tartarus", {}).get("lan", {}).get("simulated"):
            noted.append(event)
        yield event


def _is_sysmon_process_start(event: dict[str, Any]) -> bool:
    meta: dict[str, str] = event["event"]
    return meta["dataset"] == SYSMON_DATASET and meta["action"] == PROCESS_CREATED.action


def _detections(
    rules: Sequence[Rule], context: IngestContext, matchable: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    # A generator, so this runs only when the stream before it is spent and `matchable` is whole.
    yield from final_detections(rules, context, matchable)


def _read(
    analysis_id: int,
    report_path: Path,
    started_at: datetime | None,
    lan_hosts: Mapping[str, LanHost],
) -> tuple[IngestContext, dict[str, Any]]:
    try:
        report = load_report(report_path)
    except ReportUnreadableError as unreadable:
        raise IngestFailedError(str(unreadable)) from None
    started_at = started_at or analysis_started(report)
    if started_at is None:
        raise IngestFailedError(f"report {report_path.name} has no analysis start time")
    registrations = read_host_registrations(task_log_of(report_path))
    context = IngestContext(
        analysis_id,
        started_at,
        host_registrations=registrations,
        analysis_dir=analysis_dir_of(report_path),
        lan_hosts=lan_hosts,
    )
    return context, report


def _image_without_report(
    analysis_id: int, analysis_dir: Path, started_at: datetime
) -> tuple[IngestContext, dict[str, Any]]:
    return IngestContext(analysis_id, started_at, analysis_dir=analysis_dir), {"info": {}}


def _reason(error: Exception) -> str:
    if isinstance(error, IndexingError):
        return f"Indexing the events failed: {error}"
    # Client errors can carry the cluster's address; the type is enough for the analyst.
    logger.exception("Indexing failed unexpectedly")
    return f"Indexing the events failed ({type(error).__name__})"
