"""The fake hosts announce themselves to the guest (bin/lan_arp.py).

Windows records a machine in its neighbor table only when it talks to it or is asked by it, so a
guest on the fake LAN had an empty table and a sample that reads it (`arp -a`) found no one. While a
session is open each fake host sends the guest an ARP request, which Windows answers and remembers.

The requests go to the guest's own MAC address and never to the broadcast address, so another
guest on the bridge never sees a host of a preset it was not given.
"""

import importlib
import threading
from typing import ClassVar

import pytest

lan_arp = importlib.import_module("lan_arp")

BRIDGE_MAC = "52:54:00:7c:43:d3"
GUEST_MAC = "52:54:00:aa:bb:cc"
GUEST = "192.168.150.12"
HOST_MACS = {"192.168.150.208": "00:14:22:aa:00:01", "192.168.150.209": "00:1b:a9:bb:00:02"}
HOSTS = tuple(HOST_MACS.items())

ARP_TABLE = f"""IP address       HW type     Flags       HW address            Mask     Device
192.168.150.1    0x1         0x2         {BRIDGE_MAC}     *        tt-guest
{GUEST}   0x1         0x2         {GUEST_MAC}     *        tt-guest
192.168.150.13   0x1         0x0         00:00:00:00:00:00     *        tt-guest
192.168.150.14   0x1         0x2         52:54:00:11:22:33     *        eth2
"""


def mac(text: str) -> bytes:
    return bytes.fromhex(text.replace(":", ""))


# --- the frame ------------------------------------------------------------------------------------


def test_the_frame_is_an_ethernet_arp_request_from_the_fake_host_to_the_guest():
    frame = lan_arp.arp_request(mac(BRIDGE_MAC), "192.168.150.208", mac(GUEST_MAC), GUEST)

    assert frame == bytes.fromhex(
        "525400aabbcc"  # to the guest's MAC
        "5254007c43d3"  # from the bridge's MAC
        "0806"  # ARP
        "0001"
        "0800"
        "06"
        "04"
        "0001"  # Ethernet, IPv4, request
        "5254007c43d3"
        "c0a896d0"  # sender: the bridge's MAC, 192.168.150.208
        "525400aabbcc"
        "c0a8960c"  # target: the guest's MAC, 192.168.150.12
    )


def test_the_frame_is_never_a_broadcast():
    frame = lan_arp.arp_request(mac(BRIDGE_MAC), HOSTS[0][0], mac(GUEST_MAC), GUEST)

    assert frame[:6] != b"\xff" * 6
    assert frame[:6] == mac(GUEST_MAC)


def test_a_request_to_everyone_is_refused():
    with pytest.raises(ValueError, match="never to everyone"):
        lan_arp.arp_request(mac(BRIDGE_MAC), HOSTS[0][0], b"\xff" * 6, GUEST)


@pytest.mark.parametrize("address", ["192.168.150", "192.168.150.300", "not an address", ""])
def test_an_address_that_is_not_dotted_ipv4_is_refused(address):
    with pytest.raises(ValueError, match="address"):
        lan_arp.arp_request(mac(BRIDGE_MAC), address, mac(GUEST_MAC), GUEST)


# --- the neighbor table ---------------------------------------------------------------------------


def test_the_guests_mac_is_read_from_its_complete_entry_on_the_bridge():
    assert lan_arp.mac_in_arp_table(ARP_TABLE, GUEST, "tt-guest") == mac(GUEST_MAC)


@pytest.mark.parametrize(
    ("address", "why"),
    [
        ("192.168.150.13", "an incomplete entry has no address yet"),
        ("192.168.150.14", "an entry on another interface is not the guest's"),
        ("192.168.150.99", "an address the table does not list"),
    ],
)
def test_no_mac_is_found_for_an_entry_that_cannot_be_used(address, why):
    assert lan_arp.mac_in_arp_table(ARP_TABLE, address, "tt-guest") is None, why


def test_a_table_that_is_not_what_proc_net_arp_looks_like_finds_nothing():
    assert lan_arp.mac_in_arp_table("garbage\n\x00\xff", GUEST, "tt-guest") is None
    assert lan_arp.mac_in_arp_table("", GUEST, "tt-guest") is None


# --- one pulse ------------------------------------------------------------------------------------


class Sent(list):
    def __call__(self, frame: bytes) -> None:
        self.append(frame)


def pulse(sent, *, table=ARP_TABLE, log=None, period=0.01):
    return lan_arp.ArpPulse(
        guest_address=GUEST,
        hosts=HOSTS,
        bridge="tt-guest",
        send=sent,
        read_arp_table=lambda: table,
        log=log or (lambda _message: None),
        period=period,
    )


