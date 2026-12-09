"""Reading a unit's journal for the Service tab: commands, colouring and the list of past runs.

No Textual imports, so it is easy to test. Journal text comes from agents and is untrusted: control characters are
removed, lines are capped and the text is styled as `rich.Text` objects, never parsed as markup.
"""

import datetime
import json
import re
import subprocess
from typing import Iterable, Optional

from rich.text import Text

RANGES = (("Last hour", "-1h"), ("Last 24 hours", "-24h"), ("Last 7 days", "-7d"), ("Last 30 days", "-30d"))
DEFAULT_RANGE = "-7d"
PRIORITIES = (("All priorities", ""), ("Warnings and above", "4"), ("Errors only", "3"))
MAX_LINES = 50000
MAX_LINE_CHARS = 2000
FIELDS = "PRIORITY,MESSAGE,INVOCATION_ID,_SYSTEMD_INVOCATION_ID"

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_ERROR = re.compile(r"\b(CRITICAL|FATAL|ERROR|Traceback)\b|\bFailed\b|failed with result|status=[1-9]")
_WARNING = re.compile(r"\bWARN(ING)?\b")
_DEBUG = re.compile(r"\bDEBUG\b")
_OK = re.compile(r"Deactivated successfully|^Finished |\bsucceeded\b|\bcompleted\b", re.IGNORECASE)
_SYSTEMD = re.compile(r"^(Starting|Started|Stopping|Stopped) ")
_FAILURE = re.compile(r"Failed with result|Main process exited, code=\w+, status=[1-9]|^Failed to start")
_FINISH = re.compile(r"Deactivated successfully|^Finished ")


def journal_command(unit: str, since: str = DEFAULT_RANGE, priority: str = "", pattern: str = "",
                    regex: bool = False, follow: bool = True, until: str = "") -> list:
    """The journalctl command for one unit. `pattern` is matched by journalctl itself (case-insensitive), so it
    searches the whole range and not just the lines on screen."""
    command = ["journalctl", "-u", unit, "-o", "json", f"--output-fields={FIELDS}", "--no-pager",
               "--since", since, "-n", str(MAX_LINES)]
    if until:
        command += ["--until", until]
    if priority:
        command += ["-p", priority]
    if pattern:
        command += ["-g", pattern if regex else re.escape(pattern), "--case-sensitive=false"]
    if follow:
        command.append("-f")
    return command


def pattern_regex(pattern: str, regex: bool) -> Optional["re.Pattern"]:
    """The compiled filter used to highlight matches, or None when empty or not a valid expression."""
    if not pattern:
        return None
    try:
        return re.compile(pattern if regex else re.escape(pattern), re.IGNORECASE)
    except re.error:
        return None


def regex_error(pattern: str) -> str:
    """Why `pattern` is not a valid regular expression, or ''."""
    try:
        re.compile(pattern)
    except re.error as exc:
        return str(exc)
    return ""


def parse_entry(line: str) -> Optional[dict]:
    """{'time': epoch seconds, 'priority': int or None, 'message': str, 'run': invocation id or ''} from one JSON
    line of journalctl output, or None when it is not an entry."""
    try:
        raw = json.loads(line)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    message = raw.get("MESSAGE")
    if isinstance(message, list):  # binary payloads arrive as a byte array
        message = bytes(b for b in message if isinstance(b, int) and 0 <= b < 256).decode("utf-8", "replace")
    try:
        stamp = int(raw.get("__REALTIME_TIMESTAMP", 0)) / 1_000_000
    except (TypeError, ValueError):
        stamp = 0.0
    try:
        priority = int(raw["PRIORITY"])
    except (KeyError, TypeError, ValueError):
        priority = None
    return {"time": stamp, "priority": priority, "message": str(message or ""),
            "run": str(raw.get("_SYSTEMD_INVOCATION_ID") or raw.get("INVOCATION_ID") or ""),
            "own": bool(raw.get("_SYSTEMD_INVOCATION_ID"))}


