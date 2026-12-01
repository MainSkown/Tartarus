"""MAC addresses of the fake hosts (guest_engine/lan_mac.py): each looks like ordinary hardware.

A guest sees a fake host's MAC in its neighbor table. It must be a unicast, globally administered
address from a real vendor's block, never a virtualization vendor's, and the same for the same host
every time, so a sample that looks twice sees one machine.
"""

import re

import pytest

from guest_engine import lan_mac

HOST = "fs01.corp.local"


def test_a_host_gets_the_same_mac_every_time():
    assert lan_mac.default_mac(HOST, "file-server") == lan_mac.default_mac(HOST, "file-server")


def test_different_hosts_get_different_macs():
    names = [f"host{n}.corp.local" for n in range(40)]

    assert len({lan_mac.default_mac(name, "workstation") for name in names}) == len(names)


@pytest.mark.parametrize(
    "role", ["domain-controller", "file-server", "workstation", "printer", "nas", "x"]
)
def test_a_default_mac_is_well_formed_and_passes_its_own_checks(role):
    mac = lan_mac.default_mac(HOST, role)

    assert re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", mac)
    assert lan_mac.mac_problem(mac) is None


@pytest.mark.parametrize(
    ("role", "vendors"),
    [
        ("printer", lan_mac.PRINTER_VENDORS),
        ("nas", lan_mac.NAS_VENDORS),
        ("workstation", lan_mac.WORKSTATION_VENDORS),
        ("file-server", lan_mac.SERVER_VENDORS),
        ("domain-controller", lan_mac.SERVER_VENDORS),
    ],
)
def test_the_vendor_block_suits_the_role(role, vendors):
    mac = lan_mac.default_mac(HOST, role)

    assert mac[:8] in vendors


def test_an_unknown_role_still_gets_a_real_vendor_block():
    assert lan_mac.default_mac(HOST, "something-new")[:8] in lan_mac.GENERIC_VENDORS


def test_no_vendor_block_in_use_is_a_virtualization_vendors():
    every = {
        *lan_mac.PRINTER_VENDORS,
        *lan_mac.NAS_VENDORS,
        *lan_mac.WORKSTATION_VENDORS,
        *lan_mac.SERVER_VENDORS,
        *lan_mac.GENERIC_VENDORS,
    }

    assert every.isdisjoint(lan_mac.VIRTUALIZATION_PREFIXES)


@pytest.mark.parametrize(
    ("mac", "fragment"),
    [
        ("00:14:22:aa:bb", "six"),
        ("00-14-22-aa-bb-cc", "colons"),
        ("0014.22aa.bbcc", "colons"),
        ("00:14:22:aa:bb:gg", "hexadecimal"),
        ("", "six"),
        ("01:14:22:aa:bb:cc", "multicast"),
        ("ff:ff:ff:ff:ff:ff", "multicast"),
        ("52:54:00:12:34:56", "locally administered"),
        ("02:14:22:aa:bb:cc", "locally administered"),
        ("00:00:00:00:00:00", "zero"),
        ("00:0c:29:aa:bb:cc", "virtual"),
        ("00:50:56:aa:bb:cc", "virtual"),
        ("08:00:27:aa:bb:cc", "virtual"),
        ("00:15:5d:aa:bb:cc", "virtual"),
    ],
)
def test_a_mac_that_gives_the_game_away_or_is_not_a_mac_is_refused(mac, fragment):
    problem = lan_mac.mac_problem(mac)

    assert problem is not None
    assert fragment in problem


def test_a_real_vendors_mac_is_accepted_in_either_case():
    assert lan_mac.mac_problem("00:14:22:aa:bb:cc") is None
    assert lan_mac.normalised("00:14:22:AA:BB:CC") == "00:14:22:aa:bb:cc"
