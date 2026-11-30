"""The fake hosts announce themselves to the guest, so its neighbor table is not empty.

Windows records a machine in its neighbor table only when it talks to it or is asked by it, so a
guest on the fake LAN had an empty table and a sample that reads it (`arp -a`, `GetIpNetTable`) to
choose its targets found no one. While a session is open, each fake host sends the guest an ARP
request. Windows answers it and remembers the sender, which is how a real LAN fills the table.

The requests go to the guest's own MAC address and never to the broadcast address, so another guest
on the bridge never sees a host of a preset it was not given. They come from the container, so they
do not pass the bridge's from-guest checks. Every fake host has the bridge's MAC, as it does when
it answers ARP itself (docs/features/fake-lan.md).
"""

import ipaddress
import socket
import struct
import threading
from collections.abc import Callable, Iterable
from typing import Any, Protocol

# A Windows entry that nobody refreshes goes stale within minutes; this keeps one fresh.
PERIOD_S = 20.0
ETHERTYPE_ARP = 0x0806
HARDWARE_ETHERNET = 1
PROTOCOL_IPV4 = 0x0800
ARP_REQUEST = 1
ARP_TABLE = "/proc/net/arp"
ARP_COMPLETE = 0x2
ARP_COLUMNS = 6
BROADCAST = b"\xff" * 6
MAC_BYTES = 6

type Log = Callable[[str], None]


def _packed(address: str) -> bytes:
    try:
        return ipaddress.IPv4Address(address).packed
    except ValueError:
        raise ValueError(f"{address[:40]!r} is not a dotted IPv4 address") from None


def arp_request(
    sender_mac: bytes, sender_address: str, target_mac: bytes, target_address: str
) -> bytes:
    """A unicast ARP request from `sender_address` to `target_address`, which is at `target_mac`."""
    if len(sender_mac) != MAC_BYTES or len(target_mac) != MAC_BYTES or target_mac == BROADCAST:
        raise ValueError("a request goes from one MAC address to another, never to everyone")
    ethernet = target_mac + sender_mac + struct.pack("!H", ETHERTYPE_ARP)
    arp = struct.pack(
        "!HHBBH6s4s6s4s",
        HARDWARE_ETHERNET,
        PROTOCOL_IPV4,
        MAC_BYTES,
        4,
        ARP_REQUEST,
        sender_mac,
        _packed(sender_address),
        target_mac,
        _packed(target_address),
    )
    return ethernet + arp


def mac_in_arp_table(table: str, address: str, device: str) -> bytes | None:
    """The MAC the kernel holds for `address` on `device`, from /proc/net/arp; None if it has no
    complete entry for it."""
    for line in table.splitlines()[1:]:
        columns = line.split()
        if len(columns) < ARP_COLUMNS or columns[0] != address or columns[5] != device:
            continue
        try:
            complete = int(columns[2], 16) & ARP_COMPLETE
            mac = bytes.fromhex(columns[3].replace(":", ""))
        except ValueError:
            continue
        if complete and len(mac) == MAC_BYTES and any(mac):
            return mac
    return None


class PacketSender:
    """Sends Ethernet frames out of the bridge; the raw socket is opened on the first send."""

    def __init__(self, bridge: str) -> None:
        self._bridge = bridge
        self._socket: Any = None

    def __call__(self, frame: bytes) -> None:
        if self._socket is None:
            opened = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)  # type: ignore[attr-defined]
            try:
                opened.bind((self._bridge, 0))
            except OSError:
                opened.close()
                raise
            self._socket = opened
        try:
            self._socket.send(frame)
        except OSError:
            self.close()
            raise

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None


def _read_arp_table() -> str:
    with open(ARP_TABLE, encoding="ascii", errors="replace") as table:
        return table.read()


def _read_bridge_mac(bridge: str) -> bytes:
    with open(f"/sys/class/net/{bridge}/address", encoding="ascii") as address:
        return bytes.fromhex(address.read().strip().replace(":", ""))


class ArpPulse:
    """Repeats `announce` every `period` seconds on a thread of its own until `stop`."""

    def __init__(  # noqa: PLR0913 - the collaborators a test replaces
        self,
        *,
        guest_address: str,
        host_addresses: Iterable[str],
        bridge: str,
        send: Callable[[bytes], None] | None = None,
        read_arp_table: Callable[[], str] = _read_arp_table,
        read_bridge_mac: Callable[[], bytes] | None = None,
        log: Log = lambda _message: None,
        period: float = PERIOD_S,
    ) -> None:
        self._guest = guest_address
        self._hosts = tuple(host_addresses)
        self._bridge = bridge
        self._sender = PacketSender(bridge)
        self._send = send if send is not None else self._sender
        self._read_arp_table = read_arp_table
        self._read_bridge_mac = read_bridge_mac or (lambda: _read_bridge_mac(bridge))
        self._log = log
        self._period = period
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._failing = False

    def announce(self) -> int:
        """One request per fake host; how many were sent. Nothing is sent, and nothing raised,
        while the guest's MAC is not known (it is not running yet) or the bridge cannot be used."""
        try:
            guest_mac = mac_in_arp_table(self._read_arp_table(), self._guest, self._bridge)
            if guest_mac is None:
                return 0
            bridge_mac = self._read_bridge_mac()
            return sum(self._send_one(bridge_mac, guest_mac, host) for host in self._hosts)
        except (OSError, ValueError) as failure:
            self._fail(failure)
            return 0

    def _send_one(self, bridge_mac: bytes, guest_mac: bytes, host: str) -> int:
        self._send(arp_request(bridge_mac, host, guest_mac, self._guest))
        self._failing = False
        return 1

    def _fail(self, failure: Exception) -> None:
        if not self._failing:
            self._log(f"lan: ARP announcements to {self._guest} failed: {failure}")
        self._failing = True

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name=f"lan-arp-{self._guest}", daemon=True
        )
        self._thread.start()

    def _run(self) -> None:
        while True:
            self.announce()
            if self._stopped.wait(self._period):
                return

    def stop(self) -> None:
        self._stopped.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=self._period)
        self._sender.close()


class _Pulse(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...


class ArpAnnouncements:
    """One pulse per open session: the control service starts it on open and stops it on close."""

    def __init__(
        self,
        bridge: str,
        *,
        pulse_factory: Callable[..., _Pulse] = ArpPulse,
        log: Log = lambda _message: None,
    ) -> None:
        self._bridge = bridge
        self._pulse_factory = pulse_factory
        self._log = log
        self._pulses: dict[str, _Pulse] = {}
        self._lock = threading.Lock()

    def start(self, key: str, guest_address: str, host_addresses: Iterable[str]) -> None:
        pulse = self._pulse_factory(
            guest_address=guest_address,
            host_addresses=tuple(host_addresses),
            bridge=self._bridge,
            log=self._log,
        )
        with self._lock:
            earlier = self._pulses.pop(key, None)
            self._pulses[key] = pulse
        if earlier is not None:
            earlier.stop()
        pulse.start()

    def stop(self, key: str) -> None:
        with self._lock:
            pulse = self._pulses.pop(key, None)
        if pulse is not None:
            pulse.stop()

    def stop_all(self) -> None:
        with self._lock:
            pulses = list(self._pulses.values())
            self._pulses.clear()
        for pulse in pulses:
            pulse.stop()
