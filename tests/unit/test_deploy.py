import os
import pwd
import subprocess
import shutil
import sys
from pathlib import Path

import pytest

from .conftest import REPO_ROOT

BOOTSTRAP = REPO_ROOT / "deploy" / "bootstrap.sh"
SETUP = REPO_ROOT / "setup.sh"
INSTALL = REPO_ROOT / "deploy" / "install.sh"


def run(script, *args, **kwargs):
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, check=False, **kwargs)


class TestBootstrap:
    def test_the_scripts_are_valid_bash(self):
        for script in (BOOTSTRAP, SETUP, INSTALL):
            assert subprocess.run(["bash", "-n", str(script)], check=False).returncode == 0

    def test_dry_run_shows_every_step_and_changes_nothing(self, tmp_path):
        target = tmp_path / "dash"
        result = run(BOOTSTRAP, "--dry-run", "--no-deps", "--user", "no-such-account", "--dir", str(target),
                     "--ref", "v0.0.1", "--install-units")
        assert result.returncode == 0, result.stderr
        out = result.stdout
        assert "+ useradd --system --no-create-home --shell /usr/sbin/nologin no-such-account" in out
        assert f"clone --quiet --branch v0.0.1 https://github.com/lampapps/jabs_dashboard.git {target}" in out
        assert f"+ JABS_SERVICE_USER=no-such-account {target}/setup.sh --quiet" in out and "(as " not in out
        assert f"+ {target}/deploy/install.sh --name jabs-dashboard --wrapper-only" in out
        assert f"+ {target}/deploy/install.sh --name jabs-dashboard --user no-such-account\n" in out
        assert "jabs-dashboard update" in out and "register each agent" in out
        assert not target.exists()

    def test_the_services_are_not_installed_unless_asked(self, tmp_path):
        result = run(BOOTSTRAP, "--dry-run", "--no-deps", "--user", "no-such-account", "--dir", str(tmp_path / "a"),
                     "--ref", "v0.0.1")
        assert "install.sh --name jabs-dashboard --wrapper-only" in result.stdout
        assert "systemd units" not in result.stdout

    def test_the_default_directory_and_prerequisites(self):
        result = run(BOOTSTRAP, "--dry-run", "--no-deps", "--user", "no-such-account", "--ref", "v0.0.1")
        assert "/opt/jabs-dashboard" in result.stdout

    @pytest.mark.parametrize("args", [
        ["--user", "root"], ["--user", "Bad User"], ["--dir", "relative/dir"], ["--dir", "/opt/a b"],
        ["--name", "Bad_Name"], ["--ref", "a;b"], ["--read-all"], ["--bogus"]])
    def test_bad_arguments_are_refused(self, args):
        assert run(BOOTSTRAP, "--dry-run", *args).returncode != 0

    def test_it_must_run_as_root_unless_dry(self):
        if os.geteuid() == 0:
            pytest.skip("running as root")
        result = run(BOOTSTRAP, "--no-deps")
        assert result.returncode != 0 and "run as root" in result.stderr

    @pytest.fixture
    def stub_path(self, tmp_path):
        """A PATH of stubs: python3 is 3.10 (too old); tests add newer interpreters beside it."""
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        self.stub(bin_dir, "python3", 'case "$1" in --version) echo Python 3.10.12; exit 0;; esac\n'
                  'case "$2" in *version_info*) exit 1;; esac\nexit 0\n')
        for tool in ("git", "restic", "rsync"):
            self.stub(bin_dir, tool, "exit 0\n")
        for tool in ("id", "getent", "basename", "hostname", "cat", "ls"):
            real = shutil.which(tool)
            if real:
                (bin_dir / tool).symlink_to(real)
        return bin_dir

    @staticmethod
    def stub(bin_dir, name, body):
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    @staticmethod
    def dry_run(bin_dir, tmp_path, *args):
        return subprocess.run(
            [shutil.which("bash"), str(BOOTSTRAP), "--dry-run", "--user", "no-such-account", "--dir",
             str(tmp_path / "d"), "--ref", "v0.0.1", *args],
            capture_output=True, text=True, env={"PATH": str(bin_dir)}, check=False)

    def test_a_newer_python_that_is_not_the_default_is_used(self, stub_path, tmp_path):
        self.stub(stub_path, "python3.11", 'case "$1" in --version) echo Python 3.11.9;; esac\nexit 0\n')
        result = self.dry_run(stub_path, tmp_path)
        assert result.returncode == 0, result.stderr
        assert f"PYTHON={stub_path}/python3.11 {tmp_path}/d/setup.sh --quiet" in result.stdout

    def test_it_stops_when_no_python_is_new_enough(self, stub_path, tmp_path):
        result = self.dry_run(stub_path, tmp_path)
        assert result.returncode != 0
        assert "Python 3.11 or newer is required" in result.stderr and "--python" in result.stderr

    def test_python_option_chooses_the_interpreter(self, stub_path, tmp_path):
        self.stub(stub_path, "python3.12", "exit 0\n")
        result = self.dry_run(stub_path, tmp_path, "--python", "python3.12")
        assert result.returncode == 0, result.stderr
        assert f"PYTHON={stub_path}/python3.12 {tmp_path}/d/setup.sh --quiet" in result.stdout

    def test_python_option_must_name_an_interpreter_that_is_new_enough(self, stub_path, tmp_path):
        assert "was not found" in self.dry_run(stub_path, tmp_path, "--python", "nonesuch").stderr
        result = self.dry_run(stub_path, tmp_path, "--python", "python3")
        assert result.returncode != 0 and "is not Python 3.11 or newer" in result.stderr


