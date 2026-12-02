"""Email notifications driven by the tick: offline-agent alerts and the periodic digest."""

import logging
import sqlite3
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from croniter import croniter

from . import activity, db, mailer, releases, status
from .agents import resolve_hosts
from .config import Config, ConfigError, load_agents

logger = logging.getLogger(__name__)

DIGEST_LAST_SENT = "digest_last_sent"
MAX_DIGEST_PROBLEMS = 50
MAX_ERROR_CHARS = 200


def _fmt(ts: float, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M %Z")


def _label(host: str, name: str) -> str:
    """How an agent is named in mail: its host and agent name, or just one when they are the same."""
    return name if host == name else f"{host} / {name}"


def _duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {rest} min" if rest else f"{hours} h"
    return f"{hours // 24} days {hours % 24} h"


# ---------------------------------------------------------------- offline alerts

def _offline_message(conn: sqlite3.Connection, cfg: Config, agent, last_contact: Optional[float],
                     down_since: float, alert_number: int, now: float) -> tuple:
    """(subject, text, html) of the offline alert for an agent."""
    tz = ZoneInfo(cfg.timezone)
    alert = cfg.email.offline_alert
    host = resolve_hosts(conn, [agent])[agent.id]
    text, html = mailer.render(
        "offline", agent=agent.name, host=host, label=_label(host, agent.name), notes=agent.notes, grace_minutes=agent.grace_minutes,
        last_contact=_fmt(last_contact, tz) if last_contact else "never",
        silent_for=_duration(now - last_contact) if last_contact else "an unknown time",
        down_since=_fmt(down_since, tz), alert_number=alert_number, max_alerts=alert.max_alerts,
        recovery=alert.send_recovery, generated=_fmt(now, tz))
    return f"JABS alert: agent {_label(host, agent.name)} is offline", text, html


def preview_offline_alert(conn: sqlite3.Connection, cfg: Config, agent, now: float) -> tuple:
    """(subject, text, html) as the offline alert would read if the agent went down now; sends nothing."""
    row = conn.execute("SELECT last_heartbeat FROM agents WHERE id = ?", (agent.id,)).fetchone()
    last_contact = row["last_heartbeat"] if row else None
    return _offline_message(conn, cfg, agent, last_contact, now, 1, now)


def _send_offline_alert(conn: sqlite3.Connection, cfg: Config, agent, state: sqlite3.Row, now: float) -> None:
    alert = cfg.email.offline_alert
    count = state["alert_count"]
    if alert.max_alerts and count >= alert.max_alerts:
        return
    if count and now - (state["last_alert_at"] or 0) < alert.repeat_interval_minutes * 60:
        return
    subject, text, html = _offline_message(conn, cfg, agent, state["last_heartbeat"], state["status_since"], count + 1, now)
    if mailer.send(cfg.email, subject, text, html):
        with db.transaction(conn):
            conn.execute("UPDATE agents SET alert_count = alert_count + 1, last_alert_at = ? WHERE id = ?",
                         (now, agent.id))


def _send_recovery(conn: sqlite3.Connection, cfg: Config, agent, state: sqlite3.Row, now: float) -> None:
    tz = ZoneInfo(cfg.timezone)
    host = resolve_hosts(conn, [agent])[agent.id]
    went_down = conn.execute("SELECT ts FROM agent_status_log WHERE agent_id = ? AND status = 'down' "
                             "ORDER BY ts DESC LIMIT 1", (agent.id,)).fetchone()
    back_at = state["status_since"] or now
    down_ts = went_down["ts"] if went_down else None
    text, html = mailer.render(
        "recovered", agent=agent.name, host=host, label=_label(host, agent.name), generated=_fmt(now, tz), back_at=_fmt(back_at, tz),
        down_since=_fmt(down_ts, tz) if down_ts else "unknown",
        down_for=_duration(back_at - down_ts) if down_ts else "unknown")
    mailer.send(cfg.email, f"JABS: agent {_label(host, agent.name)} is back", text, html)


def offline_alerts(conn: sqlite3.Connection, cfg: Config, now: float) -> None:
    """Email once an agent is logged down (repeating per config), and again when it recovers."""
    alert = cfg.email.offline_alert
    if not alert.enabled or not mailer.is_configured(cfg.email):
        return
    try:
        agents = load_agents()
    except ConfigError:
        return  # the web service already logs a broken agents.yaml
    states = {row["id"]: row for row in conn.execute(
        "SELECT id, status, status_since, last_heartbeat, alert_count, last_alert_at FROM agents")}
    for agent in agents:
        state = states.get(agent.id)
        if state is None:
            continue
        if state["status"] == "down" and agent.offline_alerts:
            _send_offline_alert(conn, cfg, agent, state, now)
        elif state["status"] in ("up", "disabled") and state["alert_count"]:
            if state["status"] == "up" and alert.send_recovery:
                _send_recovery(conn, cfg, agent, state, now)
            with db.transaction(conn):
                conn.execute("UPDATE agents SET alert_count = 0, last_alert_at = NULL WHERE id = ?",
                             (agent.id,))


# ---------------------------------------------------------------- digest

def digest_data(conn: sqlite3.Connection, cfg: Config, agents: list, since: float, now: float) -> dict:
    """What happened between `since` and `now`: finished runs, problem runs and agent outages."""
    tz = ZoneInfo(cfg.timezone)
    hosts = resolve_hosts(conn, agents)
    totals = {b: 0 for b in ("success", "failed", "stopped", "other")}
    per_agent: dict = {}
    problems = []
    names = {agent.id: agent.name for agent in agents}
    rows = conn.execute(
        "SELECT agent_id, job_name, target_label, status, completed_at, error_message FROM run_view "
        "WHERE completed_at >= ? AND completed_at <= ? ORDER BY completed_at DESC", (since, now)).fetchall()
    for row in rows:
        bucket = activity.bucket(row["status"])
        if bucket == "running":
            continue
        if bucket == "purged":
            bucket = "success"
        totals[bucket] += 1
        agent_name = names.get(row["agent_id"])
        if agent_name is None:  # an agent no longer in agents.yaml
            continue
        host = hosts.get(row["agent_id"], agent_name)
        per_agent.setdefault(row["agent_id"], {
            "agent": agent_name, "host": host, "label": _label(host, agent_name), **{b: 0 for b in totals}})[bucket] += 1
        if bucket in ("failed", "stopped"):
            problems.append({
                "when": _fmt(row["completed_at"], tz), "agent": agent_name, "host": host,
                "label": _label(host, agent_name), "job": row["job_name"],
                "target": row["target_label"], "status": row["status"],
                "error": " ".join((row["error_message"] or "").split())[:MAX_ERROR_CHARS]})

    outages = []
    for agent in agents:
        name = agent.name
        state = conn.execute("SELECT status FROM agents WHERE id = ?", (agent.id,)).fetchone()
        for start, end, kind in status.timeline(conn, agent.id, since, now):
            if kind != "down":
                continue
            ongoing = end >= now and state is not None and state["status"] == "down"
            outages.append({"agent": name, "host": hosts[agent.id], "label": _label(hosts[agent.id], name), "start": _fmt(start, tz), "began_before": start <= since,
                            "end": _fmt(end, tz), "ongoing": ongoing, "duration": _duration(end - start),
                            "sort": start})
    outages.sort(key=lambda o: o["sort"])
    updates = []
    if cfg.updates.in_digest:
        behind = releases.behind(conn, cfg, [agent.id for agent in agents])
        if behind["dashboard"]:
            updates.append({"label": "Dashboard", "installed": behind["dashboard"]["installed"],
                            "latest": behind["dashboard"]["latest"]})
        updates += [{"label": _label(hosts[a["id"]], a["name"]), "installed": a["installed"], "latest": a["latest"]}
                    for a in behind["agents"]]
    return {
        "period_start": _fmt(since, tz), "period_end": _fmt(now, tz), "generated": _fmt(now, tz),
        "totals": totals, "per_agent": sorted(per_agent.values(), key=lambda a: (a["host"], a["agent"])),
        "problems": problems[:MAX_DIGEST_PROBLEMS], "problems_more": max(0, len(problems) - MAX_DIGEST_PROBLEMS),
        "outages": outages, "updates": updates,
    }


def digest_subject(data: dict, now: float, tz: ZoneInfo) -> str:
    totals = data["totals"]
    subject = (f"JABS digest {datetime.fromtimestamp(now, tz):%Y-%m-%d}: "
               f"{totals['success']} ok, {totals['failed']} failed, {totals['stopped']} stopped")
    down = sum(1 for o in data["outages"] if o["ongoing"])
    return subject + (f", {down} agent{'s' if down != 1 else ''} offline" if down else "")


def send_digest(conn: sqlite3.Connection, cfg: Config, since: float, now: float) -> Optional[bool]:
    """Send the digest for the period; None when there was nothing to report."""
    try:
        agents = load_agents()
    except ConfigError:
        agents = []
    data = digest_data(conn, cfg, agents, since, now)
    if not (data["problems"] or data["outages"] or any(data["totals"].values())):
        return None
    text, html = mailer.render("digest", **data)
    return mailer.send(cfg.email, digest_subject(data, now, ZoneInfo(cfg.timezone)), text, html)


def digest_task(conn: sqlite3.Connection, cfg: Config, now: float) -> None:
    """Send the digest once its cron schedule has fired since the last one."""
    digest = cfg.email.digest
    if not digest.enabled or not mailer.is_configured(cfg.email):
        return
    last_sent = db.get_meta(conn, DIGEST_LAST_SENT)
    if last_sent is None:  # the first period starts now rather than reporting history nobody asked for
        with db.transaction(conn):
            db.set_meta(conn, DIGEST_LAST_SENT, repr(now))
        return
    since = float(last_sent)
    next_fire = croniter(digest.schedule, datetime.fromtimestamp(since, ZoneInfo(cfg.timezone))).get_next(datetime)
    if next_fire.timestamp() > now:
        return
    result = send_digest(conn, cfg, since, now)
    if result is None:
        logger.info("digest: nothing to report since %s", _fmt(since, ZoneInfo(cfg.timezone)))
    if result is not False:  # a failed send is retried on the next tick
        with db.transaction(conn):
            db.set_meta(conn, DIGEST_LAST_SENT, repr(now))
