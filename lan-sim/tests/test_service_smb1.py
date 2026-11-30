"""SMBv1 on an unpatched fake host: the MS17-010 check, the backdoor probe and the exploit.

The check is driven by impacket's own SMB1 client. The exploit-shaped messages are headers around
zero bytes: they have the commands the exploit uses and nothing of the exploit itself.
"""

import socket
import struct

import pytest
from impacket.smbconnection import SMB_DIALECT
from test_service_smb_support import FQDN, GUEST, HOST_ADDRESS, SmbWorld

NOT_UNPATCHED = {}
UNPATCHED = {"ms17_010": True}
STATUS_INSUFF_SERVER_RESOURCES = 0xC0000205
STATUS_NOT_IMPLEMENTED = 0xC0000002
HEADER = struct.Struct("<4sBIBHH8sHHHHH")

NEGOTIATE, SESSION_SETUP, TREE_CONNECT = 0x72, 0x73, 0x75
TRANS2, TRANS2_SECONDARY, ECHO, NT_TRANSACT = 0x32, 0x33, 0x2B, 0xA0


def world(tmp_path, options=UNPATCHED, **limits):
    return SmbWorld(tmp_path, options=options, **limits)


def peek_named_pipe(client) -> int:
    """The MS17-010 check, as scanners and WannaCry do it; the NT status of the answer."""
    server = client.getSMBServer()
    tree = client.connectTree("IPC$")
    server.send_trans(tree, struct.pack("<HH", 0x23, 0), "\\PIPE\\\x00", "", "")
    reply = server.recvSMB()
    return _status(reply)


def _status(reply) -> int:
    return reply["ErrorClass"] | reply["_reserved"] << 8 | reply["ErrorCode"] << 16


def legacy_client(world):
    client = world.client(login=False, preferredDialect=SMB_DIALECT)
    client.login("", "")
    return client


def test_an_unpatched_host_answers_the_ms17_010_check_as_vulnerable(tmp_path):
    with world(tmp_path) as running:
        client = legacy_client(running)
        status = peek_named_pipe(client)
        client.close()

    assert status == STATUS_INSUFF_SERVER_RESOURCES
    [check] = running.requests("smb1 ms17-010 check")
    assert check["host"] == FQDN
    assert [r["share"] for r in running.records("share-access")] == ["IPC$"]


