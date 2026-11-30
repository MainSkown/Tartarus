"""The guest's DNS: dnsmasq on the gateway refuses chosen names and forwards the rest to INetSim.

INetSim answers every name with the gateway, so a sample that checks a kill-switch domain (WannaCry
exits when it resolves and its page loads) always saw it "registered". The names in the blocklist
get NXDOMAIN instead (bin/guest_dns.py, bin/guest-dns-config).
"""

import importlib
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_control_http import load_script

from guest_engine import firewall

guest_dns = importlib.import_module("guest_dns")
guest_dns_config = load_script("guest-dns-config")

CAPE = Path(__file__).resolve().parents[1]
REPOSITORY = CAPE.parent
GATEWAY = "192.168.150.1"
KILL_SWITCH = "www.iuqerfsodp9ifjaposdfjhgosurijfaewrwergwea.com"
SHIPPED_LIST = REPOSITORY / "guest" / "dns" / "blocked-names.txt"


@pytest.fixture
def messages() -> list[str]:
    return []


def local_names(config: str) -> list[str]:
    return re.findall(r"^local=/(.+)/$", config, re.MULTILINE)


def test_each_blocked_name_is_one_local_line_so_dnsmasq_answers_nxdomain(messages):
    config = guest_dns.render(GATEWAY, f"{KILL_SWITCH}\nexample.test\n", messages.append)

    assert local_names(config) == [KILL_SWITCH, "example.test"]
    assert messages == []


def test_everything_else_goes_to_inetsim_on_its_own_port(messages):
    config = guest_dns.render(GATEWAY, "", messages.append)

    assert f"server={GATEWAY}#{guest_dns.INETSIM_DNS_PORT}" in config.splitlines()
    assert "no-resolv" in config.splitlines()


def test_it_listens_on_the_gateway_only_and_keeps_no_answers(messages):
    lines = guest_dns.render(GATEWAY, "", messages.append).splitlines()

    assert f"listen-address={GATEWAY}" in lines
    assert "bind-interfaces" in lines
    assert "cache-size=0" in lines
    assert "port=53" in lines


def test_comments_blank_lines_case_and_a_trailing_dot_are_tolerated(messages):
    text = "# kill switches\n\n  WWW.Example.TEST.  # the dot and case\nother.test # note\n"

    names = guest_dns.blocked_names(text, messages.append)

    assert names == ["www.example.test", "other.test"]
    assert messages == []


def test_a_name_listed_twice_is_blocked_once(messages):
    assert guest_dns.blocked_names("a.test\nA.TEST\na.test.\n", messages.append) == ["a.test"]


@pytest.mark.parametrize(
    ("line", "why"),
    [
        ("com", "at least two labels"),
        ("a..test", "empty label"),
        ("-a.test", "hyphen"),
        ("a_b.test", "only"),
        ("*.example.test", "only"),
        ("a.test/b", "only"),
        ("a.test=b", "only"),
        ("a.test\x00b", "only"),
        ("ex ample.test", "only"),
        ("bücher.test", "only"),
        ("a." + "b" * 64 + ".test", "63"),
        ("a." * 130 + "test", "253"),
    ],
)
def test_a_line_that_is_not_a_plain_dns_name_is_skipped_and_said_so(messages, line, why):
    assert guest_dns.blocked_names(f"{line}\nkeep.test\n", messages.append) == ["keep.test"]

    [message] = messages
    assert why in message


def test_a_line_cannot_smuggle_a_dnsmasq_option_into_the_config(messages):
    hostile = "x.test\nuser=root\nserver=/y.test/6.6.6.6\nconf-file=/etc/shadow"

    config = guest_dns.render(GATEWAY, hostile, messages.append)

    assert local_names(config) == ["x.test"]
    assert "user=root" not in config
    assert "6.6.6.6" not in config
    assert "/etc/shadow" not in config


def test_the_config_has_no_blocked_names_when_there_is_no_list(messages):
    config = guest_dns.render(GATEWAY, "", messages.append)

    assert local_names(config) == []


def test_the_number_of_blocked_names_is_bounded(messages):
    text = "".join(f"n{index}.test\n" for index in range(guest_dns.MAX_NAMES + 5))

    names = guest_dns.blocked_names(text, messages.append)

    assert len(names) == guest_dns.MAX_NAMES
    assert any("more than" in message for message in messages)


def test_an_unreadable_list_blocks_nothing_and_says_so(tmp_path, messages):
    assert guest_dns.read_blocklist(tmp_path / "missing.txt", messages.append) == ""

    [message] = messages
    assert "missing.txt" in message


def test_a_list_that_is_not_text_blocks_nothing(tmp_path, messages):
    path = tmp_path / "binary.txt"
    path.write_bytes(b"\xff\xfe\x00 not utf-8")

    assert guest_dns.read_blocklist(path, messages.append) == ""
    assert messages


def test_a_list_far_larger_than_any_real_one_is_not_read(tmp_path, messages):
    path = tmp_path / "huge.txt"
    path.write_bytes(b"a.test\n" * guest_dns.MAX_LIST_BYTES)

    assert guest_dns.read_blocklist(path, messages.append) == ""
    assert any("larger" in message for message in messages)


def test_the_shipped_list_blocks_the_wannacry_kill_switch_and_is_valid(messages):
    names = guest_dns.blocked_names(SHIPPED_LIST.read_text(), messages.append)

    assert KILL_SWITCH in names
    assert messages == []


