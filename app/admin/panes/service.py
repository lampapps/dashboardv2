"""Service tab: state of the systemd units, start/stop/restart, installing them, updating, and the live journal."""

import asyncio
import sqlite3
import subprocess
from typing import Optional

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.message import Message
from textual.widgets import Button, Checkbox, DataTable, Input, RichLog, Select, Static
from textual.widgets.data_table import RowDoesNotExist

from ... import releases, settings, update
from .. import journal, service
from ..app import Pane
from ..logs import audit
from ..util import run_db

REFRESH_S = 5


def _update_note() -> str:
    """A sentence about a newer dashboard release the last tick found, or ''."""
    if not settings.DB_PATH.exists():
        return ""
    try:
        notice = run_db(releases.dashboard_notice)
    except sqlite3.Error:
        return ""
    if notice and notice["available"]:
        return f" A newer release is available: {notice['latest']} (installed {notice['installed']}); press v to update."
    return ""


class JournalLog(RichLog):
    """The journal view; tells the tab when the user scrolls or pages up (stop following) or presses End (follow)."""

    class Moved(Message):
        def __init__(self, live: bool) -> None:
            super().__init__()
            self.live = live

    def on_mouse_scroll_up(self) -> None:
        self.post_message(self.Moved(False))

    def on_key(self, event: events.Key) -> None:
        if event.key in ("up", "pageup", "home", "ctrl+home"):
            self.post_message(self.Moved(False))
        elif event.key in ("end", "ctrl+end"):
            self.post_message(self.Moved(True))


