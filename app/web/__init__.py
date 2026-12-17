"""Flask application factory for the read-only UI and the agent API."""

import time
from contextlib import closing
from typing import Optional
from urllib.parse import urlparse

from flask import Flask, jsonify, render_template, request

from .. import db, releases, settings
from ..agents import AgentRegistry
from ..config import Config, load_config

# Agent payloads are small JSON; anything larger is a mistake or abuse.
MAX_REQUEST_BYTES = 1024 * 1024


def content_security_policy(cfg: Config) -> str:
    """Everything the pages load comes from this server; only the status badges (Uptime Kuma or any image URL
    from config.yaml) may be images from another host."""
    origins = sorted({f"{u.scheme}://{u.netloc}" for u in (urlparse(b.image_url) for b in cfg.badges)})
    return "; ".join([
        "default-src 'self'", "img-src " + " ".join(["'self'", *origins]), "style-src 'self'", "script-src 'self'",
        "frame-ancestors 'none'",
    ])


def create_app(cfg: Optional[Config] = None) -> Flask:
    cfg = cfg or load_config()
    app = Flask(__name__)
    app.config["JABS_CONFIG"] = cfg
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES
    # Revalidate static files on every load (cheap 304s) so an upgrade is never masked by a stale cache.
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.extensions["jabs_agents"] = AgentRegistry()
    app.extensions["jabs_agents"].agents()  # load now, so a broken agents.yaml is logged at startup

    csp = content_security_policy(cfg)

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = csp
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    from . import api_ingest, api_ui, pages

    app.register_blueprint(api_ingest.bp)
    app.register_blueprint(api_ui.bp)
    app.register_blueprint(pages.bp)

    @app.get("/healthz")
    def healthz():
        """200 while the database is readable; reports how long ago the timer last ran and whether a newer release exists."""
        try:
            with closing(db.connect()) as conn:
                last_tick = db.get_meta(conn, "last_tick_ts")
                notice = releases.dashboard_notice(conn)
        except Exception as exc:  # pylint: disable=broad-except
            app.logger.error("healthz database check failed: %s", exc)
            return jsonify({"status": "error"}), 503
        tick_age = None if last_tick is None else round(time.time() - float(last_tick))
        return jsonify({"status": "ok", "version": settings.VERSION, "tick_age_s": tick_age,
                        "latest_version": notice["latest"] if notice else None,
                        "update_available": bool(notice and notice["available"])})

    @app.get("/favicon.ico")
    def favicon():
        return app.send_static_file("img/favicon.ico")

    @app.errorhandler(404)
    def not_found(error):
        """A friendly page for browsers; the API keeps Flask's plain 404 so agents see no HTML."""
        if request.path.startswith("/api/"):
            return error
        return render_template("404.html", version=settings.VERSION, page=None), 404

    @app.context_processor
    def dashboard_update():
        """What is out of date, for the top bar of every page; never breaks a page."""
        try:
            with closing(db.connect()) as conn:
                behind = releases.behind(conn, cfg, [a.id for a in app.extensions["jabs_agents"].agents()])
        except Exception:  # pylint: disable=broad-except  # a page must render even if the database is unreadable
            return {"update_notice": None, "agent_updates": 0}
        return {"update_notice": behind["dashboard"], "agent_updates": len(behind["agents"])}

    return app