class TestSetupScript:
    def test_an_unknown_option_is_refused(self):
        result = run(SETUP, "--bogus")
        assert result.returncode == 2 and "Usage" in result.stderr

    def test_it_still_creates_the_database_so_updates_migrate_it(self):
        assert "-m app initdb" in SETUP.read_text()


class TestInstallScript:
    @pytest.fixture
    def render(self, tmp_path):
        root = tmp_path / "dash"
        (root / "config").mkdir(parents=True)
        shutil.copytree(REPO_ROOT / "deploy", root / "deploy")
        (root / "app").symlink_to(REPO_ROOT / "app")
        (root / ".venv").symlink_to(Path(sys.prefix))

        def run_install(*args, env=None):
            out = root / "out"
            result = subprocess.run(
                [str(root / "deploy" / "install.sh"), *args, "--render-only", str(out)], capture_output=True, text=True,
                env={**os.environ, "HOME": str(root), "JABS_UNIT_DIR": str(root / "no-units"), **(env or {})}, check=False)
            return result, out

        run_install.root = root
        return run_install

    def installed_unit(self, render, text):
        units = render.root / "installed-units"
        units.mkdir()
        (units / "jabs-dashboard.service").write_text(text)
        return {"JABS_UNIT_DIR": str(units)}

    def test_the_units_are_rendered_for_the_chosen_user_and_name(self, render):
        result, out = render("--user", "jim", "--name", "dash-test")
        assert result.returncode == 0, result.stderr
        web = (out / "dash-test.service").read_text()
        assert "User=jim" in web and "NoNewPrivileges=yes" in web and "ProtectSystem=strict" in web and "SystemCallFilter=@system-service" in web and f"ReadWritePaths={render.root}/data" in web and f"ExecStart={render.root}/.venv/bin/python -m app web" in web and "@system-service" in web and "@APP" not in web and "@USER@" not in web
        tick = (out / "dash-test-tick.service").read_text()
        assert "-m app tick" in tick and "Type=oneshot" in tick and "NoNewPrivileges=yes" in tick and "@USER@" not in tick
        timer = (out / "dash-test-tick.timer").read_text()
        assert "Unit=" not in timer or "dash-test-tick.service" in timer

    def test_the_default_name_is_jabs_dashboard(self, render):
        result, out = render("--user", "jim")
        assert result.returncode == 0, result.stderr
        assert (out / "jabs-dashboard.service").exists() and (out / "jabs-dashboard-tick.timer").exists()

    def test_the_default_user_is_the_dedicated_account(self, render):
        result, out = render()
        assert result.returncode == 0, result.stderr
        assert "User=jabs-dashboard\n" in (out / "jabs-dashboard.service").read_text()

    def test_a_rerun_keeps_the_installed_user(self, render):
        env = self.installed_unit(render, "[Service]\nUser=svc\n")
        result, out = render(env=env)
        assert "User=svc" in (out / "jabs-dashboard.service").read_text()
        assert "Keeping user svc" in result.stdout
        result, out = render("--user", "other", env=env)
        assert "User=other" in (out / "jabs-dashboard.service").read_text()

    def test_the_service_never_runs_as_root(self, render):
        result, _ = render("--user", "root")
        assert result.returncode != 0 and "root" in result.stderr

    @pytest.mark.parametrize("args", [["--name", "Bad_Name"], ["--user", "Bad User"]])
    def test_bad_values_are_rejected(self, render, args):
        result, _ = render(*args)
        assert result.returncode != 0 and "error:" in result.stderr

    def test_the_command_is_rendered_and_runs_the_app_as_root(self, render):
        result, out = render("--user", "jim")
        assert result.returncode == 0, result.stderr
        command = (out / "jabs-dashboard.command").read_text()
        assert f"# JABS wrapper for {render.root} (" in command and not any(t in command for t in ("@APP_DIR@",))
        (render.root / ".venv").unlink()
        (render.root / ".venv" / "bin").mkdir(parents=True)
        fake = render.root / ".venv" / "bin" / "python"
        fake.write_text('#!/bin/sh\necho "cwd=$PWD args=$*"\n')
        fake.chmod(0o755)
        path = out / "jabs-dashboard.command"
        path.chmod(0o755)
        bin_dir = render.root / "fakebin"
        bin_dir.mkdir()
        fake_id = bin_dir / "id"
        fake_id.write_text("#!/bin/sh\necho 0\n")
        fake_id.chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
        plain = subprocess.run([str(path)], capture_output=True, text=True, check=False, env=env)
        with_args = subprocess.run([str(path), "agent", "list"], capture_output=True, text=True, check=False, env=env)
        assert plain.stdout.strip() == f"cwd={render.root} args=-m app admin"
        assert with_args.stdout.strip() == f"cwd={render.root} args=-m app agent list"
        fake_id.write_text("#!/bin/sh\necho 1000\n")
        sudo = bin_dir / "sudo"
        sudo.write_text('#!/bin/sh\necho "sudo $*"\n')
        sudo.chmod(0o755)
        again = subprocess.run([str(path), "agent", "list"], capture_output=True, text=True, check=False, env=env)
        assert again.stdout.strip() == f"sudo -- {path} agent list"

    def test_wrapper_only_needs_root_and_excludes_no_wrapper(self, render):
        script = str(render.root / "deploy" / "install.sh")
        result = subprocess.run([script, "--wrapper-only", "--no-wrapper"], capture_output=True, text=True, check=False)
        assert result.returncode != 0 and "contradict" in result.stderr
        if os.geteuid() != 0:
            result = subprocess.run([script, "--wrapper-only"], capture_output=True, text=True, check=False)
            assert result.returncode != 0 and "run with sudo" in result.stderr

    def test_the_unit_files_pass_systemd_analyze(self, render):
        if shutil.which("systemd-analyze") is None:
            pytest.skip("systemd-analyze is not installed")
        result, out = render("--user", "jim")
        verify = subprocess.run(["systemd-analyze", "verify", str(out / "jabs-dashboard.service"),
                                 str(out / "jabs-dashboard-tick.service"), str(out / "jabs-dashboard-tick.timer")],
                                capture_output=True, text=True, check=False)
        assert "error" not in verify.stderr.lower().replace("no such file", ""), verify.stderr


class TestInstallGuard:
    def test_units_of_another_install_are_not_overwritten(self, tmp_path):
        (tmp_path / "jabs-dashboard.service").write_text("[Service]\nWorkingDirectory=/opt/other\n", encoding="utf-8")
        result = run(REPO_ROOT / "deploy" / "install.sh", "--name", "jabs-dashboard", "--user", "nobody",
                     env={**os.environ, "JABS_UNIT_DIR": str(tmp_path)})
        assert result.returncode != 0 and "belongs to the install in /opt/other" in result.stderr
