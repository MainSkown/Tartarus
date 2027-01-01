"""Which records of the packet capture are Windows' own traffic.

The capture sees everything the guest sends and names no process, so an idle Windows alone fills
it with hundreds of flows. Sysmon logs the owner of every connection (EID 3) and lookup (EID 22),
and `app.ingest.windows_baseline` knows what an idle Windows sends. Hiding real sample traffic is
worse than showing some noise, so a flow is Windows' only when all of this holds:

1. every process that used its source port for that destination is outside the sample's tree,
2. that process runs a program a baseline run saw connecting,
3. it looked up no name that is new to the baseline, except names the sample looked up as well
   (Defender resolves those again),
4. the destination is an address that a name of the baseline resolved to.

A lookup or HTTP request is Windows' when its name is in the baseline and no process of the sample
looked it up. Without a Sysmon log, or without a sample to tell apart, nothing is.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from typing import Any

from app.ingest.clock import analysis_clock_offset
from app.ingest.protocol import IngestContext
from app.ingest.reading import text_or_none, to_int
from app.ingest.sysmon_noise import BACKGROUND, TOOLING, is_tooling_image
from app.ingest.sysmon_processes import EventFields, ProcessLedger, Subject, subject_of
from app.ingest.sysmon_sample import EXPORT, SampleInLog, read_sample_in_log
from app.ingest.windows_baseline import WindowsBaseline, host_name, windows_baseline
from app.ingest.windows_events import WindowsEvent, read_windows_events

CONNECTION = 3
LOOKUP = 22
IPV4_IN_IPV6 = "::ffff:"

type Endpoints = tuple[str, int | None, str, int | None]


class WindowsTraffic:
    def __init__(
        self,
        found: SampleInLog,
        network: Iterable[tuple[int, EventFields]],
        names_of_the_sample: Collection[str],
        baseline: WindowsBaseline,
    ) -> None:
        self._tree = found.tree
        self._baseline = baseline
        self._owners: defaultdict[Endpoints, set[Subject]] = defaultdict(set)
        self._sample_names = {host_name(name) for name in names_of_the_sample}
        self._windows_addresses: set[str] = set()
        names_of: defaultdict[Subject, set[str]] = defaultdict(set)
        identify = ProcessIdentifier(found.ledger)
        for event_id, fields in network:
            actor = identify(subject_of(fields))
            if event_id == CONNECTION:
                self._owners[_endpoints_of(fields)].add(actor)
            elif name := fields.get("QueryName"):
                names_of[actor].add(host_name(name))
                if self._tree.contains(actor):
                    self._sample_names.add(host_name(name))
                if baseline.knows_name(name):
                    self._windows_addresses.update(_answers(fields))
        self._strayed = {
            actor for actor, names in names_of.items() if any(map(self._is_unexplained, names))
        }

    def reason_to_drop_flow(self, transport: str, flow: Mapping[str, Any]) -> str | None:
        destination = text_or_none(flow.get("dst")) or ""
        owners = self._owners.get(
            (transport, to_int(flow.get("sport")), destination, to_int(flow.get("dport")))
        )
        if not owners or any(self._tree.contains(owner) for owner in owners):
            return None
        if all(is_tooling_image(owner.image) for owner in owners):
            return TOOLING
        if destination in self._windows_addresses and all(map(self._is_windows, owners)):
            return BACKGROUND
        return None

    def reason_to_drop_name(self, name: str) -> str | None:
        if self._baseline.knows_name(name) and host_name(name) not in self._sample_names:
            return BACKGROUND
        return None

    def _is_windows(self, owner: Subject) -> bool:
        return (
            owner.image is not None
            and self._baseline.knows_image(owner.image)
            and owner not in self._strayed
        )

    def _is_unexplained(self, name: str) -> bool:
        return name not in self._sample_names and not self._baseline.knows_name(name)


def read_windows_traffic(
    report: Mapping[str, Any], context: IngestContext, names_of_the_sample: Collection[str]
) -> WindowsTraffic | None:
    """`None` when the analysis has no Sysmon log or nothing tells the sample from Windows."""
    if context.analysis_dir is None:
        return None
    path = context.analysis_dir.joinpath(*EXPORT)
    if not path.is_file():
        return None
    network: list[tuple[int, EventFields]] = []
    found = read_sample_in_log(
        report,
        context,
        analysis_clock_offset(report, context),
        _noting_network_events(read_windows_events(path), network),
    )
    if not found.tree.can_tell_background:
        return None
    return WindowsTraffic(found, network, names_of_the_sample, windows_baseline())


def _noting_network_events(
    events: Iterable[WindowsEvent], noted: list[tuple[int, EventFields]]
) -> Iterator[WindowsEvent]:
    for event in events:
        if event.event_id in (CONNECTION, LOOKUP):
            noted.append((event.event_id, EventFields(event.data)))
        yield event


class ProcessIdentifier:
    """One `Subject` per process, whichever parts of it an event names.

    A process that exits right after connecting is gone before Sysmon reads its name, and its
    event then holds the pid alone. The creation in the log names it when only one process of the
    run had that pid.
    """

    def __init__(self, ledger: ProcessLedger) -> None:
        self._ledger = ledger
        self._by_pid: defaultdict[int, list[str]] = defaultdict(list)
        for started in ledger:
            self._by_pid[started.pid].append(started.guid)

    def __call__(self, subject: Subject) -> Subject:
        started = self._ledger.get(subject.guid)
        if started is None and subject.guid is None and subject.pid is not None:
            guids = self._by_pid.get(subject.pid, [])
            started = self._ledger.get(guids[0]) if len(guids) == 1 else None
        if started is None:
            return subject
        return Subject(guid=started.guid, pid=started.pid, image=started.image)


def _endpoints_of(fields: EventFields) -> Endpoints:
    return (
        (fields.get("Protocol") or "").casefold(),
        fields.integer("SourcePort"),
        fields.get("DestinationIp") or "",
        fields.integer("DestinationPort"),
    )


def _answers(fields: EventFields) -> Iterator[str]:
    for answer in (fields.get("QueryResults") or "").split(";"):
        if address := answer.strip().removeprefix(IPV4_IN_IPV6):
            yield address
