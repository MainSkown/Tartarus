"""The live reading of the Sysmon process events a CAPE auxiliary appends during the run."""

import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.ingest.ecs import event_id
from app.ingest.live_capemon import LiveCapemon
from app.ingest.live_sysmon import LIVE_EXPORT, LiveSysmon
from app.ingest.sysmon import SysmonNormalizer
from app.live.bson_log import Argument, CallRecord, LogRecord, ProcessRecord
from app.live.log_values import clock_text
from tests.ingest.sysmon_cases import (
    ANALYSIS_ID,
    BENIGN,
    BENIGN_RUN,
    DROPPED,
    WIDE_REPORT,
    analysis_with_fixture,
    context_of,
    started,
    terminated,
)

Event = dict[str, Any]

SAMPLE_PID = 500
SERVICE_PID = 900
SAMPLE_FIRST_SEEN = datetime(2026, 10, 18, 20, 43, 49)
SERVICE_COMMAND = f"{DROPPED} -m worker"
EXPLORER = "C:\\Windows\\explorer.exe"
ONEDRIVE_SETUP = "C:\\Windows\\SysWOW64\\OneDriveSetup.exe"
EDGE_UPDATE = "C:\\Program Files (x86)\\Microsoft\\EdgeUpdate\\MicrosoftEdgeUpdate.exe"


def sample_process() -> ProcessRecord:
    return ProcessRecord(
        pid=SAMPLE_PID,
        name="benign.exe",
        module_path=BENIGN,
        parent_pid=4,
        first_seen=SAMPLE_FIRST_SEEN,
        first_seen_text=clock_text(SAMPLE_FIRST_SEEN),
    )


def api_call(api: str, index: int, arguments: dict[str, str], *, status: bool = True) -> CallRecord:
    moment = datetime(2026, 10, 18, 20, 43, 49, 500000)
    return CallRecord(
        index=index,
        api=api,
        category="services",
        thread_id=1,
        timestamp=moment,
        timestamp_text=clock_text(moment),
        caller="0x00000001",
        parent_caller="0x00000002",
        status=status,
        return_value="0x00000000",
        repeated=0,
        arguments=tuple(Argument(name, value, None) for name, value in arguments.items()),
    )


def registers_service(command: str = SERVICE_COMMAND, index: int = 0) -> CallRecord:
    return api_call("CreateServiceA", index, {"ServiceName": "svc", "BinaryPathName": command})


def records_of(event: Event) -> int:
    return int(event["tartarus"]["raw"]["EventRecordID"])


