"""Updating this install from its git repository. Releases are tags named vMAJOR.MINOR.PATCH; an install always
sits at one of them (a detached HEAD), so an update never moves a branch. The database is backed up first and put
back if the update fails, because a migration only moves forward."""

import logging
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from . import db, maintenance, settings

logger = logging.getLogger(__name__)

CODE_DIR = Path(__file__).resolve().parent.parent
VERSION_PATTERN = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
GIT_TIMEOUT_S = 120
SETUP_TIMEOUT_S = 1800


class UpdateError(Exception):
    """Something prevents or failed an update; the message says what to do."""


def parse_version(text: str) -> Optional[tuple]:
    """(major, minor, patch) of '0.8.0' or 'v0.8.0', else None."""
    match = VERSION_PATTERN.match(text or "")
    return tuple(int(part) for part in match.groups()) if match else None


def git_env() -> dict:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # a credential prompt would hang the tick


def _git(*args: str, timeout: int = GIT_TIMEOUT_S) -> str:
    try:
        result = subprocess.run(["git", "-C", str(CODE_DIR), *args], capture_output=True, text=True,
                                timeout=timeout, check=False, env=git_env())
    except FileNotFoundError as exc:
        raise UpdateError("git is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError(f"git {args[0]} timed out") from exc
    except OSError as exc:
        raise UpdateError(f"git {args[0]} could not run: {exc}") from exc
    if result.returncode != 0:
        raise UpdateError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


def _git_or_empty(*args: str) -> str:
    try:
        return _git(*args)
    except UpdateError:
        return ""


def tags_from_listing(listing: str) -> list:
    """The release tags in `git ls-remote --tags --refs` output, oldest first (only exact vMAJOR.MINOR.PATCH)."""
    names = [line.rpartition("refs/tags/")[2] for line in listing.splitlines()]
    return sorted((name for name in names if name.startswith("v") and parse_version(name)), key=parse_version)


def release_tags(timeout: int = GIT_TIMEOUT_S) -> list:
    return tags_from_listing(_git("ls-remote", "--tags", "--refs", "origin", "v*", timeout=timeout))


def latest_tag(timeout: int = GIT_TIMEOUT_S) -> str:
    tags = release_tags(timeout)
    if not tags:
        raise UpdateError("the repository has no release tags (vMAJOR.MINOR.PATCH)")
    return tags[-1]


def describe() -> dict:
    """{version, commit, tag, branch, dirty} of this install."""
    if not (CODE_DIR / ".git").exists():
        raise UpdateError(f"{CODE_DIR} is not a git clone, so it cannot update itself")
    return {
        "version": settings.VERSION,
        "commit": _git("rev-parse", "HEAD"),
        "tag": _git_or_empty("describe", "--tags", "--exact-match"),
        "branch": _git_or_empty("symbolic-ref", "-q", "--short", "HEAD"),
        "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
    }


def check(timeout: int = GIT_TIMEOUT_S) -> dict:
    """describe() plus {latest, available}; asks origin, so it needs the network."""
    here = describe()
    latest = latest_tag(timeout)
    current, newest = parse_version(here["version"]), parse_version(latest)
    here["latest"] = latest
    here["available"] = bool(newest and (current is None or newest > current))
    return here


def deploy_changed(old: str, new: str = "HEAD") -> bool:
    """True when files under deploy/ differ between two commits, so the systemd units and command need reinstalling."""
    return bool(_git("diff", "--name-only", old, new, "--", "deploy"))


def _refresh(say: Callable[[str], None]) -> None:
    """Dependencies, missing config files, the database migrations and the config check, by the first install's script."""
    say("Refreshing the virtual environment, migrating the database and checking the configuration ...")
    try:
        result = subprocess.run([str(CODE_DIR / "setup.sh"), "--quiet"], cwd=CODE_DIR, capture_output=True,
                                text=True, timeout=SETUP_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise UpdateError(f"setup.sh could not run: {exc}") from exc
    if result.returncode != 0:
        tail = "\n".join(((result.stderr or "") + (result.stdout or "")).strip().splitlines()[-15:])
        raise UpdateError(f"setup.sh failed:\n{tail}")


def _backup_database(say: Callable[[str], None]) -> Optional[Path]:
    if not settings.DB_PATH.exists():
        return None
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    path = settings.BACKUP_DIR / f"pre-update-{stamp}.sqlite"
    extra = 1
    while path.exists():  # two updates within one second
        extra += 1
        path = settings.BACKUP_DIR / f"pre-update-{stamp}-{extra}.sqlite"
    try:
        db.backup(path)
    except db.DbError as exc:
        raise UpdateError(f"could not back up the database first: {exc}") from exc
    say(f"Database backed up to {path}")
    return path


def apply(target: Optional[str] = None, force: bool = False, say: Callable[[str], None] = print) -> Optional[str]:
    """Move to `target` (default: the newest release). Returns the previous commit, or None when already there.
    A failure after the checkout goes back to the previous commit and database before raising."""
    here = describe()
    if here["dirty"]:
        raise UpdateError("tracked files have local changes (see `git status`); commit, revert or stash them first")
    if here["branch"] and not force:
        raise UpdateError(f"this clone is on branch '{here['branch']}', which looks like a development copy; "
                          "installs follow release tags. Use --force to switch it to a release anyway")
    say("Fetching releases ...")
    _git("fetch", "--tags", "--force", "--quiet", "origin")
    tag = target or latest_tag()
    if not tag.startswith("v") or not parse_version(tag):
        raise UpdateError(f"'{tag}' is not a release tag (vMAJOR.MINOR.PATCH)")
    try:
        new = _git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    except UpdateError as exc:
        raise UpdateError(f"release {tag} does not exist") from exc
    old = here["commit"]
    if new == old:
        say(f"Already at {tag}.")
        return None
    log = _git_or_empty("log", "--oneline", f"{old}..{new}")
    say(f"Updating {settings.VERSION} -> {tag}" + (":" if log else " (older than the installed version)"))
    if log:
        say(log)
    saved = _backup_database(say)
    _git("checkout", "--detach", "--quiet", new)
    try:
        _refresh(say)
    except UpdateError as exc:
        say(f"Update failed, going back to {old[:8]}: {exc}")
        _git("checkout", "--detach", "--quiet", old)
        if saved is not None:
            try:
                maintenance.restore(saved)
                say("The database was put back as it was before the update.")
            except db.DbError as again:
                say(f"warning: could not restore the database from {saved}: {again}")
        try:
            _refresh(say)
        except UpdateError as again:
            say(f"warning: could not refresh the previous version either: {again}")
        raise UpdateError("the update was undone; nothing changed") from exc
    say(f"Now at {tag}.")
    return old
