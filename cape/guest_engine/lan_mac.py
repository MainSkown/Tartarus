"""MAC addresses of the fake hosts: each looks like ordinary hardware.

A guest sees a fake host's MAC in its neighbor table (and a sample can read it). Every host used to
answer with the bridge's MAC, which is the same for all of them and, being QEMU's `52:54:00`, a
locally administered address no vendor owns. A host now has its own: unicast, globally administered,
from a real vendor's block that suits its role, never a virtualization vendor's, and the same every
time for the same host name. The blocks were looked up in the IEEE registry.

A preset may set `mac` on a host; otherwise it is derived from the host's name.
"""

import hashlib
import re

type Vendors = tuple[str, ...]

SERVER_VENDORS: Vendors = ("00:14:22", "00:21:9b", "00:1c:23", "00:25:90", "00:1a:4b")
WORKSTATION_VENDORS: Vendors = ("00:14:22", "00:21:9b", "00:1b:21", "00:21:5a", "00:1c:23")
NAS_VENDORS: Vendors = ("00:11:32",)
PRINTER_VENDORS: Vendors = ("00:1b:a9", "00:80:77", "00:1e:8f", "3c:d9:2b", "00:00:48")
GENERIC_VENDORS: Vendors = ("00:1b:21", "00:14:22", "00:21:5a")

ROLE_VENDORS: dict[str, Vendors] = {
    "domain-controller": SERVER_VENDORS,
    "file-server": SERVER_VENDORS,
    "sql-server": SERVER_VENDORS,
    "server": SERVER_VENDORS,
    "workstation": WORKSTATION_VENDORS,
    "nas": NAS_VENDORS,
    "printer": PRINTER_VENDORS,
}

# Blocks of virtualization vendors (VMware, VirtualBox, Hyper-V, Xen, Parallels): a guest that sees
# one in its neighbors knows it is on a virtual network.
VIRTUALIZATION_PREFIXES = frozenset(
    {
        "00:05:69",
        "00:0c:29",
        "00:50:56",
        "08:00:27",
        "00:15:5d",
        "00:16:3e",
        "00:1c:42",
    }
)

MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}")
MULTICAST_BIT = 0x01
LOCALLY_ADMINISTERED_BIT = 0x02
BYTES_IN_MAC = 6
SUFFIX_BYTES = 3


def normalised(mac: str) -> str:
    return mac.strip().lower()


def mac_problem(mac: str) -> str | None:
    """Why `mac` cannot be a fake host's MAC, or None."""
    text = normalised(mac)
    if text.count(":") != BYTES_IN_MAC - 1 or len(text) != BYTES_IN_MAC * 3 - 1:
        return "must be six pairs of hexadecimal digits separated by colons, like 00:14:22:aa:bb:cc"
    if not MAC.fullmatch(text):
        return "must use only hexadecimal digits and colons"
    return _address_problem(int(text[:2], 16), text)


def _address_problem(first_octet: int, text: str) -> str | None:
    if text == "00:00:00:00:00:00":
        return "must not be zero"
    if first_octet & MULTICAST_BIT:
        return "must be a unicast address, not a multicast or broadcast one"
    if first_octet & LOCALLY_ADMINISTERED_BIT:
        return (
            "must be globally administered: a locally administered address, "
            "like QEMU's 52:54:00, is no vendor's"
        )
    return (
        "must not be a virtual machine vendor's address"
        if text[:8] in VIRTUALIZATION_PREFIXES
        else None
    )


def default_mac(fqdn: str, role: str) -> str:
    """A MAC for a host that sets none: a vendor block that suits the role and three bytes that
    depend only on the host's name."""
    digest = hashlib.sha256(fqdn.encode()).digest()
    vendors = ROLE_VENDORS.get(role, GENERIC_VENDORS)
    suffix = ":".join(f"{byte:02x}" for byte in digest[1 : 1 + SUFFIX_BYTES])
    return f"{vendors[digest[0] % len(vendors)]}:{suffix}"
