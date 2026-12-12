"""Reading and controlling the systemd units that run the dashboard."""

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from .. import settings

PROPERTIES = ("ActiveState", "SubState", "UnitFileState", "ActiveEnterTimestamp", "NextElapseUSecRealtime", "Result")
ACTIONS = ("start", "stop", "restart")
UNIT_DIR = Path("/etc/systemd/system")
CODE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_BASE = "jabs-dashboard"


def default_base() -> str:
    """The unit name to install under when none exists yet: this directory's name if it extends the default
    (a second install such as jabs-snapshot-agent-dev), so it never claims another install's units."""
    name = CODE_DIR.name
    return name if name.startswith(DEFAULT_BASE) and re.fullmatch(r"[a-z][a-z0-9-]*", name) else DEFAULT_BASE


def _run(args: list) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=15, check=False)


def available() -> bool:
    """True on a host running systemd."""
    return bool(shutil.which("systemctl")) and os.path.isdir("/run/systemd/system")


def _show(unit: str, *properties: str) -> dict:
    args = ["systemctl", "show", unit, "--no-pager"]
    for prop in properties:
        args += ["-p", prop]
    try:
        result = _run(args)
    except (OSError, subprocess.SubprocessError):
        return {}
    pairs = (line.partition("=") for line in result.stdout.splitlines())
    return {key: value for key, _, value in pairs if key}


def detect_base(override: Optional[str] = None) -> Optional[str]:
    """The unit name this install uses (e.g. 'jabs-dashboard-v2'), from `override` or by looking for the
    jabs-dashboard* service whose WorkingDirectory is this directory."""
    if override:
        return override.removesuffix(".service")
    if not available():
        return None
    try:
        listing = _run(["systemctl", "list-unit-files", "jabs-dashboard*.service", "--no-legend", "--no-pager"])
    except (OSError, subprocess.SubprocessError):
        return None
    names = [line.split()[0].removesuffix(".service") for line in listing.stdout.splitlines() if line.strip()]
    names = [name for name in names if not name.endswith("-tick")]
    for name in names:
        if _show(f"{name}.service", "WorkingDirectory").get("WorkingDirectory") == str(settings.BASE_DIR):
            return name
    return None


def unit_names(base: str) -> list:
    """[(label, unit)] for the web service, the tick service and the tick timer."""
    return [("Web service", f"{base}.service"), ("Tick service", f"{base}-tick.service"),
            ("Tick timer", f"{base}-tick.timer")]


def unit_status(unit: str) -> dict:
    """{'active', 'enabled', 'since', 'next'} as text for one unit; '-' when unknown."""
    props = _show(unit, *PROPERTIES)
    if not props:
        return {"active": "unknown", "enabled": "-", "since": "-", "next": "-"}
    active = props.get("ActiveState", "unknown")
    if props.get("SubState") and props["SubState"] != active:
        active = f"{active} ({props['SubState']})"
    if props.get("Result") not in (None, "", "success"):
        active += f", last result {props['Result']}"
    return {"active": active, "enabled": props.get("UnitFileState") or "-",
            "since": props.get("ActiveEnterTimestamp") or "-", "next": props.get("NextElapseUSecRealtime") or "-"}


NEEDS_ROOT = "This needs root: run the console with sudo (`sudo jabs-dashboard`)."


class NotRoot(ValueError):
    """A service-control action was attempted by a user who is not root."""


def is_root() -> bool:
    return os.geteuid() == 0


def require_root() -> None:
    if not is_root():
        raise NotRoot(NEEDS_ROOT)


def control_command(action: str, unit: str) -> list:
    """The command that changes a unit's state; the console runs as root, so it is a plain systemctl call."""
    if action not in ACTIONS:
        raise ValueError(f"unknown action '{action}'")
    require_root()
    return ["systemctl", action, unit]


def installed_user(base: str) -> str:
    """The user the installed web unit runs as, so a reinstall keeps it; empty when nothing is installed."""
    try:
        text = (UNIT_DIR / f"{base}.service").read_text(encoding="utf-8")
    except OSError:
        return ""
    return next((line.partition("=")[2].strip() for line in text.splitlines() if line.startswith("User=")), "")


def install_command(base: str, user: str) -> list:
    """The command that (re)installs the units from this install's deploy/install.sh."""
    require_root()
    command = [str(CODE_DIR / "deploy" / "install.sh"), "--name", base]
    return command + ["--user", user] if user else command


def stop_command(base: str) -> list:
    """Stops the web service and the tick timer and service, so nothing runs from the tree while it is replaced."""
    require_root()
    return ["systemctl", "stop", f"{base}.service", f"{base}-tick.timer", f"{base}-tick.service"]


def start_command(base: str) -> list:
    require_root()
    return ["systemctl", "start", f"{base}.service", f"{base}-tick.timer"]
