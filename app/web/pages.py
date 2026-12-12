"""HTML pages. They are shells; data arrives from the /api/ui endpoints."""

import re
from contextlib import closing

from flask import Blueprint, abort, current_app, render_template

from .. import db, settings
from ..agents import resolve_hosts
from ..config import AGENT_ID_PATTERN

bp = Blueprint("pages", __name__)
MAX_HOST_LENGTH = 200
_AGENT_ID = re.compile(AGENT_ID_PATTERN)


@bp.get("/")
def overview():
    cfg = current_app.config["JABS_CONFIG"]
    return render_template("overview.html", badges=cfg.badges, version=settings.VERSION, page="overview")


@bp.get("/agents")
def agents():
    return render_template("agents.html", version=settings.VERSION, page="agents")


@bp.get("/hosts/<host>")
def host_page(host: str):
    if len(host) > MAX_HOST_LENGTH:
        abort(404)
    agents_ = current_app.extensions["jabs_agents"].agents()
    with closing(db.connect()) as conn:
        known = set(resolve_hosts(conn, agents_).values())
    if host not in known:
        abort(404)
    return render_template("host.html", version=settings.VERSION, page="agents", host=host)


def _find(agent_id: str):
    found = current_app.extensions["jabs_agents"].find_by_id(agent_id) if _AGENT_ID.match(agent_id) else None
    if found is None:
        abort(404)
    return found


@bp.get("/agents/<agent_id>")
def agent(agent_id: str):
    found = _find(agent_id)
    return render_template("agent.html", version=settings.VERSION, page="agents", agent_id=found.id, agent_name=found.name)


@bp.get("/agents/<agent_id>/jobs/<job_key>")
def job(agent_id: str, job_key: str):
    found = _find(agent_id)
    return render_template("job.html", version=settings.VERSION, page="agents", agent_id=found.id,
                           agent_name=found.name, job_key=job_key)
