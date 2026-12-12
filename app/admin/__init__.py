"""Interactive administration console (`python -m app admin`). Textual is imported only when it runs."""

import os
import sys
from typing import Optional

from .. import perms, settings

# Every command-line subcommand must be doable in the console: "subcommand" -> the action id a tab registers in its
# ACTIONS. tests/unit/test_admin_parity.py fails when a subcommand is added without an entry here.
COVERAGE = {
    "initdb": "initdb",
    "config": "files.validate",
    "web": "web",
    "tick": "tick",
    "testmail": "testmail",
    "backup": "backup",
    "restore": "restore",
    "vacuum": "vacuum",
    "check-db": "check-db",
    "meta": "meta",
    "reset": "reset",
    "runs delete": "runs.delete",
    "runs list": "runs.list",
    "storage purge": "storage.purge",
    "agent add": "agents.add",
    "agent list": "agents.list",
    "agent set": "agents.set",
    "agent rename": "agents.rename",
    "agent adopt": "agents.adopt",
    "orphans": "orphans",
    "agent rekey": "agents.rekey",
    "agent check-key": "diagnostics.key",
    "agent enable": "agents.enable",
    "agent disable": "agents.disable",
    "agent remove": "agents.remove",
    "update": "service.update",
    "releases": "diagnostics.releases",
}
# Subcommands that are not administration tasks.
NOT_COVERED = {"admin"}


def check_user() -> Optional[str]:
    """A message when this user cannot run the console on a production install, else None. The console runs as root
    (`sudo jabs-dashboard`); a development copy owned by the current user needs no privileges."""
    if os.geteuid() == 0:
        return None
    if settings.DB_PATH.exists() and not os.access(settings.DB_PATH, os.W_OK):
        return (f"{settings.DB_PATH} is not writable by this user. Run the console with sudo: sudo jabs-dashboard")
    return None


def run(unit: Optional[str] = None) -> int:
    try:
        import textual  # noqa: F401  pylint: disable=import-outside-toplevel,unused-import
    except ImportError:
        print("The console needs the 'textual' package: .venv/bin/pip install -r requirements.txt", file=sys.stderr)
        return 1
    problem = check_user()
    if problem:
        print(problem, file=sys.stderr)
        return 1
    from . import logs  # pylint: disable=import-outside-toplevel
    from .app import AdminApp  # pylint: disable=import-outside-toplevel

    capture = logs.install()
    try:
        AdminApp(unit, capture).run()
    finally:
        perms.fix_permissions()
    return 0
