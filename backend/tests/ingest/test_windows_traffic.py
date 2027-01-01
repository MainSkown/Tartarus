"""Windows' own traffic in the packet capture: what is hidden, and everything that must not be."""

from pathlib import Path
from typing import Any

import pytest

from app.ingest.cape_network import CapeNetworkNormalizer
from app.ingest.windows_baseline import WindowsBaseline, image_pattern, windows_baseline
from tests.ingest.reports import call
from tests.ingest.sysmon_cases import (
    BENIGN,
    SVCHOST,
    TIME,
    analysis_with,
    context_of,
    event_xml,
    guid,
    monitored,
    report_with,
    started,
)

GUEST = "192.168.150.10"
GATEWAY = "192.168.150.1"
UPDATE = "ctldl.windowsupdate.com"
EVIL = "evil.example"
SAMPLE_PID = 500
SERVICE_PID = 900
UNKNOWN = "<unknown process>"
NULL_GUID = "{00000000-0000-0000-0000-000000000000}"


def connected(  # noqa: PLR0913 - one argument per field of the Sysmon event a test varies
    record: int,
    port: int,
    *,
    pid: int = SERVICE_PID,
    image: str = SVCHOST,
    to: str = GATEWAY,
    process_guid: str | None = None,
) -> str:
    return event_xml(
        3,
        record,
        TIME,
        {
            "ProcessGuid": process_guid or guid(pid),
            "ProcessId": pid,
            "Image": image,
            "Protocol": "tcp",
            "SourceIp": GUEST,
            "SourcePort": port,
            "DestinationIp": to,
            "DestinationPort": 443,
        },
    )


def looked_up(
    record: int,
    name: str,
    *,
    pid: int = SERVICE_PID,
    image: str = SVCHOST,
    answer: str = GATEWAY,
) -> str:
    return event_xml(
        22,
        record,
        TIME,
        {
            "ProcessGuid": guid(pid),
            "ProcessId": pid,
            "Image": image,
            "QueryName": name,
            "QueryResults": f"type:  5 alias.example;::ffff:{answer};",
        },
    )


def flow(port: int, to: str = GATEWAY) -> dict[str, Any]:
    return {"src": GUEST, "sport": port, "dst": to, "dport": 443, "time": 1.0}


def report(
    *flows: dict[str, Any], calls: list[Any] | None = None, **network: Any
) -> dict[str, Any]:
    base = report_with(monitored(SAMPLE_PID, BENIGN, calls=calls))
    return {**base, "network": {"tcp": list(flows), **network}}


def kept_ports(root: Path | None, given: dict[str, Any]) -> tuple[list[int], dict[str, int]]:
    normaliser = CapeNetworkNormalizer()
    events = list(normaliser.normalise(given, context_of(root)))
    ports = [e["source"]["port"] for e in events if e["event"]["action"] == "network-connection"]
    return ports, dict(normaliser.dropped)


def kept_names(root: Path | None, given: dict[str, Any]) -> list[str]:
    events = CapeNetworkNormalizer().normalise(given, context_of(root))
    return [e["dns"]["question"]["name"] for e in events if e["event"]["action"] == "dns-query"]


def test_a_windows_service_talking_to_a_windows_name_is_hidden_and_counted(tmp_path: Path) -> None:
    root = analysis_with(tmp_path, looked_up(1, UPDATE), connected(2, 50001))

    assert kept_ports(root, report(flow(50001))) == ([], {"windows-background": 1})


def test_the_samples_own_connection_is_kept(tmp_path: Path) -> None:
    root = analysis_with(
        tmp_path,
        looked_up(1, UPDATE, pid=SAMPLE_PID, image=BENIGN),
        connected(2, 50001, pid=SAMPLE_PID, image=BENIGN),
    )

    assert kept_ports(root, report(flow(50001))) == ([50001], {})


def test_a_windows_program_the_sample_started_is_kept(tmp_path: Path) -> None:
    child = started(
        1, pid=SERVICE_PID, guid_number=SERVICE_PID, command_line="svchost", image=SVCHOST,
        parent=BENIGN, parent_pid=SAMPLE_PID, parent_guid=SAMPLE_PID,
    )  # fmt: skip
    root = analysis_with(tmp_path, child, looked_up(2, UPDATE), connected(3, 50001))

    assert kept_ports(root, report(flow(50001))) == ([50001], {})


