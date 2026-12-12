"""Agent-facing endpoints. These are the only routes that write; they require an API key."""

import logging
import socket
import sqlite3
import threading
import time
from contextlib import closing
from typing import Optional

from flask import Blueprint, current_app, jsonify, request
from pydantic import ValidationError

from .. import db, ingest, releases, settings, storage
from ..agents import AgentRegistry
from ..config import AgentConfig

logger = logging.getLogger(__name__)
bp = Blueprint("ingest", __name__)

# Rejected keys per remote address in the current window, so repeated guessing shows up in the log (never the key).
REJECT_WINDOW_S = 600
REJECT_FIRST_LOG = 3
REJECT_LOG_EVERY = 50
MAX_TRACKED_ADDRESSES = 1000
_rejected: dict = {}
_rejected_lock = threading.Lock()


def note_rejected_key(address: Optional[str], now: float) -> int:
    """Count a rejected key from `address`; warns on the third in a window and then every 50th. Returns the count."""
    address = address or "unknown"
    with _rejected_lock:
        started, count = _rejected.get(address, (now, 0))
        if now - started > REJECT_WINDOW_S:
            started, count = now, 0
        count += 1
        _rejected[address] = (started, count)
        if len(_rejected) > MAX_TRACKED_ADDRESSES:
            expired = [key for key, (first, _) in _rejected.items() if now - first > REJECT_WINDOW_S]
            for key in expired or [next(iter(_rejected))]:
                _rejected.pop(key, None)
    if count == REJECT_FIRST_LOG or (count > REJECT_FIRST_LOG and count % REJECT_LOG_EVERY == 0):
        logger.warning("%d rejected API keys from %s in the last %d minutes", count, address, REJECT_WINDOW_S // 60)
    return count


def _error(message: str, status: int):
    return jsonify({"error": message}), status


def _authenticate() -> tuple:
    """Return (agent, None) or (None, error_response)."""
    key = request.headers.get("X-API-Key", "").strip()
    if not key:
        return None, _error("Missing API key (X-API-Key header)", 401)
    registry: AgentRegistry = current_app.extensions["jabs_agents"]
    agent: Optional[AgentConfig] = registry.find_by_key(key)
    if agent is None:
        note_rejected_key(request.remote_addr, time.time())
        if registry.error:
            logger.warning("rejected an agent key while agents.yaml is invalid: %s", registry.error.splitlines()[-1].strip())
        return None, _error("Invalid API key", 403)
    if not agent.enabled:
        return None, _error(f"Agent '{agent.name}' is disabled", 403)
    if agent.allowed_ip and request.remote_addr != agent.allowed_ip:
        return None, _error("API key not accepted from this address", 403)
    return agent, None


def _parse(model):
    """Return (payload, None) or (None, error_response) for the JSON request body."""
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return None, _error("Request body must be a JSON object", 400)
    try:
        return model.model_validate(body), None
    except ValidationError as exc:
        first = exc.errors()[0]
        field = ".".join(str(part) for part in first["loc"])
        return None, _error(f"Invalid value for '{field}': {first['msg']}", 400)


@bp.post("/api/v2/heartbeat")
def submit_heartbeat():
    """The agent is alive: version, type and the machine it runs on."""
    agent, error = _authenticate()
    if error:
        return error
    payload, error = _parse(ingest.HeartbeatPayload)
    if error:
        return error
    try:
        with closing(db.connect()) as conn:
            return jsonify(ingest.record_heartbeat(conn, agent, payload, time.time())), 201
    except sqlite3.Error:
        logger.exception("failed to record heartbeat from agent %s", agent.name)
        return _error("Failed to process heartbeat", 500)


@bp.post("/api/v2/events")
def submit_event():
    agent, error = _authenticate()
    if error:
        return error
    payload, error = _parse(ingest.EventPayload)
    if error:
        return error
    try:
        with closing(db.connect()) as conn:
            return jsonify(ingest.record_event(conn, agent, payload, time.time())), 201
    except ingest.LimitExceeded as exc:
        return _error(str(exc), 409)
    except sqlite3.Error:
        logger.exception("failed to record event from agent %s", agent.name)
        return _error("Failed to process event", 500)


@bp.post("/api/v2/purge")
def target_purged():
    agent, error = _authenticate()
    if error:
        return error
    payload, error = _parse(ingest.PurgePayload)
    if error:
        return error
    if not payload.clean_external_ids():
        return _error("Missing required field: external_ids (non-empty list)", 400)
    try:
        with closing(db.connect()) as conn:
            return jsonify(ingest.record_purge(conn, agent, payload, time.time())), 200
    except sqlite3.Error:
        logger.exception("failed to record purge from agent %s", agent.name)
        return _error("Failed to record job target purge", 500)


@bp.post("/api/v2/storage")
def submit_storage():
    """Agent-reported storage usage (a NAS volume, a restic repository); opt-in per agent."""
    agent, error = _authenticate()
    if error:
        return error
    payload, error = _parse(storage.AgentStoragePayload)
    if error:
        return error
    now = time.time()
    try:
        with closing(db.connect()) as conn:
            with db.transaction(conn):
                if ingest.touch_agent(conn, agent, now, payload.hostname):
                    db.bump_rev(conn)
            stored = storage.store_samples(conn, storage.agent_samples(agent.id, payload, now))
    except sqlite3.Error:
        logger.exception("failed to record storage from agent %s", agent.name)
        return _error("Failed to record storage samples", 500)
    return jsonify({"success": True, "stored": stored}), 201


@bp.post("/api/v2/jobs")
def submit_jobs():
    """The agent's configured jobs with their sources and destinations, shown on the Agents page; opt-in per agent."""
    agent, error = _authenticate()
    if error:
        return error
    payload, error = _parse(ingest.JobsPayload)
    if error:
        return error
    try:
        with closing(db.connect()) as conn:
            stored = ingest.record_jobs(conn, agent, payload, time.time())
    except ingest.LimitExceeded as exc:
        return _error(str(exc), 409)
    except sqlite3.Error:
        logger.exception("failed to record jobs from agent %s", agent.name)
        return _error("Failed to record jobs", 500)
    return jsonify({"success": True, "stored": stored}), 201


@bp.get("/api/heartbeat")
def heartbeat():
    """Health check polled by Uptime Kuma and other monitors; no key needed."""
    with closing(db.connect()) as conn:
        errors = conn.execute("SELECT COUNT(*) FROM events WHERE event_type = 'error'").fetchone()[0]
        notice = releases.dashboard_notice(conn)
    return jsonify({
        "hostname": socket.gethostname(),
        "version": settings.VERSION,
        "status": "ok",
        "error_event_count": errors,
        "latest_version": notice["latest"] if notice else None,
        "update_available": bool(notice and notice["available"]),
    })