def test_the_launcher_prints_the_config_for_the_environment(tmp_path, capsys):
    blocklist = tmp_path / "names.txt"
    blocklist.write_text("one.test\n")

    status = guest_dns_config.main(
        {"GUEST_GATEWAY_IP": "10.77.3.1", "GUEST_DNS_BLOCKLIST": str(blocklist)}
    )

    output = capsys.readouterr()
    assert status == 0
    assert "listen-address=10.77.3.1" in output.out
    assert local_names(output.out) == ["one.test"]


def test_the_launcher_without_a_gateway_fails_instead_of_guessing(capsys):
    assert guest_dns_config.main({}) == 1
    assert "GUEST_GATEWAY_IP" in capsys.readouterr().err


def test_the_launcher_with_a_missing_list_still_prints_a_working_config(tmp_path, capsys):
    status = guest_dns_config.main(
        {"GUEST_GATEWAY_IP": GATEWAY, "GUEST_DNS_BLOCKLIST": str(tmp_path / "gone.txt")}
    )

    output = capsys.readouterr()
    assert status == 0
    assert f"server={GATEWAY}#{guest_dns.INETSIM_DNS_PORT}" in output.out
    assert "gone.txt" in output.err


# --- the wiring ---------------------------------------------------------------------------------


def test_inetsim_listens_for_dns_on_the_port_dnsmasq_forwards_to():
    template = (CAPE / "templates" / "inetsim.conf").read_text()

    assert f"dns_bind_port {guest_dns.INETSIM_DNS_PORT}" in template.splitlines()


def test_a_guest_can_reach_dnsmasq_but_never_inetsims_dns_port():
    # Reaching INetSim's port directly would bypass the blocklist.
    reachable = {*firewall.GATEWAY_TCP_PORTS, *firewall.GATEWAY_UDP_PORTS}

    assert 53 in reachable
    assert guest_dns.INETSIM_DNS_PORT not in reachable


def test_dnsmasq_runs_beside_inetsim_once_the_guest_network_is_up():
    supervisord = (CAPE / "supervisord.conf").read_text()

    program = re.search(r"\[program:guest-dns\]\n((?:.+\n)+)", supervisord)
    assert program
    command = next(line for line in program[1].splitlines() if line.startswith("command="))
    assert "wait-then-exec guest-network" in command
    assert "--keep-in-foreground" in command
    assert "--conf-file=/etc/tartarus/guest-dns.conf" in command


def test_the_entrypoint_renders_the_config_before_anything_starts():
    entrypoint = (CAPE / "entrypoint.sh").read_text()

    assert "guest-dns-config" in entrypoint
    assert entrypoint.index("render_guest_dns_config\n") < entrypoint.index("exec setpriv")


# --- dnsmasq itself, when the machine has it -----------------------------------------------------

DNSMASQ = shutil.which("dnsmasq") or shutil.which("dnsmasq", path="/usr/sbin")


def ask(port: int, name: str) -> tuple[int, int]:
    """(response code, number of answers) of an A query to 127.0.0.1:`port`."""
    labels = b"".join(bytes([len(label)]) + label.encode() for label in name.split("."))
    query = struct.pack(">HHHHHH", 0x4242, 0x0100, 1, 0, 0, 0) + labels + b"\x00\x00\x01\x00\x01"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(3)
        client.sendto(query, ("127.0.0.1", port))
        reply = client.recv(512)
    return reply[3] & 15, struct.unpack(">H", reply[6:8])[0]


class FakeInetsim:
    """Answers every A query with one address, as INetSim does."""

    def __init__(self) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]

    def answer_one(self) -> None:
        query, peer = self.socket.recvfrom(512)
        reply = bytearray(query[:2] + b"\x81\x80" + query[4:6] + b"\x00\x01\x00\x00\x00\x00")
        reply += query[12:] + b"\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x7f\x00\x00\x01"
        self.socket.sendto(bytes(reply), peer)


@pytest.mark.skipif(DNSMASQ is None, reason="dnsmasq is not installed here")
def test_real_dnsmasq_refuses_the_blocked_name_and_forwards_the_rest(tmp_path, messages):
    inetsim = FakeInetsim()
    config = guest_dns.render("127.0.0.1", f"{KILL_SWITCH}\n", messages.append)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = re.sub(r"^port=53$", f"port={port}", config, flags=re.MULTILINE)
    config = re.sub(r"^user=.*\n|^group=.*\n", "", config, flags=re.MULTILINE)
    config = config.replace(f"#{guest_dns.INETSIM_DNS_PORT}", f"#{inetsim.port}")
    path = tmp_path / "dnsmasq.conf"
    path.write_text(config)
    server = subprocess.Popen(  # noqa: S603 - the binary found above, a config this test wrote
        [DNSMASQ, "--keep-in-foreground", f"--conf-file={path}"],
        stderr=subprocess.PIPE,
    )
    try:
        time.sleep(1)
        assert server.poll() is None, server.stderr.read().decode()
        assert ask(port, KILL_SWITCH) == (3, 0)
        inetsim.socket.settimeout(3)
        forwarded = threading.Thread(target=inetsim.answer_one)
        forwarded.start()
        assert ask(port, "example.org") == (0, 1)
        forwarded.join()
    finally:
        server.terminate()
        server.wait(5)
        inetsim.socket.close()
