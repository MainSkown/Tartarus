import struct
from dataclasses import replace

from lan_sim.capture import SessionCapture
from lan_sim.clock import SystemClock
from lan_sim.events import Endpoint
from lan_sim.limits import Limits

GUEST = Endpoint("192.168.150.12", 50100)
HOST = Endpoint("192.168.150.208", 445)


def capture_in(path, **limits):
    return SessionCapture(path, SystemClock(), replace(Limits(), **limits))


def packets(path):
    """(source ip, destination ip, sequence number, payload) of every record."""
    data = path.read_bytes()[24:]
    while data:
        length = struct.unpack_from("<I", data, 8)[0]
        packet, data = data[16 : 16 + length], data[16 + length :]
        sequence = struct.unpack_from("!I", packet, 24)[0]
        yield packet[12:16], packet[16:20], sequence, packet[40:]


def test_each_direction_is_a_stream_from_its_sender(tmp_path):
    path = tmp_path / "session.pcap"
    capture = capture_in(path)
    keep = capture.connection(GUEST, HOST)

    keep(b"ask", True)
    keep(b"answer", False)
    keep(b"more", True)
    capture.close()

    guest, host = bytes([192, 168, 150, 12]), bytes([192, 168, 150, 208])
    assert list(packets(path)) == [
        (guest, host, 1, b"ask"),
        (host, guest, 1, b"answer"),
        (guest, host, 4, b"more"),
    ]


def test_a_connection_is_cut_at_its_cap(tmp_path):
    path = tmp_path / "session.pcap"
    keep = capture_in(path, max_capture_bytes_per_connection=10).connection(GUEST, HOST)

    keep(b"x" * 8, True)
    keep(b"y" * 8, True)
    keep(b"z" * 8, True)

    assert [payload for *_, payload in packets(path)] == [b"x" * 8, b"y" * 2]


def test_the_file_never_passes_the_session_cap(tmp_path):
    path = tmp_path / "session.pcap"
    capture = capture_in(path, max_capture_bytes_per_session=300)

    for port in range(20):
        capture.connection(Endpoint(GUEST.ip, 50000 + port), HOST)(b"x" * 64, True)

    assert path.stat().st_size <= 24 + 300


def test_a_capture_that_cannot_be_written_stays_quiet(tmp_path):
    capture = capture_in(tmp_path / "missing" / "session.pcap")

    capture.connection(GUEST, HOST)(b"x", True)
    capture.close()