class Run:
    """A live analysis in a temporary folder: capemon's logs fed by hand, Sysmon's file appended."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.file = root / "live" / "sysmon.xml"
        self.capemon = LiveCapemon(context_of(root))
        self.sysmon = LiveSysmon(context_of(root), self.capemon)

    def capemon_sees(self, *records: LogRecord) -> None:
        self.capemon.update("sample.bson", records)

    def sysmon_writes(self, *events: str) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        if not self.file.exists():
            self.file.write_text("<Events>\n", encoding="utf-8")
        with self.file.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(events) + "\n")

    def poll_records(self) -> set[int]:
        return {records_of(event) for event in self.sysmon.poll()}


def service_run() -> tuple[str, str]:
    return (
        started(10, pid=SERVICE_PID, guid_number=3, command_line=SERVICE_COMMAND),
        terminated(11, pid=SERVICE_PID, guid_number=3),
    )


def background(first_record: int) -> tuple[str, str]:
    return (
        started(
            first_record,
            pid=1300,
            guid_number=20,
            command_line=f'"{ONEDRIVE_SETUP}" /thfirstsetup',
            image=ONEDRIVE_SETUP,
        ),
        started(
            first_record + 1,
            pid=1400,
            guid_number=21,
            command_line=f'"{EDGE_UPDATE}" /ua /installsource scheduler',
            image=EDGE_UPDATE,
            parent=EXPLORER,
            parent_pid=700,
            parent_guid=98,
        ),
    )


# --- the normaliser, parametrised for the live file ---------------------------------------


def test_the_live_normaliser_reads_the_live_file_and_gives_the_same_events(
    tmp_path: Path,
) -> None:
    analysis_with_fixture(tmp_path)
    (tmp_path / "live").mkdir()
    shutil.copyfile(BENIGN_RUN, tmp_path / "live" / "sysmon.xml")
    context = context_of(tmp_path)

    final = list(SysmonNormalizer().normalise(WIDE_REPORT, context))
    live = list(SysmonNormalizer(export=LIVE_EXPORT, phase="live").normalise(WIDE_REPORT, context))

    assert final
    assert {event["tartarus"]["phase"] for event in live} == {"live"}
    assert [_without_phase(event) for event in live] == [_without_phase(event) for event in final]


def _without_phase(event: Event) -> Event:
    return {**event, "tartarus": {**event["tartarus"], "phase": None}}


def test_the_live_normaliser_can_be_given_the_clock_offset(tmp_path: Path) -> None:
    analysis_with_fixture(tmp_path)
    context = context_of(tmp_path)
    own = list(SysmonNormalizer().normalise(WIDE_REPORT, context))

    shifted = list(
        SysmonNormalizer(clock_offset=timedelta(hours=3)).normalise(WIDE_REPORT, context)
    )

    assert shifted[0]["@timestamp"] != own[0]["@timestamp"]


def test_a_clock_offset_of_zero_is_used_not_derived(tmp_path: Path) -> None:
    analysis_with_fixture(tmp_path)
    context = context_of(tmp_path)
    derived = list(SysmonNormalizer().normalise(WIDE_REPORT, context))

    unshifted = list(SysmonNormalizer(clock_offset=timedelta(0)).normalise(WIDE_REPORT, context))

    assert unshifted[0]["@timestamp"] != derived[0]["@timestamp"]


# --- the live reader ------------------------------------------------------------------------


def test_a_service_the_sample_registered_and_what_it_started_show_up_live(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process(), registers_service())
    run.sysmon_writes(
        started(10, pid=SERVICE_PID, guid_number=3, command_line=SERVICE_COMMAND),
        started(
            11,
            pid=901,
            guid_number=4,
            command_line="cmd.exe /c whoami",
            image="C:\\Windows\\System32\\cmd.exe",
            parent=DROPPED,
            parent_pid=SERVICE_PID,
            parent_guid=3,
        ),
        *background(12),
    )

    events = run.sysmon.poll()

    assert [records_of(event) for event in events] == [10, 11]
    assert {event["event"]["action"] for event in events} == {"process-created"}
    assert {event["tartarus"]["phase"] for event in events} == {"live"}
    service, child = events
    assert (service["process"]["pid"], service["process"]["parent"]["pid"]) == (SERVICE_PID, 650)
    assert (child["process"]["pid"], child["process"]["parent"]["pid"]) == (901, SERVICE_PID)
    assert service["event"]["id"] == event_id(ANALYSIS_ID, "sysmon", "sysmon", 0)


def test_windows_background_stays_out_even_with_a_known_sample(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process(), registers_service())
    run.sysmon_writes(*background(10))

    assert run.poll_records() == set()


def test_nothing_is_kept_before_capemon_has_seen_a_process(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.sysmon_writes(*background(10), *service_run())

    assert run.poll_records() == set()


def test_a_record_judged_background_is_kept_once_the_service_call_is_read(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process())
    run.sysmon_writes(started(10, pid=SERVICE_PID, guid_number=3, command_line=SERVICE_COMMAND))
    assert run.poll_records() == set()

    run.capemon_sees(registers_service())

    assert run.poll_records() == {10}
    assert run.poll_records() == set()


def test_a_record_is_emitted_once_however_often_the_file_is_read(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process(), registers_service())
    run.sysmon_writes(started(10, pid=SERVICE_PID, guid_number=3, command_line=SERVICE_COMMAND))
    assert run.poll_records() == {10}

    run.sysmon_writes(terminated(11, pid=SERVICE_PID, guid_number=3))

    assert run.poll_records() == {11}
    assert run.poll_records() == set()


def test_an_unclosed_file_with_a_half_written_last_event_gives_the_complete_ones(
    tmp_path: Path,
) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process(), registers_service())
    first, second = service_run()
    run.sysmon_writes(first)
    with run.file.open("a", encoding="utf-8") as handle:
        handle.write(second[: len(second) // 2])

    assert run.poll_records() == {10}

    with run.file.open("a", encoding="utf-8") as handle:
        handle.write(second[len(second) // 2 :] + "\n")

    assert run.poll_records() == {11}


def test_a_cut_inside_a_multibyte_character_gives_the_complete_events(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process(), registers_service())
    first, second = service_run()
    run.sysmon_writes(first)
    second_bytes = second.replace("worker", "wörker").encode()
    with run.file.open("ab") as handle:
        handle.write(second_bytes[: second_bytes.index("ö".encode()) + 1])

    assert run.poll_records() == {10}


def test_a_missing_file_gives_nothing(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process(), registers_service())

    assert run.sysmon.poll() == []
    assert not run.file.exists()


def test_only_the_process_calls_that_matter_are_retained(tmp_path: Path) -> None:
    run = Run(tmp_path)
    noise = [api_call("NtCreateFile", i, {"FileName": "C:\\x"}) for i in range(50)]
    failed = api_call("CreateServiceA", 60, {"BinaryPathName": "x"}, status=False)
    run.capemon_sees(sample_process(), *noise, registers_service(index=70), failed)

    retained = run.capemon.monitored_report()["behavior"]["processes"][0]["calls"]

    assert [call["id"] for call in retained] == [70]


def test_a_sample_process_is_in_the_report_the_normaliser_reads(tmp_path: Path) -> None:
    run = Run(tmp_path)
    run.capemon_sees(sample_process())

    [entry] = run.capemon.monitored_report()["behavior"]["processes"]

    assert (entry["process_id"], entry["parent_id"], entry["process_name"]) == (
        SAMPLE_PID,
        4,
        "benign.exe",
    )
    assert entry["module_path"] == BENIGN
