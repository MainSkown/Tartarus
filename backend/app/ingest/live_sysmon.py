"""The sample's Sysmon process creations and terminations, read while the analysis runs.

A CAPE auxiliary appends each new Sysmon process event (EID 1 and 5) to `live/sysmon.xml` of the
analysis folder. Capemon cannot follow what the service manager starts, so the live process tree
would miss a service the sample registered and its children until the final ingest. This reads
that file with `SysmonNormalizer`, the code the final ingest uses, so the noise rules cannot drift
between the two views; the final ingest replaces these events with its own.
"""

from typing import Any

from app.ingest.live_capemon import LiveCapemon
from app.ingest.protocol import IngestContext
from app.ingest.sysmon import SysmonNormalizer

LIVE_EXPORT = ("live", "sysmon.xml")

Event = dict[str, Any]


class LiveSysmon:
    """Turns the growing live Sysmon file into events, each one once.

    `context.analysis_dir` is the analysis folder. The whole file is judged again whenever it
    grew or capemon learned of a process or a service call, because a record dropped as background
    can turn out to be the sample's once the call that registered its service has been read.
    Nothing is judged before capemon has seen a process: with no sample to anchor on, the noise
    rules would keep everything.
    """

    def __init__(self, context: IngestContext, capemon: LiveCapemon) -> None:
        self._context = context
        self._capemon = capemon
        if context.analysis_dir is None:
            raise ValueError("the live Sysmon file lives in the analysis folder")
        self._path = context.analysis_dir.joinpath(*LIVE_EXPORT)
        self._read_at: tuple[int | None, int] | None = None
        self._emitted: set[str] = set()

    def poll(self) -> list[Event]:
        """The events not returned by an earlier call; empty when nothing new could have changed."""
        offset = self._capemon.clock_offset
        if offset is None:
            return []
        state = (self._file_size(), self._capemon.knowledge_version)
        if state == self._read_at:
            return []
        self._read_at = state
        normaliser = SysmonNormalizer(export=LIVE_EXPORT, phase="live", clock_offset=offset)
        judged = normaliser.normalise(self._capemon.monitored_report(), self._context)
        fresh = [event for event in judged if event["event"]["id"] not in self._emitted]
        self._emitted.update(event["event"]["id"] for event in fresh)
        return fresh

    def _file_size(self) -> int | None:
        try:
            return self._path.stat().st_size
        except OSError:
            return None
