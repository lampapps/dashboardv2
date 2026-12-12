# JABS Dashboard v2

Read-only web UI plus the agent ingest API, for a home lab LAN. Version 1.0.0 is the first stable API; the components are this dashboard, `jabs-agent` (backups, replaces the old snapshot and sync agents) and `dns_backup_agent`.

## Rules specific to v2

- The UI never changes state and has no login. The only writes are agent ingest (API key in `X-API-Key`). All configuration is YAML (`config/config.yaml`, `config/agents.yaml`) plus `.env` for secrets; do not add UI settings or admin endpoints.
- Agent API contract (`docs/AGENTS_API_GUIDE.md`, the reference for every agent client): `POST /api/v2/heartbeat`, `/api/v2/events`, `/api/v2/purge`, `/api/v2/jobs`, `/api/v2/storage` and `GET /api/heartbeat`. There is no backward compatibility with the old `/api/monitoring/*` endpoints. Identity is by ids that never change: the agent's `id` (a UUID in `agents.yaml`, never hand-edited; `agent add` writes it, `agent adopt` fills a missing one), the agent-generated `job_id` and, within a job, `target_id`. Names (`agent.name`, `job_name`, `target_label`) are display text: a changed name renames the stored row and history stays. Never key, join or link anything by a name. Changing an endpoint breaks agents that may not be under development, so consider all of them (and bump MINOR only for additive changes). `run_id` is required on every event; the ingest caps (500 purge ids, 500 jobs per agent, 500 targets per job, 2000 events per run) and the timestamp rules are part of the contract.
- Agent API keys are stored only as SHA-256 hashes in `agents.yaml`; never log or return a key or hash.
- The web service and the tick run as the unprivileged account `jabs-dashboard` (no login shell, no password, not in `sudo`). The code tree is root-owned and read-only to it; `config.yaml`, `agents.yaml` and `.env` are `root:jabs-dashboard` mode 0640; `data/` belongs to the service account. The admin console and every CLI command that writes run as root (`sudo jabs-dashboard`), so each of them ends with `perms.fix_permissions()` (a no-op unless root) to give files back. Do not add `sudo` prefixes: a service action without root raises `service.NotRoot` ("run the console with sudo"). The units are hardened (`ProtectSystem=strict`, `ReadWritePaths=data/`, `NoNewPrivileges`, ...); anything new the service must write has to live under `data/`.
- The server listens on `127.0.0.1` by default; every response carries a Content-Security-Policy and the usual security headers (`app/web/__init__.py`). Keep templates free of inline script and style.
- Treat agent-supplied text (messages, log lines, labels) as untrusted: render with `textContent`, cap sizes.

## Stack and layout

