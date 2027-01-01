"""Finds the sample's processes in a Sysmon log: the step every reader of the log starts with."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.ingest.capemon_calls import calls_in_sequence_order, read_processes
from app.ingest.capemon_rules import created_children
from app.ingest.protocol import IngestContext
from app.ingest.reading import sample_file_name
from app.ingest.sysmon_noise import sample_tree_of
from app.ingest.sysmon_processes import ProcessLedger, SampleProcesses, SampleTree
from app.ingest.sysmon_services import registered_commands
from app.ingest.windows_events import WindowsEvent

EXPORT = ("sysmon", "sysmon.xml")


@dataclass(frozen=True)
class SampleInLog:
    sample: SampleProcesses
    ledger: ProcessLedger
    tree: SampleTree


def read_sample_in_log(
    report: Mapping[str, Any],
    context: IngestContext,
    offset: timedelta,
    events: Iterable[WindowsEvent],
) -> SampleInLog:
    """Reads `events` to the end."""
    processes = read_processes(report, offset)
    calls = calls_in_sequence_order(processes, offset, context.started_at)
    sample = SampleProcesses((process.identity for process in processes), created_children(calls))
    ledger = ProcessLedger.read(events, offset)
    tree = sample_tree_of(sample, ledger, sample_file_name(report), registered_commands(calls))
    return SampleInLog(sample, ledger, tree)
