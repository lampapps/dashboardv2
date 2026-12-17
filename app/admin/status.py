"""What the Status tab shows (no Textual imports, so it is easy to test)."""

import socket
import sqlite3
import time
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from .. import activity, config, db, maintenance, notify, releases, settings
from ..status import effective_status, gap_end
from . import checks, service
from .util import ago, db_state, format_bytes, run_db

DAY_S = 86400


def _when(raw: Optional[str], tz: ZoneInfo, now: float, never: str = "never") -> str:
    """'2026-01-02 08:00 (5 h ago)' for a stored epoch time."""
    try:
        ts = float(raw or "")
    except ValueError:
        return never
    return f"{datetime.fromtimestamp(ts, tz):%Y-%m-%d %H:%M} ({ago(ts, now)})"


def _unit_text(base: Optional[str], suffix: str) -> str:
    if not service.available():
        return "systemd is not available on this host"
    if base is None:
        return "no unit found for this install"
    status = service.unit_status(f"{base}{suffix}")
    return f"{status['active']}, {status['enabled']}"


def _database_facts(conn: sqlite3.Connection, cfg: config.Config, agents: list, now: float) -> dict:
    """What the Agents, runs, release and tick rows need from the database."""
    rows = {row["id"]: row for row in conn.execute("SELECT id, status, last_heartbeat FROM agents")}
    gap = gap_end(conn)
    counts: dict = {}
    offline = []
    for agent in agents:
        row = rows.get(agent.id)
        state = effective_status(agent, row["status"] if row else None, row["last_heartbeat"] if row else None, now, gap)
        counts[state] = counts.get(state, 0) + 1
        if state == "down":
            offline.append(agent.name)
    names = {agent.id: agent.name for agent in agents}
    running = [f"{row['job_name']} ({names.get(row['agent_id'], row['agent_id'])})" for row in conn.execute(
        "SELECT agent_id, job_name FROM run_view WHERE status IN (%s) ORDER BY started_at"
        % ", ".join("?" * len(activity.BUCKET_STATUSES["running"])), activity.BUCKET_STATUSES["running"])]
    buckets: dict = {}
    for row in conn.execute("SELECT status, COUNT(*) AS n FROM runs WHERE started_at >= ? GROUP BY status", (now - DAY_S,)):
        key = activity.bucket(row["status"])
        buckets[key] = buckets.get(key, 0) + row["n"]
    behind = releases.behind(conn, cfg, [agent.id for agent in agents])
    return {"counts": counts, "offline": offline, "running": running, "runs": buckets,
            "behind": [f"{item['name']} {item['installed']} < {item['latest']}" for item in behind["agents"]],
            "notice": releases.dashboard_notice(conn),
            "digest": db.get_meta(conn, notify.DIGEST_LAST_SENT), "release_check": db.get_meta(conn, releases.LAST_CHECK),
            "tick": db.get_meta(conn, "last_tick_ts")}


def rows(cfg: Optional[config.Config], agents: Optional[list] = None, load_error: Optional[str] = None,
         base: Optional[str] = None, now: Optional[float] = None) -> list:
    """[(item, value)] describing this install: version, config, server, database, agents, runs, email, units and
    file permissions. `agents` is the registry (None when agents.yaml could not be read); `base` is the unit name."""
    now = time.time() if now is None else now
    state = db_state()
    facts: Optional[dict] = None
    if cfg is not None and state["exists"] and not state["error"] and state["version"] == state["supported"]:
        try:
            facts = run_db(_database_facts, cfg, agents or [], now)
        except sqlite3.Error:
            facts = None
    tz = ZoneInfo(cfg.timezone) if cfg is not None else ZoneInfo("UTC")
    items = [("Version", settings.VERSION), ("Install", str(settings.BASE_DIR))]
    notice = facts["notice"] if facts else None
    items.append(("Update", f"{notice['latest']} is available" if notice and notice["available"] else "none known"))
    if cfg is None:
        items.append(("Config", f"needs attention: {load_error}"))
    else:
        items.append(("Config", "valid" if agents is not None else f"valid; agents.yaml needs attention: {load_error}"))
    items.append(("Hostname", socket.gethostname()))
    server = _unit_text(base, ".service")
    if cfg is not None:
        server += f"; listening on {cfg.server.host}:{cfg.server.port}"
    items.append(("Server", server))
    items.append(("Data directory", str(settings.DATA_DIR)))
    if not state["exists"]:
        items.append(("Database", f"{settings.DB_PATH} does not exist yet (Database tab, m)"))
    elif state["error"]:
        items.append(("Database", f"cannot read {settings.DB_PATH}: {state['error']}"))
    else:
        sizes = maintenance.file_sizes()
        items.append(("Database", f"{settings.DB_PATH} ({format_bytes(sizes['db'])} + {format_bytes(sizes['wal'])} WAL)"))
        items.append(("Schema", f"{state['version']} (this code supports {state['supported']})"))
    if agents is not None and facts is not None:
        counts = facts["counts"]
        order = ("up", "down", "disabled", "unknown", "new")
        detail = ", ".join(f"{counts[name]} {name}" for name in order if counts.get(name))
        items.append(("Agents", f"{len(agents)}" + (f" ({detail})" if detail else "")))
        items.append(("Offline now", ", ".join(facts["offline"]) or "nothing"))
        items.append(("Running now", ", ".join(facts["running"]) or "nothing"))
        buckets = facts["runs"]
        parts = [f"{buckets[name]} {name}" for name in ("success", "purged", "failed", "stopped", "running", "other")
                 if buckets.get(name)]
        items.append(("Runs (24h)", f"{sum(buckets.values())}" + (f" ({', '.join(parts)})" if parts else "")))
    if cfg is not None:
        items.append(("Email", "configured" if cfg.email.smtp_server and cfg.email.to_addrs else "not configured"))
        if facts:
            items.append(("Last digest", _when(facts["digest"], tz, now)))
            items.append(("Last release check", _when(facts["release_check"], tz, now)))
            items.append(("Agents behind", ", ".join(facts["behind"]) or "none"))
    if service.available() and base is not None:
        timer = service.unit_status(f"{base}-tick.timer")
        items.append(("Timer", f"{timer['active']}, {timer['enabled']}; next {timer['next']}"))
    else:
        items.append(("Timer", _unit_text(base, "-tick.timer")))
    if facts:
        items.append(("Last tick", _when(facts["tick"], tz, now)))
    problems = [r for r in (checks.check_file(entry) for entry in checks.managed_files()) if r["state"] == "warn"]
    items.append(("Permissions", "OK" if not problems else f"{len(problems)} problem(s); see the Config tab"))
    return items