- Python 3.11+, Flask (`create_app()`), gunicorn (gthread), SQLite in WAL mode, pydantic for config and request payloads only. DB rows are plain dicts / `sqlite3.Row`; no ORM.
- Frontend: hand-written CSS variables and vanilla JS, Chart.js only (vendored, works offline). No Bootstrap, jQuery or build step.
- `app/__main__.py` is the management CLI (`python -m app <command>`); prefer adding a subcommand over a shell script.
- `app/admin/` is the Textual admin console (`python -m app admin`). The console and the CLI need not offer the same functions: a CLI subcommand does not have to be doable there, and console-only features need no CLI equivalent. Keep logic in `app/maintenance.py`, `app/config.py` etc. so the CLI and console share it; the console only adds dialogs. Textual is imported lazily so `web` and `tick` never load it.
- `app/db.py`: one `SCHEMA` (version 1) tracked by `PRAGMA user_version`; a database newer than the code is refused. Before a 1.x release that has to keep data across versions, migrations and backward compatibility are not required: change the schema and the API freely.
- `app/tick.py`: periodic tasks, run every 5 minutes by a systemd timer; each task does its own due-check and keeps its state in the `meta` table.
- Email: `app/mailer.py` (SMTP send, templates in `app/mail_templates/`, `.txt` + `.html` pair per message) and `app/notify.py` (offline alerts and recovery from the logged `down`/`up` status, digest by cron schedule). Both run as tick tasks; `python -m app testmail` checks the settings.
- Systemd units are templates in `deploy/`, rendered by `deploy/install.sh`.
- Install and update: `deploy/bootstrap.sh` (identity block at the top), `deploy/install.sh`, `deploy/command.sh` and `app/update.py` are named after the component (`NAME`, default `jabs-dashboard`, directory `/opt/jabs-dashboard`); keep them idempotent and share nothing with another component. `update` runs as root in the root-owned tree and only moves between release tags (fetched without `--force`; a tag whose commit differs from the one seen before is refused, `data/seen_tags.json`), refuses tracked changes or a branch (without `--force`), runs `setup.sh`, then `fix_permissions()`, and puts the code back when `setup.sh` fails. It stops the services around the change and starts them again even on failure. There is no database backup step (`python -m app backup` and `restore` remain). The web UI never installs or changes anything.
- Release notices: `app/releases.py` looks the newest `vMAJOR.MINOR.PATCH` tag of the dashboard and each agent repository up with `git ls-remote` (https only) from a daily tick task, stores them in the `releases` table and compares them with the reported `version`; agents map by `agent_type`. It never installs anything and adds no endpoint or ingest field. Built-in repositories are in `releases.BUILTIN`; `updates.repos` in `config.yaml` overrides or adds. The built-ins are `dashboard`, `agent` (JABS agent, type `Backup`) and `dns` (DNS Backup).
- Stale runs: a tick task marks runs still `running` with no update for `runs.stale_minutes` (default 360) as failed.

## Conventions

- PEP8, `snake_case` / `PascalCase` / `UPPER_SNAKE_CASE`, type hints on signatures using `Optional[...]`.
- Narrow exceptions only; a broad `except Exception` needs `# pylint: disable=broad-except` and a reason. No `sys.exit()` outside `__main__`.
- Logging goes to stderr (journald); do not add log files. Level is DEBUG when `ENV_MODE=development`.
- Do not add dependencies without asking. Secrets only via `.env`.
- The app's version is the `MAJOR.MINOR.PATCH` in the root `VERSION` file (read by `settings.py`); never write it anywhere else. Every JABS component follows this.

## Testing

- pytest (`requirements-dev.txt`). `tests/unit` is fast and isolated (use the `home` fixture; `tests/seed.py` writes agents, jobs, targets and runs straight into a test database). `tests/contract` is a black-box agent-API suite that starts the real app on a throwaway home and talks to it over HTTP.
- `tests/js` holds Node's built-in `node --test` tests for the pure helpers in `static/js/ui.js` (pytest runs them when `node` is installed). Keep DOM-free logic in `ui.js` so it stays testable.
- Add or update tests with every non-trivial change; run `.venv/bin/python -m pytest -q` before finishing.
- An autouse fixture in `tests/unit/conftest.py` keeps the release look-up offline and points `update.CODE_DIR` at a non-git temp directory; tests of `newest_tag` use the saved original, and install tests set `JABS_UNIT_DIR` so they never see the host's units.

## JABS-wide conventions

These apply to every JABS component: this dashboard, `jabs-agent` (repository `jabs-agent`, one Python agent that replaces `snapshot_agent` and the local and NAS sync agents) and `dns_backup_agent`. Each is its own repository next to this one, with its own README.md, LICENSE.md, `.gitignore` and `.env` (if needed). Agents that have no AGENTS.md of their own point here. The sections above are specific to the dashboard.