class RawSmb1:
    def __init__(self, port: int) -> None:
        self.socket = socket.create_connection((HOST_ADDRESS, port), 5, source_address=(GUEST, 0))
        self.mid = 0

    def send(self, command: int, words: bytes = b"", data: bytes = b"", mid: int = 64) -> None:
        header = HEADER.pack(
            b"\xffSMB", command, 0, 0x18, 0xC007, 0, bytes(8), 0, 0x0800, 0xFEFF, 0x0800, mid
        )
        body = header + bytes([len(words) // 2]) + words + struct.pack("<H", len(data)) + data
        self.socket.sendall(b"\x00" + len(body).to_bytes(3, "big") + body)

    def receive(self) -> tuple[int, int, int, bytes]:
        """(command, NT status, multiplex id, everything after the header)."""
        length = int.from_bytes(self._exactly(4)[1:], "big")
        frame = self._exactly(length)
        fields = HEADER.unpack_from(frame)
        return fields[1], fields[2], fields[11], frame[HEADER.size :]

    def _exactly(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.socket.recv(size - len(data))
            if not chunk:
                raise ConnectionResetError
            data += chunk
        return data

    def negotiate(self) -> None:
        self.send(NEGOTIATE, data=b"\x02LANMAN1.0\x00\x02NT LM 0.12\x00")

    def log_in(self) -> None:
        self.negotiate()
        self.receive()
        self.send(SESSION_SETUP, words=bytes(26), data=bytes(8))
        self.receive()
        self.send(TREE_CONNECT, words=bytes(8), data=b"\x00\\\\10.0.0.1\\IPC$\x00?????\x00")
        self.receive()

    def close(self) -> None:
        self.socket.close()


def trans2_words(subcommand: int) -> bytes:
    return bytes(26) + struct.pack("<BBH", 1, 0, subcommand)


def test_negotiate_picks_nt_lm_and_offers_no_extended_security(tmp_path):
    with world(tmp_path) as running:
        raw = RawSmb1(running.port)
        raw.negotiate()
        command, status, _, rest = raw.receive()
        raw.close()

    assert (command, status) == (NEGOTIATE, 0)
    word_count, dialect = struct.unpack_from("<BH", rest)
    assert (word_count, dialect) == (17, 1)
    capabilities = struct.unpack_from("<I", rest, 1 + 19)[0]
    assert not capabilities & 0x80000000


def test_the_other_hosts_still_refuse_smb1(tmp_path):
    with world(tmp_path, options=NOT_UNPATCHED) as running:
        raw = RawSmb1(running.port)
        raw.negotiate()
        command, _, _, rest = raw.receive()
        raw.close()

    word_count, dialect = struct.unpack_from("<BH", rest)
    assert (command, word_count, dialect) == (NEGOTIATE, 1, 0xFFFF)


def test_the_backdoor_probe_is_told_nothing_is_installed(tmp_path):
    with world(tmp_path) as running:
        raw = RawSmb1(running.port)
        raw.log_in()
        raw.send(TRANS2, words=trans2_words(0x000E), mid=65)
        command, status, mid, _ = raw.receive()
        raw.close()

    # An installed backdoor answers with the multiplex id raised by 16.
    assert (command, status, mid) == (TRANS2, STATUS_NOT_IMPLEMENTED, 65)
    assert len(running.requests("smb1 doublepulsar probe")) == 1


def test_the_exploit_is_recorded_once_and_never_answered_as_a_success(tmp_path):
    payload = bytes(4096)
    with world(tmp_path) as running:
        raw = RawSmb1(running.port)
        raw.log_in()
        raw.send(NT_TRANSACT, words=bytes(38), data=payload)
        interim = raw.receive()
        raw.send(TRANS2_SECONDARY, words=bytes(18), data=payload)
        raw.send(TRANS2_SECONDARY, words=bytes(18), data=payload)
        raw.send(ECHO, words=struct.pack("<H", 1), data=b"ping")
        echoed = raw.receive()
        raw.close()

    assert interim[:2] == (NT_TRANSACT, 0)
    # Nothing answered the secondaries: the next reply is the echo's.
    assert echoed[0] == ECHO
    assert echoed[3].endswith(b"ping")
    assert len(running.requests("smb1 ms17-010 exploit")) == 1


def test_a_secondary_without_a_transaction_is_not_called_an_exploit(tmp_path):
    with world(tmp_path) as running:
        raw = RawSmb1(running.port)
        raw.log_in()
        raw.send(TRANS2_SECONDARY, words=bytes(18), data=bytes(16))
        raw.send(ECHO, words=struct.pack("<H", 1), data=b"ping")
        raw.receive()
        raw.close()

    assert running.requests("smb1 ms17-010 exploit") == []


def test_the_conversation_is_kept_as_a_capture(tmp_path):
    marker = b"MARKER-inside-the-exploit-data"
    with world(tmp_path) as running:
        raw = RawSmb1(running.port)
        raw.log_in()
        raw.send(NT_TRANSACT, words=bytes(38), data=marker)
        raw.receive()
        raw.close()

    capture = running.layout.capture_file(running.key).read_bytes()
    magic, linktype = struct.unpack_from("<I16xI", capture)
    assert (magic, linktype) == (0xA1B2C3D4, 101)
    assert marker in capture


def test_an_smb2_conversation_is_captured_too(tmp_path):
    with world(tmp_path, options=NOT_UNPATCHED) as running:
        running.client().close()

    assert b"\xfeSMB" in running.layout.capture_file(running.key).read_bytes()


def test_broken_smb1_after_the_negotiate_ends_the_connection_quietly(tmp_path):
    with world(tmp_path) as running:
        raw = RawSmb1(running.port)
        raw.negotiate()
        raw.receive()
        raw.socket.sendall(b"\x00\x00\x00\x05\xffSMB\x32")
        with pytest.raises(ConnectionError):
            raw.receive()
        raw.close()

    assert len(running.requests("malformed-smb")) == 1


def test_smb1_connections_may_read_more_than_the_login_budget(tmp_path):
    with world(tmp_path, max_bytes_read_per_connection=2048) as running:
        raw = RawSmb1(running.port)
        raw.log_in()
        raw.send(NT_TRANSACT, words=bytes(38), data=bytes(60_000))
        interim = raw.receive()
        raw.close()

    assert interim[:2] == (NT_TRANSACT, 0)
