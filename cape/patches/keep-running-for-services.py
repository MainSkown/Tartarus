#!/usr/bin/python3
"""Patches CAPE's guest-side analyzer (analyzer/windows/analyzer.py) so that an analysis in which
the sample started a service runs to its timeout.

The analyzer ends an analysis when none of the processes it monitors is left. A service is run by
`services.exe`, which Windows protects: the analyzer injects it and logs success, but the monitor
never loads, so the service's process is never on that list. Malware that installs a service and
exits (a worm, a persistence stage) then has its analysis cut off while it is still at work.

Usage: keep-running-for-services.py <analyzer.py>. Every anchor must match exactly once, otherwise
nothing is written and the exit status is non-zero, so a CAPE_REF bump that moves the code fails
the build instead of silently dropping the fix.
"""

import sys
from pathlib import Path

REPLACEMENTS = (
    (
        "        self.MONITORED_SERVICES = False\n",
        "        self.MONITORED_SERVICES = False\n        self.SERVICE_STARTED = False\n",
    ),
    (
        "                        if not self.process_list.pids and (\n",
        "                        if not self.process_list.pids and "
        "not self.SERVICE_STARTED and (\n",
    ),
    (
        """            log.info('Announced starting service "%s"', servname)\n""",
        """            log.info('Announced starting service "%s"', servname)
            # Tartarus: the monitor cannot follow the service, so only the timeout ends the run.
            self.analyzer.SERVICE_STARTED = True
""",
    ),
)


def patched(source: str) -> str:
    for anchor, replacement in REPLACEMENTS:
        found = source.count(anchor)
        if found != 1:
            raise SystemExit(
                "keep-running-for-services: expected "
                f"{anchor.strip()!r} exactly once, found {found}"
            )
        source = source.replace(anchor, replacement)
    return source


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: keep-running-for-services.py <analyzer.py>")
    target = Path(sys.argv[1])
    target.write_text(patched(target.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
