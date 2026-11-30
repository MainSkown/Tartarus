"""A session's raw conversations as a pcap file, so the bytes outlive routes that record none.

The daemon sees TCP payload, not packets, so the IP and TCP headers are made up around it: the
addresses, ports, order and bytes are what happened; sequence numbers start at 1 and checksums are
left zero. Linktype RAW (101): each record starts at the IPv4 header.

Like the session log, writing never raises into a service, and the file is bounded.
"""

import ipaddress
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lan_sim.clock import Clock
from lan_sim.events import Endpoint
from lan_sim.limits import Limits

_FILE_HEADER = struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 101)
_RECORD = struct.Struct("<IIII")
_IPV4 = struct.Struct("!BBHHHBBH4s4s")
_TCP = struct.Struct("!HHIIBBHHH")
_SEGMENT = 16 * 1024
_PUSH_ACK = 0x18

type Keep = Callable[[bytes, bool], None]


class SessionCapture:
    """Opened on the first byte kept, so a session that keeps nothing leaves no file."""

    def __init__(self, path: Path, clock: Clock, limits: Limits) -> None:
        self._path = path
        self._clock = clock
        self._limits = limits
        self._handle: Any = None
        self._written = 0
        self._closed = False

    def connection(self, guest: Endpoint, host: Endpoint) -> Keep:
        """`keep(payload, inbound)` for one connection, with its own byte cap."""
        sent = {True: 0, False: 0}

        def keep(payload: bytes, inbound: bool) -> None:
            room = self._limits.max_capture_bytes_per_connection - sum(sent.values())
            kept = payload[: max(0, room)]
            source, destination = (guest, host) if inbound else (host, guest)
            for start in range(0, len(kept), _SEGMENT):
                segment = kept[start : start + _SEGMENT]
                self._write(source, destination, 1 + sent[inbound], 1 + sent[not inbound], segment)
                sent[inbound] += len(segment)

        return keep

    def _write(
        self, source: Endpoint, destination: Endpoint, seq: int, ack: int, payload: bytes
    ) -> None:
        tcp = _TCP.pack(source.port, destination.port, seq, ack, 5 << 4, _PUSH_ACK, 65535, 0, 0)
        total = _IPV4.size + len(tcp) + len(payload)
        ip = _IPV4.pack(
            0x45,
            0,
            total,
            0,
            0,
            128,
            6,
            0,
            ipaddress.IPv4Address(source.ip).packed,
            ipaddress.IPv4Address(destination.ip).packed,
        )
        moment = self._clock.now().timestamp()
        record = _RECORD.pack(int(moment), int(moment % 1 * 1_000_000), total, total)
        self._append(record + ip + tcp + payload)

    def _append(self, record: bytes) -> None:
        if self._closed or self._written + len(record) > self._limits.max_capture_bytes_per_session:
            return
        try:
            if self._handle is None:
                self._handle = open(self._path, "ab")  # noqa: SIM115
                if self._handle.tell() == 0:
                    self._handle.write(_FILE_HEADER)
            self._handle.write(record)
            self._handle.flush()
        except OSError:
            return
        self._written += len(record)

    def close(self) -> None:
        self._closed = True
        if self._handle is not None:
            self._handle.close()
            self._handle = None