def clean(text: str) -> str:
    """Untrusted text made safe for the terminal: no escape or control characters, capped in length."""
    text = _CONTROL.sub("", text.replace("\t", "    "))
    return text if len(text) <= MAX_LINE_CHARS else text[:MAX_LINE_CHARS - 1] + "\u2026"


def level_style(message: str, priority: Optional[int]) -> str:
    """The Rich style for a line: the journal's priority first, then the level word the program printed (programs
    that log to stderr are all priority 6), then systemd's own start/finish wording."""
    if priority is not None and priority <= 3:
        return "bold red"
    if priority == 4:
        return "yellow"
    if _ERROR.search(message):
        return "red"
    if _WARNING.search(message):
        return "yellow"
    if _DEBUG.search(message):
        return "dim"
    if _OK.search(message):
        return "green"
    if _SYSTEMD.search(message):
        return "cyan"
    return ""


def render(entry: dict, highlight: Optional["re.Pattern"] = None) -> Text:
    """One journal entry as a coloured line: dim time, message in its level colour, filter matches reversed."""
    stamp = datetime.datetime.fromtimestamp(entry["time"]).strftime("%Y-%m-%d %H:%M:%S")
    message = clean(entry["message"])
    body = Text(message, style=level_style(message, entry["priority"]))
    if highlight is not None:
        for match in highlight.finditer(message):
            if match.end() > match.start():
                body.stylize("bold reverse", match.start(), match.end())
    line = Text(f"{stamp}  ", style="dim")
    line.append_text(body)
    return line


def summarize_runs(entries: Iterable[dict]) -> list:
    """Group entries by systemd invocation id into runs, newest first: {'id', 'start', 'end', 'lines', 'result'}.
    `lines` counts the unit's own output (what the program printed), `result` is 'ok', 'errors', 'failed' or
    'running'."""
    runs: dict = {}
    for entry in entries:
        if not entry["run"]:
            continue
        run = runs.setdefault(entry["run"], {"id": entry["run"], "start": entry["time"], "end": entry["time"],
                                             "lines": 0, "failed": False, "finished": False, "errors": False})
        run["start"], run["end"] = min(run["start"], entry["time"]), max(run["end"], entry["time"])
        message = entry["message"]
        if entry["own"]:
            run["lines"] += 1
            if (entry["priority"] is not None and entry["priority"] <= 3) or _ERROR.search(message):
                run["errors"] = True
        elif _FAILURE.search(message):
            run["failed"] = True
        elif _FINISH.search(message):
            run["finished"] = True
    result = []
    for run in sorted(runs.values(), key=lambda r: r["start"], reverse=True):
        state = "failed" if run["failed"] else "errors" if run["errors"] else "ok" if run["finished"] else "running"
        result.append({"id": run["id"], "start": run["start"], "end": run["end"], "lines": run["lines"],
                       "result": state})
    return result


def is_idle(run: dict) -> bool:
    """A run that printed at most one line and went well, such as a timer tick with nothing due."""
    return run["lines"] <= 1 and run["result"] == "ok"


def list_runs(unit: str, since: str = DEFAULT_RANGE) -> list:
    """The runs of a unit in the range, newest first. Raises OSError or subprocess.SubprocessError."""
    command = ["journalctl", "-u", unit, "-o", "json", f"--output-fields={FIELDS}", "--no-pager", "--since", since,
               "-n", "200000"]
    output = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False).stdout
    return summarize_runs(entry for entry in map(parse_entry, output.splitlines()) if entry)


def run_window(run: dict) -> tuple:
    """(since, until) strings that cover one run, widened to whole seconds."""
    return f"@{int(run['start'])}", f"@{int(run['end']) + 1}"


def run_label(run: dict) -> str:
    start = datetime.datetime.fromtimestamp(run["start"]).strftime("%Y-%m-%d %H:%M:%S")
    seconds = max(0, round(run["end"] - run["start"]))
    duration = f"{seconds // 60}m{seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"
    return f"{start}  {duration:>8}  {run['lines']:>5} lines  {run['result']}"