def test_a_monitored_windows_process_is_the_samples(tmp_path: Path) -> None:
    """capemon follows an injection, so an injected service is on the report's process list."""
    root = analysis_with(tmp_path, looked_up(1, UPDATE), connected(2, 50001))
    given = report(flow(50001))
    given["behavior"]["processes"].append(monitored(SERVICE_PID, SVCHOST))

    assert kept_ports(root, given) == ([50001], {})


def test_a_windows_service_that_looked_up_an_unknown_name_is_kept(tmp_path: Path) -> None:
    root = analysis_with(tmp_path, looked_up(1, UPDATE), looked_up(2, EVIL), connected(3, 50001))

    assert kept_ports(root, report(flow(50001))) == ([50001], {})


def test_defender_looking_up_the_samples_name_does_not_make_its_traffic_visible(
    tmp_path: Path,
) -> None:
    # Seen in the Windows 10 baseline: MsMpEng.exe resolves the names the sample resolved.
    root = analysis_with(
        tmp_path,
        looked_up(1, EVIL, pid=SAMPLE_PID, image=BENIGN),
        looked_up(2, EVIL),
        looked_up(3, UPDATE),
        connected(4, 50001),
    )

    assert kept_ports(root, report(flow(50001))) == ([], {"windows-background": 1})


def test_a_program_no_baseline_saw_is_kept(tmp_path: Path) -> None:
    """A scheduled task the sample registered runs outside its process tree."""
    other = r"C:\ProgramData\abc\worker.exe"
    root = analysis_with(
        tmp_path, looked_up(1, UPDATE, image=other), connected(2, 50001, image=other)
    )

    assert kept_ports(root, report(flow(50001))) == ([50001], {})


def test_an_address_no_windows_name_resolved_to_is_kept(tmp_path: Path) -> None:
    root = analysis_with(tmp_path, looked_up(1, UPDATE), connected(2, 50001, to="203.0.113.9"))

    assert kept_ports(root, report(flow(50001, "203.0.113.9"))) == ([50001], {})


def test_a_flow_sysmon_did_not_log_is_kept(tmp_path: Path) -> None:
    root = analysis_with(tmp_path, looked_up(1, UPDATE), connected(2, 50001))

    assert kept_ports(root, report(flow(50002))) == ([50002], {})


def test_a_source_port_the_sample_also_used_is_kept(tmp_path: Path) -> None:
    root = analysis_with(
        tmp_path,
        looked_up(1, UPDATE),
        connected(2, 50001),
        connected(3, 50001, pid=SAMPLE_PID, image=BENIGN),
    )

    assert kept_ports(root, report(flow(50001))) == ([50001], {})


def test_a_source_port_an_unknown_program_also_used_is_kept(tmp_path: Path) -> None:
    other = r"C:\ProgramData\abc\worker.exe"
    root = analysis_with(
        tmp_path,
        looked_up(1, UPDATE),
        connected(2, 50001),
        connected(3, 50001, pid=902, image=other),
    )

    assert kept_ports(root, report(flow(50001))) == ([50001], {})


def test_a_process_sysmon_could_not_name_is_found_by_its_pid(tmp_path: Path) -> None:
    """Short-lived Windows programs are gone before Sysmon reads their name for EID 3."""
    creation = started(
        1, pid=SERVICE_PID, guid_number=SERVICE_PID, command_line="svchost", image=SVCHOST
    )
    nameless = connected(3, 50001, image=UNKNOWN, process_guid=NULL_GUID)
    root = analysis_with(tmp_path, creation, looked_up(2, UPDATE), nameless)

    assert kept_ports(root, report(flow(50001))) == ([], {"windows-background": 1})


def test_a_process_nobody_can_name_is_kept(tmp_path: Path) -> None:
    nameless = connected(2, 50001, pid=901, image=UNKNOWN, process_guid=NULL_GUID)
    root = analysis_with(tmp_path, looked_up(1, UPDATE), nameless)

    assert kept_ports(root, report(flow(50001))) == ([50001], {})