class ServicePane(Pane):
    TAB_ID = "service"
    TAB_TITLE = "5 Service"
    ACTIONS = {"service.start": "do_start", "service.stop": "do_stop", "service.restart": "do_restart",
               "service.live": "do_live", "service.runs": "do_runs", "service.install": "do_install", "service.update": "do_update"}
    BINDINGS = [
        Binding("u", "start", "Start"), Binding("p", "stop", "Stop"), Binding("e", "restart", "Restart"),
        Binding("i", "install", "Install/reinstall"), Binding("v", "update", "Update"),
        Binding("f", "live", "Live/pause"), Binding("n", "runs", "Runs"), Binding("slash", "filter", "Filter"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self._journal: Optional[asyncio.subprocess.Process] = None
        self._journal_task: Optional[asyncio.Task] = None
        self._view: Optional[tuple] = None  # what the journal currently shows, so an unchanged choice restarts nothing
        self._run: Optional[dict] = None  # a past run being shown instead of the live journal
        self._live = True
        self._switch_timer = None

    def compose(self) -> ComposeResult:
        yield Static("", id="service-note", markup=False, classes="note")
        yield DataTable(id="units", cursor_type="row", zebra_stripes=True)
        with Horizontal(classes="buttons"):
            yield Button("Start", id="start")
            yield Button("Stop", id="stop", variant="warning")
            yield Button("Restart", id="restart", variant="primary")
            yield Button("Install / reinstall services", id="install")
            yield Button("Update", id="update", variant="primary")
        with Horizontal(id="journal-filters"):
            yield Select(journal.RANGES, value=journal.DEFAULT_RANGE, allow_blank=False, compact=True, id="range")
            yield Select(journal.PRIORITIES, value="", allow_blank=False, compact=True, id="priority")
            yield Input(placeholder="Filter (press /)", compact=True, id="filter")
            yield Checkbox("Regex", compact=True, id="regex")
            yield Button("Runs", id="runs", compact=True)
            yield Button("Live", id="live", compact=True)
        yield JournalLog(id="journal", wrap=True, markup=False, highlight=False, max_lines=journal.MAX_LINES + 100)

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("Unit", "Name", "State", "Enabled", "Since", "Next run")
        self.set_interval(REFRESH_S, self._auto_refresh)

    def _auto_refresh(self) -> None:
        if self.admin.active_pane() is self:
            self.admin.spawn(self.reload)

    async def on_unmount(self) -> None:
        await self._stop_journal()

    def _selected_unit(self) -> Optional[str]:
        table = self.query_one(DataTable)
        if table.row_count == 0:
            return None
        return table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value

    async def reload(self) -> None:
        note = self.query_one("#service-note", Static)
        table = self.query_one(DataTable)
        if not await asyncio.to_thread(service.available):
            table.clear()
            note.update("systemd is not available on this host.")
            return
        base = await self.admin.service_base()
        if base is None:
            table.clear()
            note.update("No systemd unit for this install was found. Press i to install the web service and the tick "
                        "timer (asks for your password through sudo), or start the console with --unit NAME if it was "
                        "installed under another name (see: systemctl list-unit-files 'jabs*').")
            return
        note.update(f"Units for {base}. Changing them uses sudo, which asks for your password."
                    + await asyncio.to_thread(_update_note))
        keep = self._selected_unit()
        rows = []
        for label, unit in service.unit_names(base):
            rows.append((label, unit, await asyncio.to_thread(service.unit_status, unit)))
        table.clear()
        for label, unit, status in rows:
            table.add_row(unit, label, status["active"], status["enabled"], status["since"], status["next"], key=unit)
        if keep:
            try:
                table.move_cursor(row=table.get_row_index(keep))
            except RowDoesNotExist:
                pass

    # ---------------------------------------------------------------- actions

    async def _control(self, action: str) -> None:
        unit = self._selected_unit()
        if unit is None:
            await self.admin.show("No unit", "Select a unit first.")
            return
        if action != "start":
            ok, _ = await self.admin.confirm(f"{action.capitalize()} {unit}", f"Run systemctl {action} {unit}?",
                                             confirm=action.capitalize(), danger=action == "stop")
            if not ok:
                return
        code = await self.admin.run_systemctl(action, unit)
        audit(f"service {action}", unit=unit, exit=code)
        await self.reload()
        if code != 0:
            await self.admin.error(f"systemctl {action} {unit} exited with status {code}.")

    async def do_start(self) -> None:
        await self._control("start")

    async def do_stop(self) -> None:
        await self._control("stop")

    async def do_restart(self) -> None:
        await self._control("restart")

    async def do_install(self) -> None:
        await self.admin.reinstall_units()
        await self.reload()

    async def do_update(self) -> None:
        try:
            info = await asyncio.to_thread(update.check)
        except update.UpdateError as exc:
            await self.admin.error(str(exc))
            return
        if not info["available"]:
            await self.admin.show("Update", f"Up to date: {info['version']} is the newest release ({info['latest']}).")
            return
        ok, _ = await self.admin.confirm(
            "Update", f"Install {info['latest']} (installed: {info['version']})? The web service and the timer are "
                      "stopped while the code is replaced and the database migrated (backed up first), then started "
                      "again; the update is undone if the configuration no longer validates. It runs in the terminal "
                      "because sudo asks for your password.", confirm="Update")
        if not ok:
            return
        code = await self.admin.run_update()
        audit("update", to=info["latest"], exit=code)
        self.admin._unit_checked = False  # pylint: disable=protected-access  # the units may have been reinstalled
        await self.reload()
        if code != 0:
            await self.admin.error(f"The update exited with status {code}; see the output above.")
            return
        await self.admin.show("Update", f"Updated to {info['latest']}. Quit and reopen the console to run the new "
                                        f"version (installed before: {settings.VERSION}).")

    async def _stop_journal(self) -> None:
        if self._journal_task is not None:
            self._journal_task.cancel()
            self._journal_task = None
        if self._journal is not None and self._journal.returncode is None:
            self._journal.terminate()
            await self._journal.wait()
        self._journal = None

    def _settings(self) -> dict:
        return {"since": self.query_one("#range", Select).value, "priority": self.query_one("#priority", Select).value,
                "pattern": self.query_one("#filter", Input).value.strip(),
                "regex": self.query_one("#regex", Checkbox).value}

    def _schedule_switch(self, *_: object) -> None:
        """Re-read the journal shortly after the unit or a filter changed; the wait also absorbs the cursor moves a
        table refresh makes."""
        if self._switch_timer is not None:
            self._switch_timer.stop()
        self._switch_timer = self.set_timer(0.3, lambda: self.admin.spawn(self._switch))

    async def _switch(self) -> None:
        unit = self._selected_unit()
        log = self.query_one("#journal", JournalLog)
        if unit is None:
            await self._stop_journal()
            self._view = None
            return
        if self._run is not None and self._run["unit"] != unit:
            self._run = None
        opts = self._settings()
        if opts["regex"] and (problem := journal.regex_error(opts["pattern"])):
            log.border_subtitle = f"invalid regular expression: {problem}"
            return
        log.border_subtitle = ""
        view = (unit, self._run["id"] if self._run else None, *opts.values())
        if view == self._view:
            return
        self._view = view
        await self._stop_journal()
        log.clear()
        log.auto_scroll = self._live
        highlight = journal.pattern_regex(opts["pattern"], opts["regex"])
        if self._run is not None:
            since, until = journal.run_window(self._run)
            command = journal.journal_command(unit, since, "", "", False, follow=False, until=until)
            highlight = None
        else:
            command = journal.journal_command(unit, opts["since"], opts["priority"], opts["pattern"], opts["regex"])
        self._title_journal(unit)
        self._journal_task = asyncio.create_task(self._stream(command, highlight))

    def _title_journal(self, unit: str) -> None:
        log = self.query_one("#journal", JournalLog)
        if self._run is not None:
            log.border_title = f"{unit} - run {journal.run_label(self._run)} (f: back to live)"
        else:
            state = "LIVE" if self._live else "PAUSED (f or End: follow)"
            log.border_title = f"{unit} - {state}"

    async def _stream(self, command: list, highlight) -> None:
        log = self.query_one("#journal", JournalLog)
        try:
            self._journal = await asyncio.create_subprocess_exec(
                *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, limit=1 << 22)
        except OSError as exc:
            log.write(f"cannot run journalctl: {exc}")
            return
        if self._journal.stdout is None:
            return
        count = 0
        async for raw in self._journal.stdout:
            text = raw.decode("utf-8", "replace").rstrip()
            entry = journal.parse_entry(text)
            log.write(journal.render(entry, highlight) if entry else Text(journal.clean(text), style="dim"))
            count += 1
            if count % 200 == 0:
                await asyncio.sleep(0)  # let the screen redraw while a long history loads

    def _set_live(self, live: bool) -> None:
        self._live = live
        log = self.query_one("#journal", JournalLog)
        log.auto_scroll = live
        if live:
            log.scroll_end(animate=False)
        unit = self._selected_unit()
        if unit is not None:
            self._title_journal(unit)

    async def do_live(self) -> None:
        if self._run is not None:
            self._run = None
            self._live = True
            await self._switch()
            return
        self._set_live(not self._live)

    async def do_runs(self) -> None:
        unit = self._selected_unit()
        if unit is None:
            await self.admin.show("No unit", "Select a unit first.")
            return
        since = self._settings()["since"]
        try:
            runs = await asyncio.to_thread(journal.list_runs, unit, since)
        except (OSError, subprocess.SubprocessError) as exc:
            await self.admin.error(f"Cannot read the journal: {exc}")
            return
        shown = [run for run in runs if not journal.is_idle(run)]
        while True:
            options = [(journal.run_label(run), run) for run in shown]
            if len(shown) < len(runs):
                options.append((f"Show {len(runs) - len(shown)} idle runs too (one line, no problem)", "all"))
            if not options:
                await self.admin.show("Runs", f"No runs of {unit} in the selected range.")
                return
            choice = await self.admin.pick(f"Runs of {unit}: start, duration, lines printed, result", options)
            if choice == "all":
                shown = runs
                continue
            break
        if choice is None:
            return
        self._run = {**choice, "unit": unit}
        await self._switch()

    @on(DataTable.RowHighlighted, "#units")
    def _unit_highlighted(self) -> None:
        self._schedule_switch()

    @on(Select.Changed)
    def _select_changed(self) -> None:
        self._run = None
        self._schedule_switch()

    @on(Input.Changed, "#filter")
    def _filter_changed(self) -> None:
        self._run = None
        self._schedule_switch()

    @on(Checkbox.Changed, "#regex")
    def _regex_changed(self) -> None:
        self._schedule_switch()

    @on(Input.Submitted, "#filter")
    def _filter_submitted(self) -> None:
        self.query_one("#units", DataTable).focus()

    @on(JournalLog.Moved)
    def _journal_moved(self, event: JournalLog.Moved) -> None:
        self._set_live(event.live)

    # ---------------------------------------------------------------- bindings and buttons

    def action_start(self) -> None:
        self.admin.spawn(self.do_start)

    def action_stop(self) -> None:
        self.admin.spawn(self.do_stop)

    def action_restart(self) -> None:
        self.admin.spawn(self.do_restart)

    def action_install(self) -> None:
        self.admin.spawn(self.do_install)

    def action_update(self) -> None:
        self.admin.spawn(self.do_update)

    def action_live(self) -> None:
        self.admin.spawn(self.do_live)

    def action_runs(self) -> None:
        self.admin.spawn(self.do_runs)

    def action_filter(self) -> None:
        self.query_one("#filter", Input).focus()

    @on(Button.Pressed)
    def _button(self, event: Button.Pressed) -> None:
        getattr(self, f"action_{event.button.id}")()
