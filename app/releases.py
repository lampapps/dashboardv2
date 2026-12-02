"""The newest release tag of the dashboard and of each agent type, looked up on GitHub by the tick about once a day and
compared with the versions installed. The dashboard only shows the result: it never installs anything and never
tells an agent to update."""

import logging
import sqlite3
import subprocess
import time
from typing import Optional

from . import db, settings, update
from .config import Config

logger = logging.getLogger(__name__)

# Built-in components. `agent_type` is what the agent reports in its heartbeat.
BUILTIN = {
    "dashboard": {"label": "Dashboard", "url": "https://github.com/lampapps/dashboardv2.git", "agent_type": ""},
    "snapshot": {"label": "Snapshot agent", "url": "https://github.com/lampapps/jabs-snapshot-agent.git",
                 "agent_type": "Snapshot"},
    "sync": {"label": "Sync agent", "url": "https://github.com/lampapps/jabs-sync-agent.git", "agent_type": "Sync"},
    "dns": {"label": "DNS backup agent", "url": "https://github.com/lampapps/jabs-dns-backup-agent.git",
            "agent_type": "DNS Backup"},
}
LAST_CHECK = "releases_last_check"
CHECK_INTERVAL_S = 24 * 3600
TIMEOUT_S = 20


class ReleaseError(Exception):
    """A look-up failed; the message is stored and shown."""


def components(cfg: Config) -> dict:
    """{name: {label, url, agent_type}}: the built-in components, with the URLs and types `updates.repos` changes,
    plus any custom component it adds."""
    found = {name: dict(item) for name, item in BUILTIN.items()}
    for repo in cfg.updates.repos:
        item = found.setdefault(repo.name, {"label": repo.name, "url": repo.url, "agent_type": ""})
        item["url"] = repo.url
        if repo.agent_type:
            item["agent_type"] = repo.agent_type
    return found


def newest_tag(url: str) -> Optional[str]:
    """The newest vMAJOR.MINOR.PATCH tag of a repository, or None when it has none. Only https is allowed, so a
    configured URL can never reach another transport (ext::, file:, ssh:)."""
    command = ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "ls-remote", "--tags",
               "--refs", url, "v*"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT_S, check=False,
                                env=update.git_env())
    except FileNotFoundError as exc:
        raise ReleaseError("git is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise ReleaseError(f"no answer from {url} within {TIMEOUT_S} s") from exc
    except OSError as exc:
        raise ReleaseError(f"git could not run: {exc}") from exc
    if result.returncode != 0:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise ReleaseError(lines[-1] if lines else f"git ls-remote exited with status {result.returncode}")
    tags = update.tags_from_listing(result.stdout)
    return tags[-1] if tags else None


def refresh(conn: sqlite3.Connection, cfg: Config, now: Optional[float] = None) -> dict:
    """Look every component up now and store the outcome; {name: error or None}. A failure of one does not stop the
    rest, and a failed look-up keeps the previous newest tag."""
    now = time.time() if now is None else now
    outcome = {}
    for name, item in components(cfg).items():
        try:
            tag, error = newest_tag(item["url"]), None
        except ReleaseError as exc:
            tag, error = None, str(exc)
        outcome[name] = error
        with db.transaction(conn):
            conn.execute(
                "INSERT INTO releases (component, url, latest_tag, checked_at, error) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(component) DO UPDATE SET url = excluded.url, checked_at = excluded.checked_at, "
                "error = excluded.error, "
                "latest_tag = CASE WHEN excluded.error IS NULL THEN excluded.latest_tag ELSE latest_tag END",
                (name, item["url"], tag, now, error))
    with db.transaction(conn):
        db.set_meta(conn, LAST_CHECK, repr(now))
    return outcome


def check_task(conn: sqlite3.Connection, cfg: Config, now: float) -> None:
    """The tick task: look up at most once a day, and not at all when `updates.check` is false."""
    if not cfg.updates.check:
        return
    last = db.get_meta(conn, LAST_CHECK)
    if last is not None and now - float(last) < CHECK_INTERVAL_S:
        return
    for name, error in refresh(conn, cfg, now).items():
        if error:
            logger.info("release check for %s failed: %s", name, error)


def stored(conn: sqlite3.Connection) -> dict:
    """{component: {url, latest_tag, checked_at, error}} as last stored; empty before the table exists."""
    try:
        return {row["component"]: dict(row) for row in conn.execute(
            "SELECT component, url, latest_tag, checked_at, error FROM releases")}
    except sqlite3.OperationalError:  # a database not migrated yet; the notice just stays hidden
        return {}


def compare(installed: Optional[str], latest: Optional[str]) -> Optional[dict]:
    """{installed, latest, available}, or None when either side is not a MAJOR.MINOR.PATCH version. An install that
    is ahead of the newest tag (made from a branch) is simply not behind."""
    have, newest = update.parse_version(installed or ""), update.parse_version(latest or "")
    if have is None or newest is None:
        return None
    return {"installed": installed, "latest": latest, "available": newest > have}


def dashboard_notice(conn: sqlite3.Connection) -> Optional[dict]:
    row = stored(conn).get("dashboard")
    return compare(settings.VERSION, row["latest_tag"] if row else None)


def agent_notice(known: dict, cfg: Config, agent_type: Optional[str], version: Optional[str]) -> Optional[dict]:
    """The notice for an agent from what `stored()` returned, matched by the agent_type it reports."""
    if not agent_type:
        return None
    wanted = agent_type.strip().casefold()
    for name, item in components(cfg).items():
        if item["agent_type"] and item["agent_type"].casefold() == wanted:
            row = known.get(name)
            return compare(version, row["latest_tag"] if row else None)
    return None


def behind(conn: sqlite3.Connection, cfg: Config, agent_ids: list) -> dict:
    """{'dashboard': notice or None, 'agents': [{id, name, agent_type, installed, latest}]} for what is out of date;
    only registered agents (by id) are listed."""
    known = stored(conn)
    wanted = set(agent_ids)
    agents = []
    for row in conn.execute("SELECT id, name, version, agent_type FROM agents ORDER BY name"):
        if row["id"] not in wanted:
            continue
        notice = agent_notice(known, cfg, row["agent_type"], row["version"])
        if notice and notice["available"]:
            agents.append({"id": row["id"], "name": row["name"], "agent_type": row["agent_type"],
                           "installed": notice["installed"], "latest": notice["latest"]})
    own = compare(settings.VERSION, known["dashboard"]["latest_tag"] if "dashboard" in known else None)
    return {"dashboard": own if own and own["available"] else None, "agents": agents}


def describe(conn: sqlite3.Connection, cfg: Config) -> list:
    """[{component, label, url, latest_tag, checked_at, error}] for every component, with None where nothing is stored."""
    known = stored(conn)
    rows = []
    for name, item in components(cfg).items():
        row = known.get(name, {})
        rows.append({"component": name, "label": item["label"], "url": item["url"],
                     "latest_tag": row.get("latest_tag"), "checked_at": row.get("checked_at"), "error": row.get("error")})
    return rows