def test_one_request_per_fake_host_goes_to_the_guest_from_that_hosts_own_mac():
    sent = Sent()

    count = pulse(sent).announce()

    assert count == 2
    assert [frame[28:32] for frame in sent] == [
        bytes([192, 168, 150, 208]),
        bytes([192, 168, 150, 209]),
    ]
    assert {frame[:6] for frame in sent} == {mac(GUEST_MAC)}
    assert [frame[6:12] for frame in sent] == [mac(HOST_MACS[a]) for a, _ in HOSTS]
    assert [frame[22:28] for frame in sent] == [frame[6:12] for frame in sent]


def test_nothing_is_sent_while_the_guest_has_no_known_address():
    sent = Sent()

    assert pulse(sent, table="IP address HW type Flags HW address Mask Device\n").announce() == 0
    assert sent == []


def test_a_send_that_fails_is_said_once_and_does_not_stop_the_pulse():
    messages = []

    def refuse(_frame):
        raise OSError(19, "No such device")

    running = pulse(refuse, log=messages.append)

    assert running.announce() == 0
    assert running.announce() == 0
    assert len(messages) == 1
    assert "No such device" in messages[0]


def test_a_failure_that_ended_is_said_again_when_it_comes_back():
    messages = []
    failing = [True]
    sent = Sent()

    def sometimes(frame):
        if failing[0]:
            raise OSError("down")
        sent(frame)

    running = pulse(sometimes, log=messages.append)
    running.announce()
    failing[0] = False
    assert running.announce() == 2
    failing[0] = True
    running.announce()

    assert len(messages) == 2


def test_an_unreadable_neighbor_table_sends_nothing_and_does_not_raise():
    def unreadable():
        raise OSError("no /proc")

    sent = Sent()
    running = lan_arp.ArpPulse(
        guest_address=GUEST,
        hosts=HOSTS,
        bridge="tt-guest",
        send=sent,
        read_arp_table=unreadable,
        log=lambda _message: None,
        period=0.01,
    )

    assert running.announce() == 0


def test_the_pulse_repeats_until_it_is_stopped_and_then_is_silent():
    sent = Sent()
    enough = threading.Event()

    def counting(frame):
        sent(frame)
        if len(sent) >= 6:
            enough.set()

    running = pulse(counting, period=0.01)
    running.start()
    assert enough.wait(5), "the pulse did not repeat"
    running.stop()
    stopped_at = len(sent)
    threading.Event().wait(0.1)

    assert len(sent) == stopped_at


def test_stopping_a_pulse_that_never_started_is_harmless():
    pulse(Sent()).stop()


# --- the sessions' announcements ------------------------------------------------------------------


class FakePulse:
    instances: ClassVar[list["FakePulse"]] = []

    def __init__(self, **options):
        self.options = options
        self.started = 0
        self.stopped = 0
        FakePulse.instances.append(self)

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


@pytest.fixture
def announcements():
    FakePulse.instances = []
    return lan_arp.ArpAnnouncements("tt-guest", pulse_factory=FakePulse, log=lambda _m: None)


def test_a_session_gets_a_pulse_with_its_guest_and_its_hosts(announcements):
    announcements.start("analysis-7", GUEST, HOSTS)

    [only] = FakePulse.instances
    assert only.started == 1
    assert only.options["guest_address"] == GUEST
    assert tuple(only.options["hosts"]) == HOSTS
    assert only.options["bridge"] == "tt-guest"


def test_stopping_a_session_stops_its_pulse_and_forgets_it(announcements):
    announcements.start("analysis-7", GUEST, HOSTS)

    announcements.stop("analysis-7")
    announcements.stop("analysis-7")

    assert FakePulse.instances[0].stopped == 1


def test_a_session_started_again_replaces_its_pulse(announcements):
    announcements.start("analysis-7", GUEST, HOSTS)
    announcements.start("analysis-7", GUEST, HOSTS[:1])

    first, second = FakePulse.instances
    assert (first.stopped, second.started) == (1, 1)


def test_sessions_do_not_stop_each_others_pulses(announcements):
    announcements.start("analysis-7", GUEST, HOSTS)
    announcements.start("analysis-8", "192.168.150.13", HOSTS)

    announcements.stop("analysis-7")

    first, second = FakePulse.instances
    assert (first.stopped, second.stopped) == (1, 0)


def test_stopping_every_pulse_leaves_none_running(announcements):
    announcements.start("analysis-7", GUEST, HOSTS)
    announcements.start("analysis-8", "192.168.150.13", HOSTS)

    announcements.stop_all()

    assert [pulse.stopped for pulse in FakePulse.instances] == [1, 1]
