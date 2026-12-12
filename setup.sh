#!/usr/bin/env bash
# First-time setup: venv, dependencies, config files from the examples, empty database.
# Safe to re-run; never overwrites existing files. On a production install run it as root; it then hands
# data/ to the service account and the config files to root:service (mode 0640).
# Usage: ./setup.sh [--dev] [--quiet]   (--dev also installs the test dependencies; --quiet skips the next-steps text)
#        PYTHON=python3.11 ./setup.sh   (use another interpreter than python3 to create the venv)
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
DEV=0
QUIET=0
for arg in "$@"; do
    case "$arg" in
        --dev) DEV=1 ;;
        --quiet) QUIET=1 ;;
        *) echo "Usage: ./setup.sh [--dev] [--quiet]" >&2; exit 2 ;;
    esac
done

die() { echo "error: $*" >&2; exit 1; }

# A production install is root's (the service account only reads it and writes data/); the venv must stay readable
# by that account. fix_permissions below puts the config and data/ in order.
umask 022

if [[ -x .venv/bin/python ]]; then
    # The venv pins its interpreter, so an update works even when python3 is older than the one it was built with.
    .venv/bin/python -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
        || die "the virtual environment uses $(.venv/bin/python --version 2>&1), but Python 3.11 or newer is required; remove .venv and run again with PYTHON=python3.11 ./setup.sh"
else
    PYTHON=${PYTHON:-python3}
    command -v "$PYTHON" >/dev/null 2>&1 || die "$PYTHON was not found"
    "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
        || die "Python 3.11 or newer is required (found $("$PYTHON" --version 2>&1); set PYTHON=python3.11 to choose another)"
    "$PYTHON" -c 'import ensurepip, venv' 2>/dev/null \
        || die "the venv module is missing for $PYTHON (sudo apt install $(basename "$PYTHON")-venv)"
    "$PYTHON" -m venv .venv
fi
.venv/bin/pip install --quiet -r requirements.txt
if ((DEV)); then
    .venv/bin/pip install --quiet -r requirements-dev.txt
fi

copy_if_missing() {  # copy_if_missing SRC DEST
    if [[ ! -e $2 ]]; then
        cp "$1" "$2"
        echo "created $2 from $1"
    fi
}
copy_if_missing config/config.example.yaml config/config.yaml
copy_if_missing config/agents.example.yaml config/agents.yaml
copy_if_missing .env.example .env
if [[ $EUID -ne 0 ]]; then chmod 600 .env; fi   # as root, fix_permissions makes it root:service 0640

mkdir -p data
.venv/bin/python -m app config
.venv/bin/python -m app initdb
.venv/bin/python -c 'from app import perms; perms.fix_permissions()'

((QUIET)) && exit 0
cat <<EOF

Next steps:
  1. Open admin console - .venv/bin/python -m app admin
  2. Edit config/config.yaml (timezone, drives, badges) and .env (secrets).
  3. Register an agent
  4. Try it:              .venv/bin/python -m app web --dev
  5. Install services:    sudo deploy/install.sh
EOF
