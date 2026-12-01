"""Services the sample registered. Windows' service manager runs them, so they are outside the
sample's process tree although they are the sample's work, and capemon cannot follow them there:
`services.exe` is a protected process its monitor does not load into.

The link is the command line: what a monitored process passed to the service API as the binary
path is what `services.exe` later runs.
"""

import re
from collections.abc import Collection, Iterable

from app.ingest.capemon_calls import Call
from app.ingest.sysmon_processes import ProcessLedger, StartedProcess

SERVICE_COMMAND_APIS = frozenset(
    {"CreateServiceA", "CreateServiceW", "ChangeServiceConfigA", "ChangeServiceConfigW"}
)
SERVICE_MANAGER = "\\windows\\system32\\services.exe"
# Windows' shared service host also runs services that are not the sample's.
SHARED_HOSTS = ("\\windows\\system32\\svchost.exe", "\\windows\\syswow64\\svchost.exe")
# The variables a service's command is registered with, as the service manager expands them.
EXPANSIONS = {
    "%comspec%": "c:\\windows\\system32\\cmd.exe",
    "%systemroot%": "c:\\windows",
    "%windir%": "c:\\windows",
}
VARIABLE = re.compile("|".join(map(re.escape, EXPANSIONS)))


def registered_commands(calls: Iterable[Call]) -> frozenset[str]:
    """The service commands the monitored processes registered, comparable with `_comparable`."""
    return frozenset(
        _comparable(command)
        for call in calls
        if call.api in SERVICE_COMMAND_APIS
        and call.status
        and (command := call.arguments.get("BinaryPathName"))
    )


def started_as_service(ledger: ProcessLedger, commands: Collection[str]) -> list[str]:
    """The guids of the processes the service manager started with one of `commands`."""
    return [started.guid for started in ledger if _runs_one_of(started, commands)]


def _runs_one_of(started: StartedProcess, commands: Collection[str]) -> bool:
    return (
        (started.parent_image or "").casefold().endswith(SERVICE_MANAGER)
        and not (started.image or "").casefold().endswith(SHARED_HOSTS)
        and _comparable(started.command_line or "") in commands
    )


def _comparable(command: str) -> str:
    return VARIABLE.sub(lambda found: EXPANSIONS[found[0]], command.strip().casefold())
