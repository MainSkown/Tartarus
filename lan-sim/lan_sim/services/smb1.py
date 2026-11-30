"""SMBv1 on an unpatched fake host, only as far as an MS17-010 (EternalBlue) attack goes.

The host answers the vulnerability check as an unpatched Windows would, tells the DoublePulsar
probe that nothing is installed, and takes the exploit's messages without ever answering that they
worked. Of a request only the header and the few fields that choose the answer are read; what the
exploit carries is neither parsed nor run. The answers are the public scanners' contract
(Metasploit's `smb_ms17_010`, nmap's `smb-vuln-ms17-010`).

There is no SMBv1 file server here: anything else is told it is not implemented.
"""

import secrets
import struct
from dataclasses import dataclass, replace

from lan_sim.service import Connection
from lan_sim.services.smb_store import filetime
from lan_sim.services.smb_wire import SMB1_MAGIC, SmbFormatError, frame_message, read_frame

DIALECT = "NT LM 0.12"
MAX_FRAME_BYTES = 128 * 1024
# One exploit connection sends about 70 KiB; the default pre-login budget is 64 KiB.
READ_BUDGET = 1024 * 1024

NEGOTIATE = 0x72
SESSION_SETUP = 0x73
LOGOFF = 0x74
TREE_CONNECT = 0x75
TREE_DISCONNECT = 0x71
ECHO = 0x2B
TRANSACTION = 0x25
TRANSACTION2 = 0x32
TRANSACTION2_SECONDARY = 0x33
NT_TRANSACT = 0xA0
SECONDARIES = (0x26, TRANSACTION2_SECONDARY, 0xA1)

PEEK_NAMED_PIPE = 0x0023
TRANS2_SESSION_SETUP = 0x000E

STATUS_SUCCESS = 0
STATUS_NOT_IMPLEMENTED = 0xC0000002
STATUS_BAD_NETWORK_NAME = 0xC00000CC
STATUS_INSUFF_SERVER_RESOURCES = 0xC0000205

CHECK = "smb1 ms17-010 check"
PROBE = "smb1 doublepulsar probe"
EXPLOIT = "smb1 ms17-010 exploit"

_HEADER = struct.Struct("<4sBIBHH8sHHHHH")
_REPLY_FLAGS = 0x98
_FLAGS2_UNICODE = 0x8000
_FLAGS2_EXTENDED_SECURITY = 0x0800
_USER_ID = 0x0800
_TREE_ID = 0x0800
_NO_ANDX = b"\xff\x00\x00\x00"
# Everything a Windows server without extended security offers.
_CAPABILITIES = 0x0001E3FC
# SetupCount, Reserved, then the setup words: where a TRANSACTION(2) request keeps its subcommand.
_SETUP_COUNT_AT = 26
_SETUP_AT = 28


@dataclass(frozen=True)
class _Request:
    command: int
    flags2: int
    pid_high: int
    tree_id: int
    pid: int
    user_id: int
    mid: int
    words: bytes
    data: bytes


def parse_request(frame: bytes) -> _Request:
    if len(frame) < _HEADER.size + 3 or not frame.startswith(SMB1_MAGIC):
        raise SmbFormatError("not an SMB1 message")
    _, command, _, _, flags2, pid_high, _, _, tree_id, pid, user_id, mid = _HEADER.unpack_from(
        frame
    )
    words_end = _HEADER.size + 1 + 2 * frame[_HEADER.size]
    if words_end + 2 > len(frame):
        raise SmbFormatError("SMB1 parameter words past the message")
    words = frame[_HEADER.size + 1 : words_end]
    return _Request(
        command, flags2, pid_high, tree_id, pid, user_id, mid, words, frame[words_end + 2 :]
    )


def _setup_words(request: _Request) -> tuple[int, ...]:
    words = request.words
    if len(words) < _SETUP_AT:
        return ()
    count = words[_SETUP_COUNT_AT]
    available = (len(words) - _SETUP_AT) // 2
    return struct.unpack_from(f"<{min(count, available)}H", words, _SETUP_AT)


