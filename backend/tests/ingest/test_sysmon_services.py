"""A service the sample registers is run by `services.exe`, outside the sample's process tree."""

from pathlib import Path
from typing import Any

import pytest

from app.ingest.sysmon import SysmonNormalizer
from tests.ingest.reports import call
from tests.ingest.sysmon_cases import (
    BENIGN,
    CMD,
    SVCHOST,
    analysis_with,
    context_of,
    event_xml,
    guid,
    monitored,
    report_with,
)

TIME = "2026-10-18 20:43:50.000"
SERVICES = "C:\\Windows\\System32\\services.exe"
EXPLORER = "C:\\Windows\\explorer.exe"
DROPPED = "C:\\ProgramData\\abc\\worker.exe"
SAMPLE_PID = 500
SERVICE_PID = 900


def started(  # noqa: PLR0913 - one argument per field of the Sysmon event a test varies
    record_id: int,
    *,
    pid: int,
    guid_number: int,
    command_line: str,
    image: str = DROPPED,
    parent: str = SERVICES,
    parent_pid: int = 650,
    parent_guid: int = 99,
) -> str:
    return event_xml(
        1,
        record_id,
        TIME,
        {
            "UtcTime": TIME,
            "ProcessGuid": guid(guid_number),
            "ProcessId": pid,
            "Image": image,
            "CommandLine": command_line,
            "ParentProcessGuid": guid(parent_guid),
            "ParentProcessId": parent_pid,
            "ParentImage": parent,
        },
    )


def connected(record_id: int, *, pid: int, guid_number: int, image: str = DROPPED) -> str:
    return event_xml(
        3,
        record_id,
        TIME,
        {
            "UtcTime": TIME,
            "ProcessGuid": guid(guid_number),
            "ProcessId": pid,
            "Image": image,
            "DestinationIp": "192.168.150.201",
            "DestinationPort": 445,
            "Protocol": "tcp",
        },
    )


def registers(
    binary_path: str, *, api: str = "CreateServiceA", status: bool = True
) -> dict[str, Any]:
    return call(
        api,
        {"ServiceName": "svc", "BinaryPathName": binary_path},
        status=status,
        timestamp="2026-10-18 20:43:49,500",
    )


def kept_records(tmp_path: Path, calls: list[dict[str, Any]], *events: str) -> set[int]:
    report = report_with(monitored(SAMPLE_PID, BENIGN, calls=calls))
    root = analysis_with(tmp_path, *events)
    return {
        event["tartarus"]["raw"]["EventRecordID"]
        for event in SysmonNormalizer().normalise(report, context_of(root))
    }


def service_run(command_line: str, *, parent: str = SERVICES) -> tuple[str, str]:
    return (
        started(10, pid=SERVICE_PID, guid_number=3, command_line=command_line, parent=parent),
        connected(11, pid=SERVICE_PID, guid_number=3),
    )


def test_a_service_the_sample_registered_is_part_of_the_sample(tmp_path: Path) -> None:
    command = f"{DROPPED} -m worker"

    kept = kept_records(tmp_path, [registers(command)], *service_run(command))

    assert kept == {10, 11}


def test_what_the_service_starts_is_part_of_the_sample_too(tmp_path: Path) -> None:
    command = f'cmd.exe /c "{DROPPED}"'

    kept = kept_records(
        tmp_path,
        [registers(command)],
        started(10, pid=SERVICE_PID, guid_number=3, command_line=command, image=CMD),
        started(
            11,
            pid=901,
            guid_number=4,
            command_line=DROPPED,
            parent=CMD,
            parent_pid=SERVICE_PID,
            parent_guid=3,
        ),
        connected(12, pid=901, guid_number=4),
    )

    assert kept == {10, 11, 12}


@pytest.mark.parametrize(
    ("registered", "ran"),
    [
        ("%COMSPEC% /Q /c whoami", "C:\\WINDOWS\\system32\\cmd.exe /Q /c whoami"),
        ("%SystemRoot%\\worker.exe", "c:\\windows\\worker.exe"),
        ("%windir%\\Worker.exe -k", "C:\\Windows\\worker.exe -k"),
    ],
)
def test_the_command_matches_as_the_service_manager_expands_it(
    tmp_path: Path, registered: str, ran: str
) -> None:
    kept = kept_records(tmp_path, [registers(registered)], *service_run(ran))

    assert kept == {10, 11}


@pytest.mark.parametrize("api", ["CreateServiceW", "ChangeServiceConfigA", "ChangeServiceConfigW"])
def test_every_call_that_sets_a_service_command_counts(tmp_path: Path, api: str) -> None:
    kept = kept_records(tmp_path, [registers(DROPPED, api=api)], *service_run(DROPPED))

    assert kept == {10, 11}


def test_a_call_that_failed_registers_nothing(tmp_path: Path) -> None:
    kept = kept_records(tmp_path, [registers(DROPPED, status=False)], *service_run(DROPPED))

    assert kept == set()


def test_another_service_stays_background(tmp_path: Path) -> None:
    kept = kept_records(
        tmp_path, [registers(DROPPED)], *service_run("C:\\Windows\\updater.exe /service")
    )

    assert kept == set()


def test_only_the_service_manager_makes_a_matching_command_a_service(tmp_path: Path) -> None:
    kept = kept_records(tmp_path, [registers(DROPPED)], *service_run(DROPPED, parent=EXPLORER))

    assert kept == set()


def test_a_shared_service_host_is_never_taken_for_the_sample(tmp_path: Path) -> None:
    command = f"{SVCHOST} -k netsvcs -p"

    kept = kept_records(
        tmp_path,
        [registers(command)],
        started(10, pid=SERVICE_PID, guid_number=3, command_line=command, image=SVCHOST),
        connected(11, pid=SERVICE_PID, guid_number=3, image=SVCHOST),
    )

    assert kept == set()
