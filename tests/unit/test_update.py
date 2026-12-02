import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import __main__ as cli
from app import db, settings, update
from app.admin import service

SETUP_OK = "#!/bin/sh\necho ran >> ran.log\n"
SETUP_FAILS = "#!/bin/sh\nexit 1\n"
# A release whose setup migrates the database and then fails, like a bad migration or a config that no longer validates.
SETUP_MIGRATES_THEN_FAILS = (
    "#!/bin/sh\npython3 -c \"import sqlite3,os; c=sqlite3.connect(os.environ['JABS_TEST_DB']); "
    "c.execute('CREATE TABLE migrated (x)'); c.commit()\"\nexit 1\n")


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(cwd), *args],
                            check=True, capture_output=True, text=True)
    return result.stdout.strip()


def release(origin: Path, version: str, files: dict = None, tag: str = None) -> None:
    """Commit a new version on main and tag it."""
    files = {"VERSION": version + "\n", **(files or {})}
    for name, text in files.items():
        path = origin / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if name.endswith(".sh"):
            path.chmod(0o755)
    git(origin, "add", "-A")
    git(origin, "commit", "-q", "-m", f"{version} - release")
    git(origin, "tag", tag or f"v{version}")


@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origin"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    release(repo, "0.1.0", {"setup.sh": SETUP_OK, "deploy/unit.txt": "one\n"})
    return repo


@pytest.fixture
def clone(origin, home, tmp_path, monkeypatch):
    """An install at v0.1.0 (a detached HEAD, like bootstrap makes it) with an initialised database."""
    target = tmp_path / "install"
    git(tmp_path, "-c", "advice.detachedHead=false", "clone", "-q", "--branch", "v0.1.0", str(origin), str(target))
    monkeypatch.setattr(update, "CODE_DIR", target)
    monkeypatch.setattr(settings, "VERSION", "0.1.0")
    monkeypatch.setenv("JABS_TEST_DB", str(settings.DB_PATH))
    db.init_db()
    return target


def tables() -> set:
    conn = sqlite3.connect(settings.DB_PATH)
    try:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


class TestVersionsAndCheck:
    def test_parse_version(self):
        assert update.parse_version("v0.10.2") == (0, 10, 2) and update.parse_version("1.2.3") == (1, 2, 3)
        assert update.parse_version("v1.2") is None and update.parse_version("v1.2.3-rc1") is None

    def test_release_tags_are_sorted_by_number_and_ignore_other_tags(self, origin, clone):
        release(origin, "0.2.0")
        release(origin, "0.10.0")
        git(origin, "tag", "v0.11")
        git(origin, "tag", "nightly")
        assert update.release_tags() == ["v0.1.0", "v0.2.0", "v0.10.0"]
        assert update.latest_tag() == "v0.10.0"

    def test_no_release_tags_is_an_error(self, origin, clone):
        git(origin, "tag", "-d", "v0.1.0")
        with pytest.raises(update.UpdateError, match="no release tags"):
            update.latest_tag()

    def test_not_a_clone_is_an_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(update, "CODE_DIR", tmp_path)
        with pytest.raises(update.UpdateError, match="not a git clone"):
            update.describe()

    def test_check_reports_up_to_date_and_newer(self, origin, clone):
        info = update.check()
        assert info["available"] is False and info["latest"] == "v0.1.0" and info["tag"] == "v0.1.0"
        release(origin, "0.2.0")
        assert update.check()["available"] is True

    def test_an_unreachable_origin_is_an_update_error(self, origin, clone):
        git(clone, "remote", "set-url", "origin", str(origin) + "-gone")
        with pytest.raises(update.UpdateError, match="ls-remote failed"):
            update.check()


