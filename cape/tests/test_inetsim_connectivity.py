"""Windows' "No Internet" icon: how INetSim answers the connectivity probes (inetsim.conf).

Windows decides a network has internet by fetching a known file and comparing its text, and by
resolving a known name. INetSim answered those with its own placeholder page, so every guest showed
"No Internet" (and some samples read that as a sandbox). The answers are the ones Microsoft's
servers give.
"""

import re
from pathlib import Path

CAPE = Path(__file__).resolve().parents[1]
TEMPLATES = CAPE / "templates"
CONFIG = (TEMPLATES / "inetsim.conf").read_text()
ENTRYPOINT = (CAPE / "entrypoint.sh").read_text()

# (URL path, text Microsoft's server answers with)
PROBES = {"/connecttest.txt": "Microsoft Connect Test", "/ncsi.txt": "Microsoft NCSI"}


def static_fakefiles() -> dict[str, tuple[str, str]]:
    found = re.findall(r"^http_static_fakefile (\S+) (\S+) (\S+)$", CONFIG, re.MULTILINE)
    return {path: (name, mime) for path, name, mime in found}


def test_each_probe_path_is_served_a_fixed_file_as_plain_text():
    served = static_fakefiles()

    for path in PROBES:
        assert path in served, path
        assert served[path][1] == "text/plain"


def test_the_files_hold_exactly_the_text_windows_compares_with_and_no_newline():
    served = static_fakefiles()

    for path, text in PROBES.items():
        name, _ = served[path]
        assert (TEMPLATES / "inetsim" / name).read_bytes() == text.encode(), name


def test_the_entrypoint_puts_every_file_of_the_folder_where_inetsim_looks_for_them():
    assert (
        'install -m 0644 "$TEMPLATES"/inetsim/*.txt /var/lib/inetsim/http/fakefiles/' in ENTRYPOINT
    )
    assert {name for name, _ in static_fakefiles().values()} == {
        path.name for path in (TEMPLATES / "inetsim").glob("*.txt")
    }


def test_the_dns_probe_resolves_to_the_address_windows_expects():
    assert "dns_static dns.msftncsi.com 131.107.255.255" in CONFIG.splitlines()