def test_sysmons_own_certificate_checks_are_tooling(tmp_path: Path) -> None:
    root = analysis_with(tmp_path, connected(1, 50001, image=r"C:\Windows\Sysmon64.exe"))

    assert kept_ports(root, report(flow(50001))) == ([], {"cape-tooling": 1})


@pytest.mark.parametrize("with_folder", [True, False])
def test_without_a_sysmon_log_nothing_is_hidden(tmp_path: Path, with_folder: bool) -> None:
    given = report(flow(50001), dns=[{"request": UPDATE, "type": "A"}])
    root = tmp_path if with_folder else None

    assert kept_ports(root, given) == ([50001], {})
    assert kept_names(root, given) == [UPDATE]


def test_a_windows_lookup_is_hidden_and_an_unknown_one_kept(tmp_path: Path) -> None:
    root = analysis_with(tmp_path, looked_up(1, UPDATE))
    given = report(dns=[{"request": UPDATE, "type": "A"}, {"request": EVIL, "type": "A"}])

    assert kept_names(root, given) == [EVIL]


def test_a_windows_name_the_sample_looked_up_is_kept(tmp_path: Path) -> None:
    given = report(
        dns=[{"request": UPDATE, "type": "A"}],
        calls=[call("getaddrinfo", {"NodeName": UPDATE})],
    )
    by_capemon = analysis_with(tmp_path / "a", looked_up(1, UPDATE))
    by_sysmon = analysis_with(tmp_path / "b", looked_up(1, UPDATE, pid=SAMPLE_PID, image=BENIGN))

    assert kept_names(by_capemon, given) == [UPDATE]
    assert kept_names(by_sysmon, report(dns=[{"request": UPDATE, "type": "A"}])) == [UPDATE]


def test_windows_connectivity_probe_is_hidden(tmp_path: Path) -> None:
    host = "www.msftconnecttest.com"
    root = analysis_with(tmp_path, looked_up(1, host))
    probe = {"host": host, "uri": f"http://{host}/connecttest.txt", "method": "GET", "port": 80}
    other = {"host": EVIL, "uri": f"http://{EVIL}/a", "method": "GET", "port": 80}

    events = list(CapeNetworkNormalizer().normalise(report(http=[probe, other]), context_of(root)))

    assert [event["url"]["full"] for event in events] == [f"http://{EVIL}/a"]


# --- the baseline --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("image", "pattern"),
    [
        (r"C:\Windows\System32\svchost.exe", r"c:\windows\system32\svchost.exe"),
        (
            r"C:\Users\Isabel\AppData\Local\Microsoft\OneDrive\25.087.0506.0001\a.exe",
            r"c:\users\*\appdata\local\microsoft\onedrive\*\a.exe",
        ),
        (
            r"C:\Program Files\WindowsApps\Microsoft.Hub_18.1903.1152.0_x64__8wekyb3d8bbwe\b.exe",
            r"c:\program files\windowsapps\microsoft.hub_*\b.exe",
        ),
        (
            r"C:\ProgramData\Microsoft\Windows Defender\Platform\4.18.25-0\MsMpEng.exe",
            r"c:\programdata\microsoft\windows defender\platform\*\msmpeng.exe",
        ),
    ],
)
def test_an_image_pattern_leaves_out_the_account_and_the_version(image: str, pattern: str) -> None:
    assert image_pattern(image) == pattern


def test_a_name_is_known_whatever_its_case_and_by_a_wildcard_parent() -> None:
    baseline = WindowsBaseline(frozenset(), frozenset({UPDATE, "*.microsoftaik.azure.net"}))

    assert baseline.knows_name("CTLDL.WindowsUpdate.com.")
    assert baseline.knows_name("-keyid-1.microsoftaik.azure.net")
    assert not baseline.knows_name("microsoftaik.azure.net.evil.example")
    assert not baseline.knows_name("x" + UPDATE)


def test_the_shipped_baseline_covers_both_windows_and_not_the_self_test_sample() -> None:
    baseline = windows_baseline()

    assert baseline.knows_name(UPDATE)
    assert baseline.knows_name("wdcp.microsoft.com")
    assert baseline.knows_image(SVCHOST)
    assert not baseline.knows_name("tartarus-selftest.example")
    assert not baseline.knows_image(BENIGN)
