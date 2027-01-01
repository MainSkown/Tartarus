#!/usr/bin/env python3
"""Builds backend/app/data/windows_background.json: what an idle Windows sends by itself.

Record a run per Windows build with the harmless self-test sample, interactive, and leave the guest
alone for five minutes; then give each run's CAPE analysis folder with its build number. The
sample's own processes, and the sandbox's, are left out the way an ingest leaves them out.

Usage, in the backend's environment:
    scripts/build-windows-baseline.py <output.json> <build>=<analysis folder> ...
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.ingest.clock import analysis_clock_offset, analysis_started
from app.ingest.protocol import IngestContext
from app.ingest.sysmon_noise import is_tooling_image
from app.ingest.sysmon_processes import EventFields, subject_of
from app.ingest.sysmon_sample import EXPORT, read_sample_in_log
from app.ingest.windows_baseline import host_name, image_pattern
from app.ingest.windows_events import read_windows_events
from app.ingest.windows_traffic import CONNECTION, LOOKUP, ProcessIdentifier

SHELL = "explorer.exe"
SELF_TEST_NAME = "tartarus-selftest.example"
# Names with a part generated per machine or request, kept as their parent.
GENERATED_UNDER = ("microsoftaik.azure.net",)


def main() -> None:
    output, *runs = sys.argv[1:]
    builds = {build: measure(Path(folder)) for build, _, folder in (r.partition("=") for r in runs)}
    content = {"generated_by": "scripts/build-windows-baseline.py", "builds": builds}
    Path(output).write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")


def measure(folder: Path) -> dict[str, object]:
    report = json.loads((folder / "reports" / "report.json").read_bytes())
    started_at = analysis_started(report) or datetime.now(UTC)
    context = IngestContext(analysis_id=0, started_at=started_at, analysis_dir=folder)
    log = folder.joinpath(*EXPORT)
    offset = analysis_clock_offset(report, context)
    found = read_sample_in_log(report, context, offset, read_windows_events(log))
    identify = ProcessIdentifier(found.ledger)
    images: set[str] = set()
    names: set[str] = set()
    for event in read_windows_events(log):
        if event.event_id not in (CONNECTION, LOOKUP):
            continue
        fields = EventFields(event.data)
        actor = identify(subject_of(fields))
        image = actor.image
        # An interactive run monitors the shell; nobody used it here, so it is Windows.
        idle_shell = image is not None and image.casefold().endswith("\\" + SHELL)
        if (
            image is None
            or is_tooling_image(image)
            or (found.tree.contains(actor) and not idle_shell)
        ):
            continue
        if event.event_id == CONNECTION:
            images.add(image_pattern(image))
        elif name := fields.get("QueryName"):
            names.add(listed_name(host_name(name)))
    return {
        "duration_s": report["info"]["duration"],
        "images": sorted(images),
        "names": sorted(name for name in names if name != SELF_TEST_NAME),
    }


def listed_name(name: str) -> str:
    return next((f"*.{parent}" for parent in GENERATED_UNDER if name.endswith("." + parent)), name)


if __name__ == "__main__":
    main()
