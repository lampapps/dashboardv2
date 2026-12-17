"""The admin console application: tabs, shared dialogs and helpers, and the base class of every tab."""

import asyncio
import getpass
import re
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Button, DataTable, Footer, Header, TabbedContent, TabPane

from .. import config, db, perms, settings
from . import dialogs, editor, service
from .logs import Capture


class Pane(Vertical):
    """One tab. `ACTIONS` maps console action ids to the methods that perform them (see admin.COVERAGE)."""

    TAB_ID = ""
    TAB_TITLE = ""
    ACTIONS: dict = {}

    async def reload(self) -> None:
        """Refresh what the tab shows; called when it is opened and on 'r'."""

    def focus_primary(self) -> None:
        """Put the keyboard on the tab's main widget so its key bindings show in the footer."""
        for widget in (*self.query(DataTable), *self.query(Button)):
            widget.focus()
            return

    @property
    def admin(self) -> "AdminApp":
        return self.app  # type: ignore[return-value]


def _run_visible(command: list, cwd: Optional[Path] = None) -> int:
    print(f"$ {' '.join(command)}")
    code = subprocess.run(command, check=False, cwd=cwd).returncode
    try:
        input("\nPress Enter to return to the console... ")
    except EOFError:
        pass
    return code


class AdminApp(App):
    TITLE = "JABS admin"
    CSS_PATH = "admin.tcss"
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh_pane", "Refresh"),
        Binding("1", "tab('agents')", "Agents", show=False),
        Binding("2", "tab('status')", "Status", show=False),
        Binding("3", "tab('files')", "Config", show=False),
        Binding("4", "tab('database')", "Database", show=False),
        Binding("5", "tab('diagnostics')", "Diagnostics", show=False),
        Binding("6", "tab('service')", "Service", show=False),
        Binding("7", "tab('docs')", "Docs", show=False),
    ]

    def __init__(self, unit: Optional[str] = None, capture: Optional[Capture] = None):
        super().__init__()
        self.unit = unit
        self.capture = capture or Capture()
        self.unit_base: Optional[str] = None
        self._unit_checked = False
        self._who = ""
        self._restart_for: Optional[str] = None

    # ---------------------------------------------------------------- layout

    def panes(self) -> list:
        from .panes import PANES  # late: panes import this module

        return PANES

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="agents"):
            for pane in self.panes():
                with TabPane(f"{pane.TAB_TITLE}", id=pane.TAB_ID):
                    yield pane()
        yield Footer()

    def on_mount(self) -> None:
        try:
            user = getpass.getuser()
        except (KeyError, OSError):
            user = "?"
        self._who = f"{user} · {settings.BASE_DIR}"
        self.title = f"JABS admin {settings.VERSION} on {socket.gethostname()}"
        self.sub_title = self._who
        self.set_interval(10, self._check_restart)

    def _check_restart(self) -> None:
        """An update run elsewhere (the command line, git) replaces the code on disk but not the code this console
        loaded; say so instead of letting it validate with old rules."""
        on_disk = settings.read_version(settings.VERSION_PATH)
        if on_disk in ("unknown", settings.VERSION) or on_disk == self._restart_for:
            return
        self._restart_for = on_disk
        self.sub_title = f"RESTART NEEDED (running {settings.VERSION}, installed {on_disk}) · {self._who}"
        self.notify(f"The code was updated to {on_disk} while this console was open (it is running "
                    f"{settings.VERSION}). Quit (q) and reopen it.", title="Restart the console", severity="warning",
                    timeout=30)

    def active_pane(self) -> Optional[Pane]:
        pane = self.query_one(TabbedContent).active_pane
        return pane.query(Pane).first() if pane is not None else None

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        pane = event.pane.query(Pane).first() if event.pane is not None else None
        if pane is not None:
            pane.focus_primary()
            self.spawn(pane.reload)

    def action_tab(self, tab_id: str) -> None:
        self.query_one(TabbedContent).active = tab_id

    def action_refresh_pane(self) -> None:
        pane = self.active_pane()
        if pane is not None:
            self.spawn(pane.reload)

    # ---------------------------------------------------------------- running work

    def spawn(self, func: Callable[..., Awaitable], *args: Any) -> None:
        """Run an async action in a worker (where dialogs can be awaited); problems show in an error dialog."""
        async def runner() -> None:
            try:
                await func(*args)
            except (config.ConfigError, db.DbError, editor.EditorError, ValueError) as exc:
                await self.error(str(exc))
            except (OSError, sqlite3.Error) as exc:
                await self.error(f"{type(exc).__name__}: {exc}")
            finally:
                perms.fix_permissions()  # the console is root; whatever the action wrote must stay the service's

        self.run_worker(runner(), group="actions", exit_on_error=True)

    def run_external(self, func: Callable[[], Any]) -> Any:
        """Hand the terminal to a program (an editor, a service command) and come back afterwards."""
        with self.suspend():
            return func()

    async def run_editor(self, path: Path) -> int:
        return self.run_external(lambda: editor.run_editor(path))

    async def run_systemctl(self, action: str, unit: str) -> int:
        command = service.control_command(action, unit)
        return self.run_external(lambda: _run_visible(command))

    async def run_install(self, base: str, user: str) -> int:
        command = service.install_command(base, user)
        return self.run_external(lambda: _run_visible(command))

    async def run_update(self) -> int:
        """Run `update --yes` in the terminal, where its git and setup output is shown as it happens."""
        service.require_root()
        command = [sys.executable, "-m", "app", "update", "--yes"]
        return self.run_external(lambda: _run_visible(command, cwd=settings.BASE_DIR))

    # ---------------------------------------------------------------- dialogs (await inside spawn)

    async def confirm(self, title: str, message: str, **options: Any) -> tuple:
        return await self.push_screen_wait(dialogs.ConfirmDialog(title, message, **options))

    async def show(self, title: str, body: str, copy_text: Optional[str] = None, error: bool = False) -> None:
        await self.push_screen_wait(dialogs.MessageDialog(title, body, copy_text, error))

    async def error(self, message: str) -> None:
        await self.show("Error", message, error=True)

    async def choose(self, title: str, message: str, choices: list) -> Any:
        return await self.push_screen_wait(dialogs.ChoiceDialog(title, message, choices))

    async def pick(self, title: str, options: list, custom_label: Optional[str] = None) -> Any:
        return await self.push_screen_wait(dialogs.PickDialog(title, options, custom_label))

    async def form(self, title: str, fields: list, submit: Callable[[dict], Any], save_label: str = "Save") -> Any:
        return await self.push_screen_wait(dialogs.FormDialog(title, fields, submit, save_label))

    async def multipick(self, title: str, columns: list, rows: list, action: str, **options: Any) -> Any:
        return await self.push_screen_wait(dialogs.MultiPickDialog(title, columns, rows, action, **options))

    # ---------------------------------------------------------------- service helpers

    async def service_base(self) -> Optional[str]:
        """The systemd unit base name for this install, looked up once."""
        if not self._unit_checked:
            self.unit_base = await asyncio.to_thread(service.detect_base, self.unit)
            self._unit_checked = True
        return self.unit_base

    async def restart_service(self) -> None:
        base = await self.service_base()
        if base is None:
            await self.show("Restart the service", "No systemd unit for this install was found. Restart it yourself, "
                            "or start the console with --unit NAME.")
            return
        code = await self.run_systemctl("restart", f"{base}.service")
        await self.show("Restart the service", f"systemctl restart {base}.service "
                        + ("succeeded." if code == 0 else f"exited with status {code}."), error=code != 0)

    async def reinstall_units(self) -> None:
        """Run deploy/install.sh: the first install when no units exist, otherwise again keeping the installed user."""
        if not await asyncio.to_thread(service.available):
            await self.show("Install the services", "systemd is not available on this host. Run the dashboard with "
                            "`python -m app web` and `python -m app tick` from another supervisor.")
            return
        detected = await self.service_base()
        base = detected or self.unit or service.default_base()
        current = service.installed_user(base) if detected else ""
        verb = "Reinstall" if detected else "Install"

        def check(values: dict) -> dict:
            if values["user"] and not re.match(r"^[a-z_][a-z0-9_-]*$", values["user"]):
                raise ValueError("unusual user name")
            if values["user"] == "root":
                raise ValueError("the service never runs as root")
            return values

        fields = [{"key": "user", "label": "Run as user", "kind": "text", "value": current or perms.service_user()}]
        values = await self.form(f"{verb} {base}", fields, check, verb)
        if values is None:
            return
        code = await self.run_install(base, values["user"])
        self._unit_checked = False  # look the units up again; a first install has just created them
        await self.show(f"{verb} the services", "deploy/install.sh " + ("finished." if code == 0 else f"exited with status {code}."),
                        error=code != 0)
