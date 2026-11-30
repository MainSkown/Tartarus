"""The guest's DNS: dnsmasq on the gateway refuses chosen names and forwards the rest to INetSim.

INetSim answers every name with the gateway, so a sample that checks a kill-switch domain (WannaCry
exits when the name resolves and its page loads) always saw it registered. The names in the
blocklist get NXDOMAIN instead: a `local=/name/` line makes dnsmasq answer for the name and its
subdomains from its own (empty) records and never forward them.

The blocklist is read as hostile text: each line becomes part of a dnsmasq config, so only plain DNS
names get through, and a line that is anything else is skipped with its reason.
"""

import re
from collections.abc import Callable
from pathlib import Path

INETSIM_DNS_PORT = 5353
DNS_PORT = 53
MAX_NAMES = 1000
MAX_LIST_BYTES = 256 * 1024
MAX_NAME_LENGTH = 253
MAX_LABEL_LENGTH = 63
MIN_LABELS = 2
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
PLAIN_NAME = re.compile(r"[a-z0-9.-]+")

Log = Callable[[str], None]


def read_blocklist(path: Path, log: Log) -> str:
    """The list's text; empty, with the reason said, when it cannot be read as text."""
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_LIST_BYTES + 1)
        if len(data) > MAX_LIST_BYTES:
            log(f"{path} is larger than {MAX_LIST_BYTES} bytes, so no name is blocked")
            return ""
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as unreadable:
        log(f"{path} cannot be read ({type(unreadable).__name__}), so no name is blocked")
        return ""


def blocked_names(text: str, log: Log) -> list[str]:
    names: dict[str, None] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        name = line.partition("#")[0].strip().lower().removesuffix(".")
        if not name:
            continue
        if problem := _problem_with(name):
            log(f"line {number} skipped, {problem}: {name[:80]!r}")
            continue
        if len(names) >= MAX_NAMES:
            log(f"more than {MAX_NAMES} names listed; the rest are not blocked")
            break
        names[name] = None
    return list(names)


def render(gateway: str, blocklist_text: str, log: Log) -> str:
    lines = [
        "# Generated at container start by guest-dns-config; edit guest/dns/blocked-names.txt.",
        f"port={DNS_PORT}",
        f"listen-address={gateway}",
        "bind-interfaces",
        "no-resolv",
        "no-hosts",
        "no-poll",
        "cache-size=0",
        "pid-file=",
        "log-facility=-",
        "user=libvirt-dnsmasq",
        "group=libvirt-dnsmasq",
        f"server={gateway}#{INETSIM_DNS_PORT}",
        *(f"local=/{name}/" for name in blocked_names(blocklist_text, log)),
    ]
    return "".join(f"{line}\n" for line in lines)


def _problem_with(name: str) -> str | None:
    if not PLAIN_NAME.fullmatch(name):
        return "only a-z, 0-9, hyphens and dots may appear in a name"
    if len(name) > MAX_NAME_LENGTH:
        return f"a name may have at most {MAX_NAME_LENGTH} characters"
    labels = name.split(".")
    if len(labels) < MIN_LABELS:
        return "a name needs at least two labels (a whole top-level domain is not blocked)"
    if any(not label for label in labels):
        return "empty label"
    if any(len(label) > MAX_LABEL_LENGTH for label in labels):
        return f"a label may have at most {MAX_LABEL_LENGTH} characters"
    return (
        None
        if all(LABEL.fullmatch(label) for label in labels)
        else ("a label may not start or end with a hyphen")
    )
