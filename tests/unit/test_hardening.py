"""Privilege split helpers, security headers, ingest caps and the stale-run task."""

import logging
import math
import os
import pwd
import time
from types import SimpleNamespace

import pytest

from app import config, db, ingest, perms, runs, settings, tick
from app.web import api_ingest, create_app

from ..seed import add_run

EVENTS = "/api/v2/events"


@pytest.fixture
def client(home):
    db.init_db()
    return create_app(config.load_config()).test_client()


@pytest.fixture
def key(home):
    return config.add_agent("nas1")


def post(client, key, path=EVENTS, **fields):
    if path == EVENTS:
        fields.setdefault("run_id", "r0")
        fields.setdefault("job_id", "J1")
        fields.setdefault("target_id", "T")
    return client.post(path, json=fields, headers={"X-API-Key": key})


class TestFixPermissions:
    def test_it_does_nothing_unless_root(self, home, monkeypatch):
        monkeypatch.setattr(os, "geteuid", lambda: 1000)
        monkeypatch.setattr(os, "chown", lambda *a: pytest.fail("chown"))
        assert perms.fix_permissions("whoever") == []

    def test_config_goes_to_root_and_data_to_the_service_account(self, home, monkeypatch):
        (home / "data").mkdir()
        (home / "data" / "jabs.sqlite").write_text("")
        settings.AGENTS_PATH.write_text("agents: []\n")
        owned, modes = {}, {}
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=900, pw_gid=901))
        monkeypatch.setattr(os, "chown", lambda path, uid, gid: owned.__setitem__(str(path), (uid, gid)))
        monkeypatch.setattr(os, "chmod", lambda path, mode: modes.__setitem__(str(path), mode))
        assert perms.fix_permissions("svc") == []
        assert owned[str(settings.CONFIG_PATH)] == (0, 901) and modes[str(settings.CONFIG_PATH)] == 0o640
        assert owned[str(settings.AGENTS_PATH)] == (0, 901)
        assert owned[str(settings.DB_PATH)] == (900, 901) and owned[str(settings.DATA_DIR)] == (900, 901)
        assert modes[str(settings.DATA_DIR)] == 0o750

    def test_a_missing_account_is_reported_not_raised(self, home, monkeypatch):
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        assert "does not exist" in perms.fix_permissions("no-such-account-xyz")[0]

    def test_the_service_user_comes_from_the_installed_unit(self, home, monkeypatch, tmp_path):
        units = tmp_path / "units"
        units.mkdir()
        (units / "jabs-dashboard.service").write_text(f"[Service]\nUser=svc\nWorkingDirectory={home}\n")
        monkeypatch.setattr(perms, "UNIT_DIR", units)
        assert perms.service_user() == "svc"
        monkeypatch.setattr(perms, "UNIT_DIR", tmp_path / "none")
        assert perms.service_user() == settings.SERVICE_USER == "jabs-dashboard"


class TestHeaders:
    def test_every_response_carries_the_security_headers(self, client):
        resp = client.get("/")
        assert resp.headers["X-Frame-Options"] == "DENY" and resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["Referrer-Policy"] == "no-referrer"
        csp = resp.headers["Content-Security-Policy"]
        for part in ("default-src 'self'", "img-src 'self'", "style-src 'self'", "script-src 'self'",
                     "frame-ancestors 'none'"):
            assert part in csp

    def test_badge_hosts_may_serve_images(self, home):
        cfg = config.load_config()
        cfg.badges = [config.Badge(label="a", image_url="http://kuma.lan:3001/api/badge/1/status")]
        assert "img-src 'self' http://kuma.lan:3001;" in create_app(cfg).test_client().get("/").headers[
            "Content-Security-Policy"] + ";"

    def test_templates_have_no_inline_script_or_style(self, client):
        html = client.get("/").get_data(as_text=True)
        assert "<style" not in html and " style=" not in html and "onclick=" not in html
        assert not [tag for tag in html.split("<script")[1:] if "src=" not in tag.split(">")[0]]

    def test_the_server_binds_to_localhost_by_default(self):
        assert config.ServerConfig().host == "127.0.0.1"