class Smb1Conversation:
    """One connection from the negotiate on; each step of the attack is logged once."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self._challenge = secrets.token_bytes(8)
        self._logged: set[str] = set()
        self._transaction_open = False

    async def run(self, negotiate: bytes, dialects: tuple[str, ...]) -> None:
        self.connection.raise_read_budget(READ_BUDGET)
        await self._send(self._negotiate_reply(parse_request(negotiate), dialects.index(DIALECT)))
        while True:
            frame = await read_frame(self.connection, MAX_FRAME_BYTES)
            reply = self._answer(parse_request(frame))
            if reply is not None:
                await self._send(reply)

    async def _send(self, message: bytes) -> None:
        await self.connection.write(frame_message(message))

    def _answer(self, request: _Request) -> bytes | None:
        command = request.command
        if command in SECONDARIES:
            self._secondary(request)
            return None
        handlers = {
            SESSION_SETUP: self._session_setup,
            TREE_CONNECT: self._tree_connect,
            TRANSACTION: self._transaction,
            TRANSACTION2: self._transaction2,
            NT_TRANSACT: self._nt_transact,
            ECHO: self._echo,
            LOGOFF: lambda r: _reply(r, words=_NO_ANDX),
            TREE_DISCONNECT: _reply,
        }
        handler = handlers.get(command)
        if handler is None:
            return _reply(request, STATUS_NOT_IMPLEMENTED)
        return handler(request)

    def _negotiate_reply(self, request: _Request, dialect_index: int) -> bytes:
        words = struct.pack(
            "<HBHHIIIIQhB",
            dialect_index,
            0x03,  # user-level security, challenge and response
            50,
            1,
            16644,
            65536,
            0,
            _CAPABILITIES,
            filetime(self.connection.clock.now()),
            0,
            len(self._challenge),
        )
        names = self._text(request, self._domain()) + self._text(request, self._computer())
        return _reply(request, words=words, data=self._challenge + names)

    def _session_setup(self, request: _Request) -> bytes:
        # Any login is accepted: nothing behind it can be read or written.
        banner = self.connection.host.os_banner
        text = b"".join(self._text(request, value) for value in (banner, banner, self._domain()))
        padding = b"\x00" if request.flags2 & _FLAGS2_UNICODE else b""
        logged_in = replace(request, user_id=_USER_ID)
        return _reply(logged_in, words=_NO_ANDX + b"\x00\x00", data=padding + text)

    def _tree_connect(self, request: _Request) -> bytes:
        asked = request.data.replace(b"\x00", b"").upper()
        if b"IPC$" not in asked:
            return _reply(request, STATUS_BAD_NETWORK_NAME)
        self.connection.log.share_access(share="IPC$", path="", operation="tree-connect")
        words = _NO_ANDX + struct.pack("<H", 1)
        data = b"IPC\x00" + self._text(request, "")
        return _reply(replace(request, tree_id=_TREE_ID), words=words, data=data)

    def _transaction(self, request: _Request) -> bytes:
        # PeekNamedPipe on file id 0: an unpatched server runs out of resources, a patched one
        # refuses the handle.
        if _setup_words(request)[:2] != (PEEK_NAMED_PIPE, 0):
            return _reply(request, STATUS_NOT_IMPLEMENTED)
        self._record(CHECK, "answered as unpatched")
        return _reply(request, STATUS_INSUFF_SERVER_RESOURCES)

    def _transaction2(self, request: _Request) -> bytes:
        if _setup_words(request)[:1] == (TRANS2_SESSION_SETUP,):
            self._record(PROBE, "answered that nothing is installed")
        return _reply(request, STATUS_NOT_IMPLEMENTED)

    def _nt_transact(self, request: _Request) -> bytes:
        # The interim reply asks for the rest of the transaction.
        self._transaction_open = True
        return _reply(request)

    def _secondary(self, request: _Request) -> None:
        # EternalBlue continues an NT transaction with TRANSACTION2 secondaries, which no
        # legitimate client does: the type confusion is the bug.
        if self._transaction_open and request.command == TRANSACTION2_SECONDARY:
            self._record(EXPLOIT, "NT transaction continued as TRANSACTION2; not answered")

    def _echo(self, request: _Request) -> bytes:
        return _reply(request, words=struct.pack("<H", 1), data=request.data)

    def _record(self, name: str, detail: str) -> None:
        if name not in self._logged:
            self._logged.add(name)
            self.connection.log.service_request(name=name, detail=detail)

    def _computer(self) -> str:
        return self.connection.host.fqdn.split(".")[0].upper()

    def _domain(self) -> str:
        labels = self.connection.host.fqdn.split(".")
        return labels[1].upper() if len(labels) > 1 else "WORKGROUP"

    @staticmethod
    def _text(request: _Request, value: str) -> bytes:
        if request.flags2 & _FLAGS2_UNICODE:
            return value.encode("utf-16-le") + b"\x00\x00"
        return value.encode("ascii", "replace") + b"\x00"


def _reply(
    request: _Request,
    status: int = STATUS_SUCCESS,
    *,
    words: bytes = b"",
    data: bytes = b"",
) -> bytes:
    header = _HEADER.pack(
        SMB1_MAGIC,
        request.command,
        status,
        _REPLY_FLAGS,
        request.flags2 & ~_FLAGS2_EXTENDED_SECURITY,
        request.pid_high,
        bytes(8),
        0,
        request.tree_id,
        request.pid,
        request.user_id,
        request.mid,
    )
    return header + bytes([len(words) // 2]) + words + struct.pack("<H", len(data)) + data
