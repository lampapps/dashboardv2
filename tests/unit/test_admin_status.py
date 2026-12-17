"""The Status tab's rows (app.admin.status.rows)."""

import time

from app import config, db
from app.admin import status
from app.config import AgentConfig

from ..seed import add_run, aid


def values(items):
    return dict(items)


def agent(name, **kw):
    return AgentConfig(id=aid(name), name=name, key_hash="0" * 64, **kw)


class TestRows:
    def test_labels_follow_the_agent_console_then_the_dashboard_extras(self, home):
        labels = [item for item, _ in status.rows(config.load_config(), [])]
        assert labels[:4] == ["Version", "Install", "Update", "Config"]
        assert {"Hostname", "Server", "Data directory", "Database", "Email", "Timer", "Permissions"} <= set(labels)

    def test_no_database_yet_is_explained(self, home):
        rows = values(status.rows(config.load_config(), []))
        assert "does not exist yet" in rows["Database"]
        assert "Agents" not in rows

    def test_config_error_is_reported(self, home):
        rows = values(status.rows(None, None, "bad yaml"))
        assert rows["Config"] == "needs attention: bad yaml"

    def test_agents_and_runs_are_counted(self, home):
        (home / "data").mkdir()
        db.init_db()
        now = time.time()
        conn = db.connect()
        add_run(conn, agent=aid("up1"), job="J", status="success", started=now - 600)
        add_run(conn, agent=aid("up1"), job="K", status="failed", started=now - 500, target="T2")
        add_run(conn, agent=aid("up1"), job="Busy", status="running", started=now - 60, target="T3")
        conn.execute("UPDATE agents SET status = 'up', last_heartbeat = ? WHERE id = ?", (now, aid("up1")))
        conn.close()
        agents = [agent("up1"), agent("off", enabled=False)]
        rows = values(status.rows(config.load_config(), agents, now=now))
        assert rows["Agents"] == "2 (1 up, 1 disabled)"
        assert rows["Offline now"] == "nothing"
        assert rows["Running now"] == "Busy (up1)"
        assert rows["Runs (24h)"] == "3 (1 success, 1 failed, 1 running)"
        assert rows["Last digest"] == "never"
        assert rows["Agents behind"] == "none"