- **Purpose.** A home-lab LAN: unattended agents (backups, syncs, imaging) report to this dashboard, which shows them and emails a digest and offline alerts. Personal use, in active development. Before a 1.x release that has to keep data across versions, no migrations or backward compatibility are required.
- **API.** Agents talk to the dashboard only through [docs/AGENTS_API_GUIDE.md](docs/AGENTS_API_GUIDE.md); read it before writing or changing any client. Changing an endpoint can break agents that are not under development at the moment, so consider all of them first.
- **Dashboard is optional for agents.** An agent works without it; a dashboard or email failure is logged and never changes a job's result.
- **Runtime user.** The dashboard's web service and tick run as the dedicated system account `jabs-dashboard` (no login, no password, not in `sudo`). Agents (`jabs-agent`, `dns_backup_agent`) run as root from systemd timers, because they read other users' data, and their code tree is root-owned. Admin consoles run as root (`sudo NAME`); do not design around a shared sudo-enabled account.
- **Admin console scope.** The console must keep everything it can do, including manual runs for any user's data (the console is root and starts the agent's run unit directly). It does not need a command-line equivalent for every function, and a command-line subcommand does not have to be doable in it.
- **Secrets and config.** Secrets only in the component's own `.env`, never hardcoded. Non-secret settings (jobs, schedules, paths) in YAML under `config/` with an example template checked in beside the real file.
- **Version.** One `VERSION` file at the root of each component holds `MAJOR.MINOR.PATCH`; nothing else declares it. Every commit bumps it (PATCH for fixes, docs and tests; MINOR for a backward-compatible feature; MAJOR for a breaking change) and its message starts with the new number: `0.1.2 - <message>`.
- **Install and update.** Agents are installed by their `deploy/bootstrap.sh` (as root, safe to re-run: the service account where the component has one, prerequisites, a clone under `/opt/NAME` at the newest release tag, `setup.sh`, the `/usr/local/bin/NAME` command) and then by `deploy/install.sh` (systemd units). Everything an install owns is named after the agent or its directory (directory, venv, units, command), so components on one host share nothing. A release is a git tag `vMAJOR.MINOR.PATCH` equal to `VERSION`; installs sit at a tag and `update` only moves between tags, never unattended. Files a user edits are untracked, with an `*.example.*` beside them.
- **Compatibility.** The dashboard's MAJOR number is the API version: a MAJOR change may break agents, MINOR only adds (endpoints, optional fields, opt-in features), PATCH fixes. Each agent's README lists the dashboard it works with under Requirements; see "Versioning and compatibility" in [docs/AGENTS_API_GUIDE.md](docs/AGENTS_API_GUIDE.md).
- **Python agents.** PEP8, type hints on signatures, plain dicts for config and rows (no ORM or dataclasses for them), narrow `except` clauses, no new dependencies without asking. Reuse each component's own logger setup; never `print()` for anything but one-off CLI output.
- **Bash agents** (`dns_backup_agent`): `set -uo pipefail`, report to the dashboard and send email through their `jabs_client.py` and `emailer.py` (stdlib Python), and wrap those calls so a failure cannot abort the job.
- **Launcher scripts.** Components that have one (for example `jabs-agent`'s launcher) implement `setup`, `logs`, `reset` and `help`; `help` prints copy-paste commands built from the real paths of the current host. Use that script's prompts, colors and help layout as the style guide.
- **Tests.** `jabs-agent` and this dashboard use pytest; `dns_backup_agent` uses stdlib `unittest` (`python3 -m unittest discover -s tests`). Add or update tests with every non-trivial change.

### README layout

Every component's README.md uses the same H2 headings in this order (loosely following the Standard Readme spec). Omit a section that does not apply; do not rename it. Component-specific topics go under `Usage` or `How it works` as H3. A component whose README grows too long may move those sections into `docs/*.md` (one file per topic, named after the heading) and keep README.md to the description, `Requirements`, `Install` as a quick start, a `Documentation` table linking to `docs/`, `Development` and `License`; `jabs-agent` does this.

1. `# Name`, then a one-paragraph description and short bullets (standalone or not, scheduling, no GUI, etc.). No heading for this part.
2. `## Requirements`
3. `## Install`: copy-paste steps; scheduling/service install as an H3.
4. `## Configuration`: `.env` keys and config files.
5. `## Usage`: commands, scheduling, admin console, restore (H3s).
6. `## How it works`: design, file layout, integrity checks.
7. `## Dashboard integration (optional)` for agents; `## Agent API` for the dashboard.
8. `## Email alerts`
9. `## Logs and troubleshooting`
10. `## Security`
11. `## Development`: tests and a link to AGENTS.md.
12. `## License`

Fenced blocks need a language, tables use `| --- |` separators, and the README must pass markdownlint with this repo's `.markdownlint.json` (`MD013` off, `MD024` siblings only).