class TestIngestCaps:
    def test_a_purge_with_too_many_ids_is_a_400(self, client, key):
        resp = post(client, key, path="/api/v2/purge", job_id="J", target_id="T",
                    external_ids=[str(i) for i in range(ingest.MAX_PURGE_IDS + 1)])
        assert resp.status_code == 400

    def test_jobs_and_targets_are_capped(self, client, key, monkeypatch):
        monkeypatch.setattr(ingest, "MAX_STORED_JOBS", 2)
        monkeypatch.setattr(ingest, "MAX_STORED_TARGETS", 2)
        assert post(client, key, job_id="A").status_code == 201
        assert post(client, key, job_id="B").status_code == 201
        assert post(client, key, job_id="C").status_code == 409
        assert post(client, key, job_id="A", target_id="T2").status_code == 201
        assert post(client, key, job_id="A", target_id="T3").status_code == 409
        assert post(client, key, job_id="A", target_id="T").status_code == 201   # known ones keep working

    def test_events_per_run_are_capped_but_the_final_one_is_kept(self, client, key, monkeypatch):
        monkeypatch.setattr(ingest, "MAX_EVENTS_PER_RUN", 3)
        for i in range(5):
            assert post(client, key, event_type="heartbeat", stage=f"s{i}", message="x").status_code == 201
        post(client, key, event_type="backup_complete", duration_seconds=1)
        conn = db.connect()
        count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        status = conn.execute("SELECT status FROM runs").fetchone()[0]
        conn.close()
        assert count == 4 and status == "success"

    @pytest.mark.parametrize("bad", [math.nan, math.inf, 5.0, 1e18, 1_800_000_000.0 + 3 * 86400, True, "x"])
    def test_implausible_timestamps_fall_back_to_server_time(self, bad):
        now = 1_800_000_000.0
        assert ingest.event_time(bad, now) == now

    def test_plausible_timestamps_are_kept(self):
        now = 1_800_000_000.0
        assert ingest.event_time(now - 500, now) == now - 500 and ingest.event_time(now + 3600, now) == now + 3600


class TestRejectedKeys:
    def test_repeated_bad_keys_are_logged_without_the_key(self, client, caplog):
        api_ingest._rejected.clear()
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                assert post(client, "not-a-real-key-123").status_code == 403
        messages = " ".join(r.getMessage() for r in caplog.records)
        assert "rejected API keys" in messages and "not-a-real-key-123" not in messages

    def test_the_counter_restarts_after_the_window(self):
        api_ingest._rejected.clear()
        assert [api_ingest.note_rejected_key("1.2.3.4", t) for t in (0, 1)] == [1, 2]
        assert api_ingest.note_rejected_key("1.2.3.4", api_ingest.REJECT_WINDOW_S + 5) == 1


class TestStaleRuns:
    def test_a_silent_running_run_is_failed_once(self, home):
        db.init_db()
        conn = db.connect()
        now = 1_800_000_000.0
        old = add_run(conn, status="running", started=now - 10 * 3600, run_id="old")
        fresh = add_run(conn, job="K", status="running", started=now - 60, run_id="fresh")
        done = add_run(conn, job="L", status="success", started=now - 10 * 3600, run_id="done")
        conn.commit()
        rev = db.get_meta(conn, "rev")
        assert runs.mark_stale(conn, now, 360) == 1
        row = conn.execute("SELECT status, error_message FROM runs WHERE id = ?", (old,)).fetchone()
        assert row["status"] == "failed" and row["error_message"] == runs.STALE_MESSAGE
        assert conn.execute("SELECT status FROM runs WHERE id = ?", (fresh,)).fetchone()[0] == "running"
        assert conn.execute("SELECT status FROM runs WHERE id = ?", (done,)).fetchone()[0] == "success"
        events = conn.execute("SELECT event_type, message FROM events WHERE run_pk = ?", (old,)).fetchall()
        assert [tuple(e) for e in events] == [("error", runs.STALE_MESSAGE)]
        assert db.get_meta(conn, "rev") != rev
        after = db.get_meta(conn, "rev")
        assert runs.mark_stale(conn, now, 360) == 0 and db.get_meta(conn, "rev") == after
        conn.close()

    def test_progress_keeps_a_run_alive(self, home):
        db.init_db()
        conn = db.connect()
        now = 1_800_000_000.0
        pk = add_run(conn, status="running", started=now - 10 * 3600, run_id="r")
        conn.execute("UPDATE runs SET progress_updated_at = ? WHERE id = ?", (now - 60, pk))
        assert runs.mark_stale(conn, now, 360) == 0
        conn.close()

    def test_the_threshold_is_configurable_and_the_tick_runs_it(self, home):
        assert config.load_config().runs.stale_minutes == 360
        settings.CONFIG_PATH.write_text(settings.CONFIG_PATH.read_text() + "\nruns:\n  stale_minutes: 30\n")
        cfg = config.load_config()
        assert cfg.runs.stale_minutes == 30
        db.init_db()
        conn = db.connect()
        now = 1_800_000_000.0
        add_run(conn, status="running", started=now - 3600, run_id="r")
        conn.commit()
        assert "stale runs" in [name for name, _ in tick.TASKS]
        tick.run_once(conn, cfg, now)
        assert conn.execute("SELECT status FROM runs").fetchone()[0] == "failed"
        conn.close()