class TestApply:
    def messages(self):
        lines = []
        return lines, lines.append

    def test_moves_to_the_newest_release_refreshes_and_backs_up_the_database(self, origin, clone):
        release(origin, "0.2.0", {"setup.sh": SETUP_OK, "app.txt": "new\n"})
        lines, say = self.messages()
        old = update.apply(say=say)
        assert old == git(clone, "rev-parse", "v0.1.0^{commit}")
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.2.0"
        assert (clone / "app.txt").exists() and (clone / "ran.log").exists()
        assert any("0.2.0 - release" in line for line in lines) and lines[-1] == "Now at v0.2.0."
        (backup,) = settings.BACKUP_DIR.glob("pre-update-*.sqlite")
        assert any(str(backup) in line for line in lines)

    def test_already_there_changes_nothing(self, clone):
        lines, say = self.messages()
        assert update.apply(say=say) is None
        assert lines[-1] == "Already at v0.1.0." and not list(settings.BACKUP_DIR.glob("*"))

    def test_a_chosen_older_release_is_allowed(self, origin, clone):
        release(origin, "0.2.0")
        update.apply(say=lambda _: None)
        assert update.apply("v0.1.0", say=lambda _: None)
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.1.0"

    def test_unknown_and_malformed_releases_are_refused(self, clone):
        with pytest.raises(update.UpdateError, match="does not exist"):
            update.apply("v9.9.9")
        with pytest.raises(update.UpdateError, match="not a release tag"):
            update.apply("main")

    def test_local_changes_block_it(self, origin, clone):
        release(origin, "0.2.0")
        (clone / "deploy" / "unit.txt").write_text("edited\n")
        with pytest.raises(update.UpdateError, match="local changes"):
            update.apply()
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.1.0"

    def test_untracked_files_do_not_block_it(self, origin, clone):
        release(origin, "0.2.0")
        (clone / ".env").write_text("SECRET=1\n")
        assert update.apply(say=lambda _: None)
        assert (clone / ".env").read_text() == "SECRET=1\n"

    def test_a_branch_needs_force(self, origin, clone):
        release(origin, "0.2.0")
        git(clone, "checkout", "-q", "-b", "work")
        with pytest.raises(update.UpdateError, match="development copy"):
            update.apply()
        assert update.apply(force=True, say=lambda _: None)
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.2.0"

    def test_a_failing_refresh_goes_back(self, origin, clone):
        release(origin, "0.2.0", {"setup.sh": SETUP_FAILS})
        lines, say = self.messages()
        with pytest.raises(update.UpdateError, match="undone"):
            update.apply(say=say)
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.1.0"
        assert (clone / "VERSION").read_text().strip() == "0.1.0"
        assert any("going back" in line for line in lines)

    def test_a_migration_that_ran_before_the_failure_is_undone_too(self, origin, clone):
        release(origin, "0.2.0", {"setup.sh": SETUP_MIGRATES_THEN_FAILS})
        conn = db.connect()
        db.set_meta(conn, "marker", "before")
        conn.close()
        lines, say = self.messages()
        with pytest.raises(update.UpdateError, match="undone"):
            update.apply(say=say)
        assert "migrated" not in tables()
        conn = db.connect()
        assert db.get_meta(conn, "marker") == "before"
        conn.close()
        assert any("database was put back" in line for line in lines)

    def test_without_a_database_there_is_nothing_to_back_up(self, origin, clone):
        for suffix in ("", "-wal", "-shm"):
            Path(f"{settings.DB_PATH}{suffix}").unlink(missing_ok=True)
        release(origin, "0.2.0")
        assert update.apply(say=lambda _: None)
        assert not settings.BACKUP_DIR.exists() or not list(settings.BACKUP_DIR.glob("pre-update-*"))

    def test_deploy_changed(self, origin, clone):
        release(origin, "0.2.0", {"README.md": "x\n"})
        release(origin, "0.3.0", {"deploy/unit.txt": "two\n"})
        first = update.apply("v0.2.0", say=lambda _: None)
        assert update.deploy_changed(first) is False
        second = update.apply("v0.3.0", say=lambda _: None)
        assert update.deploy_changed(second) is True


