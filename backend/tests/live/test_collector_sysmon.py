"""The collector with the Sysmon file the guest appends: a service's process joins the tree."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.ingest.live_sysmon import LiveSysmon
from app.live.collector import LiveCollector
from app.live.messages import LiveProcess
from app.live.process_tree import ProcessTree
from tests.ingest.sysmon_cases import event_xml, guid
from tests.live.bson_encode import Binary
from tests.live.collector_support import (
    ANALYSIS_ID,
    POLL_S,
    STARTED_AT,
    FakeSink,
    FakeStore,
    append,
    wait_until,
)
from tests.live.test_bson_log import make_call, make_info

Event = dict[str, Any]

GUEST_BEHIND = timedelta(hours=2)
FIRST_SEEN = STARTED_AT - GUEST_BEHIND + timedelta(seconds=2)
SAMPLE_PID = 500
SERVICE_PID = 900
SERVICES_PID = 650
SAMPLE_IMAGE = "C:\\Temp\\sample.exe"
WORKER = "C:\\ProgramData\\abc\\worker.exe"
SERVICES = "C:\\Windows\\System32\\services.exe"
SERVICE_COMMAND = f"{WORKER} -m worker"
FILETIME_EPOCH = datetime(1601, 1, 1)
TICKS_PER_MICROSECOND = 10
TWO_WORDS = 2**32


@pytest.fixture
def analysis_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "analyses" / "9"
    (directory / "logs").mkdir(parents=True)
    return directory


@pytest.fixture
def sink() -> FakeSink:
    return FakeSink()


@pytest.fixture
def collector(analysis_dir: Path, sink: FakeSink) -> LiveCollector:
    return LiveCollector(
        analysis_id=ANALYSIS_ID,
        logs_dir=analysis_dir / "logs",
        started_at=STARTED_AT,
        store=FakeStore(),
        sink=sink,
        poll_interval_s=POLL_S,
    )


def sample_start() -> bytes:
    ticks = (FIRST_SEEN.replace(tzinfo=None) - FILETIME_EPOCH) // timedelta(microseconds=1)
    ticks *= TICKS_PER_MICROSECOND
    fields = ["is_success", "retval", "TimeLow", "TimeHigh", "ProcessIdentifier"]
    fields += ["ParentProcessIdentifier", "ModulePath"]
    process = make_info(0, "__process__", fields, "__notification__") + make_call(
        0,
        [1, 0, ticks % TWO_WORDS, ticks // TWO_WORDS, SAMPLE_PID, 4, Binary(SAMPLE_IMAGE.encode())],
    )
    return (
        process + make_info(4, "NtClose", ["is_success", "retval"], "system") + make_call(4, [1, 0])
    )


def service_registration() -> bytes:
    fields = ["is_success", "retval", "ServiceName", "BinaryPathName"]
    return make_info(5, "CreateServiceA", fields, "services") + make_call(
        5, [1, 0, Binary(b"svc"), Binary(SERVICE_COMMAND.encode())], t=500
    )


def sysmon_events(*events: str) -> str:
    return "\n".join(events) + "\n"


def service_started() -> str:
    return _process_event(1, 10, "UtcTime")


def service_ended() -> str:
    return _process_event(5, 11, "UtcTime")


def _process_event(event_id: int, record_id: int, time_field: str) -> str:
    moment = (STARTED_AT - GUEST_BEHIND + timedelta(seconds=3)).strftime("%Y-%m-%d %H:%M:%S.000")
    data: dict[str, str | int] = {
        time_field: moment,
        "ProcessGuid": guid(3),
        "ProcessId": SERVICE_PID,
        "Image": WORKER,
    }
    if event_id == 1:
        data |= {
            "CommandLine": SERVICE_COMMAND,
            "ParentProcessGuid": guid(99),
            "ParentProcessId": SERVICES_PID,
            "ParentImage": SERVICES,
        }
    return event_xml(event_id, record_id, moment, data)


def tree_of(sink: FakeSink) -> dict[int, LiveProcess]:
    tree = ProcessTree()
    for event in sink.events:
        tree.observe(event)
    return tree.nodes


async def write_live(analysis_dir: Path, text: str) -> None:
    live = analysis_dir / "live"
    live.mkdir(exist_ok=True)
    if not (live / "sysmon.xml").exists():
        await append(live, "sysmon.xml", b"<Events>\n")
    await append(live, "sysmon.xml", text.encode())


def has_pid(sink: FakeSink, pid: int) -> bool:
    return any(event.get("process", {}).get("pid") == pid for event in sink.events)


async def test_a_service_the_sample_registered_joins_the_tree_under_the_service_manager(
    analysis_dir: Path, collector: LiveCollector, sink: FakeSink
) -> None:
    collector.start()
    await append(analysis_dir / "logs", "500.bson", sample_start() + service_registration())
    await wait_until(lambda: has_pid(sink, SAMPLE_PID))

    await write_live(analysis_dir, sysmon_events(service_started()))
    await wait_until(lambda: has_pid(sink, SERVICE_PID))
    await collector.stop()

    nodes = tree_of(sink)
    assert nodes[SERVICE_PID].ppid == SERVICES_PID
    assert nodes[SERVICE_PID].name == "worker.exe"
    assert SAMPLE_PID in nodes
    started = [e for e in sink.events if e["process"]["pid"] == SERVICE_PID]
    assert {e["tartarus"]["phase"] for e in started} == {"live"}


async def test_the_sysmon_events_share_the_sequence_with_the_capemon_ones(
    analysis_dir: Path, collector: LiveCollector, sink: FakeSink
) -> None:
    await append(analysis_dir / "logs", "500.bson", sample_start() + service_registration())
    await write_live(analysis_dir, sysmon_events(service_started()))
    collector.start()
    await wait_until(lambda: has_pid(sink, SERVICE_PID))
    await collector.stop()

    sequences = [event["event"]["sequence"] for event in sink.events]
    assert sequences == sorted(set(sequences))


async def test_a_process_terminated_record_ends_the_node(
    analysis_dir: Path, collector: LiveCollector, sink: FakeSink
) -> None:
    collector.start()
    await append(analysis_dir / "logs", "500.bson", sample_start() + service_registration())
    await write_live(analysis_dir, sysmon_events(service_started()))
    await wait_until(lambda: has_pid(sink, SERVICE_PID))
    assert tree_of(sink)[SERVICE_PID].end is None

    await write_live(analysis_dir, sysmon_events(service_ended()))
    await collector.stop()

    assert tree_of(sink)[SERVICE_PID].end is not None


async def test_a_service_started_before_its_registering_call_is_read_still_joins(
    analysis_dir: Path, collector: LiveCollector, sink: FakeSink
) -> None:
    collector.start()
    await append(analysis_dir / "logs", "500.bson", sample_start())
    await write_live(analysis_dir, sysmon_events(service_started()))
    await wait_until(lambda: has_pid(sink, SAMPLE_PID))
    assert not has_pid(sink, SERVICE_PID)

    await append(analysis_dir / "logs", "500.bson", service_registration())
    await wait_until(lambda: has_pid(sink, SERVICE_PID))
    await collector.stop()


async def test_the_final_drain_reads_the_sysmon_file_once_more(
    analysis_dir: Path, collector: LiveCollector, sink: FakeSink
) -> None:
    await append(analysis_dir / "logs", "500.bson", sample_start() + service_registration())
    collector.start()
    await wait_until(lambda: has_pid(sink, SAMPLE_PID))

    await write_live(analysis_dir, sysmon_events(service_started()))
    await collector.stop()

    assert has_pid(sink, SERVICE_PID)


async def test_a_failure_reading_the_live_file_does_not_stop_the_capemon_events(
    analysis_dir: Path,
    collector: LiveCollector,
    sink: FakeSink,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail(self: LiveSysmon) -> list[Event]:
        raise RuntimeError("the file is odd")

    monkeypatch.setattr(LiveSysmon, "poll", fail)
    collector.start()

    await append(analysis_dir / "logs", "500.bson", sample_start())
    await wait_until(lambda: has_pid(sink, SAMPLE_PID))
    await collector.stop()

    assert "live Sysmon file failed" in caplog.text


async def test_a_directory_where_the_live_file_should_be_is_ignored(
    analysis_dir: Path, collector: LiveCollector, sink: FakeSink
) -> None:
    (analysis_dir / "live" / "sysmon.xml").mkdir(parents=True)
    collector.start()

    await append(analysis_dir / "logs", "500.bson", sample_start())
    await wait_until(lambda: has_pid(sink, SAMPLE_PID))
    await collector.stop()

    assert sink.errors == []


async def test_a_run_without_a_live_file_behaves_as_before(
    analysis_dir: Path, collector: LiveCollector, sink: FakeSink
) -> None:
    collector.start()
    await append(analysis_dir / "logs", "500.bson", sample_start() + service_registration())
    await wait_until(lambda: has_pid(sink, SAMPLE_PID))
    await collector.stop()

    assert set(tree_of(sink)) == {SAMPLE_PID}