class TestCommand:
    @pytest.fixture
    def systemctl(self, monkeypatch):
        """Record every command the CLI runs instead of running it; detect_base finds an installed 'jabs-x'."""
        ran = []
        monkeypatch.setattr(service, "detect_base", lambda override=None: "jabs-x")
        monkeypatch.setattr(service, "installed_user", lambda base: "svc")
        monkeypatch.setattr(service, "stop_command", lambda base: ["stop", base])
        monkeypatch.setattr(service, "start_command", lambda base: ["start", base])
        monkeypatch.setattr(service, "install_command", lambda base, user: ["install", base, user])
        monkeypatch.setattr(cli, "subprocess", SimpleNamespace(
            run=lambda command, check=False: ran.append(list(command)) or subprocess.CompletedProcess(command, 0)))
        return ran

    def test_check_reports_without_changing_anything(self, origin, clone, capsys, systemctl):
        assert cli.main(["update", "--check"]) == 0
        out = capsys.readouterr().out
        assert "Installed: 0.1.0 (v0.1.0)" in out and "Up to date." in out
        release(origin, "0.2.0")
        assert cli.main(["update", "--check"]) == 0
        assert "A newer release is available" in capsys.readouterr().out
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.1.0" and systemctl == []

    def test_declining_the_question_cancels(self, origin, clone, capsys, monkeypatch, systemctl):
        release(origin, "0.2.0")
        monkeypatch.setattr("builtins.input", lambda prompt="": "n")
        assert cli.main(["update"]) == 1 and "Cancelled." in capsys.readouterr().out
        assert systemctl == []

    def test_the_services_are_stopped_while_the_code_is_replaced_and_started_after(self, origin, clone, systemctl):
        release(origin, "0.2.0", {"README.md": "x\n"})
        assert cli.main(["update", "--yes"]) == 0
        assert systemctl == [["stop", "jabs-x"], ["start", "jabs-x"]]
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.2.0"

    def test_the_units_are_reinstalled_between_stop_and_start_when_deploy_changed(self, origin, clone, systemctl):
        release(origin, "0.2.0", {"deploy/unit.txt": "two\n"})
        assert cli.main(["update", "--yes"]) == 0
        assert systemctl == [["stop", "jabs-x"], ["install", "jabs-x", "svc"], ["start", "jabs-x"]]

    def test_a_failed_update_still_starts_the_services_again(self, origin, clone, systemctl, capsys):
        release(origin, "0.2.0", {"setup.sh": SETUP_FAILS})
        assert cli.main(["update", "--yes"]) == 1
        assert systemctl == [["stop", "jabs-x"], ["start", "jabs-x"]]
        assert "undone" in capsys.readouterr().err
        assert git(clone, "describe", "--tags", "--exact-match") == "v0.1.0"

    def test_a_blocked_update_also_leaves_the_services_running(self, origin, clone, systemctl, capsys):
        release(origin, "0.2.0")
        (clone / "deploy" / "unit.txt").write_text("edited\n")
        assert cli.main(["update", "--yes"]) == 1
        assert "local changes" in capsys.readouterr().err
        assert systemctl[-1] == ["start", "jabs-x"]

    def test_no_units_leaves_systemd_alone(self, origin, clone, systemctl, capsys):
        release(origin, "0.2.0", {"deploy/unit.txt": "two\n"})
        assert cli.main(["update", "--yes", "--no-units"]) == 0
        assert systemctl == [] and "run `sudo deploy/install.sh`" in capsys.readouterr().out

    def test_without_installed_units_nothing_is_stopped(self, origin, clone, systemctl, monkeypatch):
        monkeypatch.setattr(service, "detect_base", lambda override=None: None)
        release(origin, "0.2.0")
        assert cli.main(["update", "--yes"]) == 0 and systemctl == []

    def test_a_failed_reinstall_is_reported(self, origin, clone, monkeypatch, capsys):
        release(origin, "0.2.0", {"deploy/unit.txt": "two\n"})
        ran = []
        monkeypatch.setattr(service, "detect_base", lambda override=None: "jabs-x")
        monkeypatch.setattr(service, "installed_user", lambda base: "svc")
        monkeypatch.setattr(service, "stop_command", lambda base: ["stop"])
        monkeypatch.setattr(service, "start_command", lambda base: ["start"])
        monkeypatch.setattr(service, "install_command", lambda base, user: ["install"])
        monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=lambda command, check=False: ran.append(command) or
                                                               subprocess.CompletedProcess(command, 1 if command == ["install"] else 0)))
        assert cli.main(["update", "--yes"]) == 1
        assert "Reinstalling the units failed" in capsys.readouterr().err and ran[-1] == ["start"]

    def test_it_works_without_a_valid_config(self, origin, clone, capsys, systemctl):
        settings.CONFIG_PATH.write_text("nonsense: true\n")
        assert cli.main(["update", "--check"]) == 0


class TestServiceHelpers:
    def test_install_command_and_user(self, tmp_path, monkeypatch):
        monkeypatch.setattr(service, "UNIT_DIR", tmp_path)
        (tmp_path / "jabs-x.service").write_text("[Service]\nUser=svc\nExecStart=/x\n")
        assert service.installed_user("jabs-x") == "svc" and service.installed_user("jabs-none") == ""
        command = service.install_command("jabs-x", "svc")
        assert command[-4:] == [str(service.CODE_DIR / "deploy" / "install.sh"), "--name", "jabs-x", "--user", "svc"][-4:] \
            or command[-5:] == [str(service.CODE_DIR / "deploy" / "install.sh"), "--name", "jabs-x", "--user", "svc"]
        assert "--user" not in service.install_command("jabs-x", "")

    def test_stop_and_start_cover_the_web_service_and_the_tick(self):
        stop, start = service.stop_command("jabs-x"), service.start_command("jabs-x")
        assert stop[-4:] == ["stop", "jabs-x.service", "jabs-x-tick.timer", "jabs-x-tick.service"]
        assert start[-3:] == ["start", "jabs-x.service", "jabs-x-tick.timer"]
        if os.geteuid() != 0:
            assert stop[0] == "sudo" and start[0] == "sudo"
