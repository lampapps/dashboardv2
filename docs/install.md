# Installing the dashboard

The dashboard is installed from its git repository and always sits at a release tag (`vMAJOR.MINOR.PATCH`), which is what [updating](updating.md) follows. Other JABS components can share the machine: each one has its own directory, virtual environment, units and command, all named after it, and they share nothing.

## Quick install

On a Debian or Ubuntu host (any systemd Linux works; the script only installs packages with `apt`), download the script, read it, and run it as root:

```bash
curl -fsSLO https://raw.githubusercontent.com/lampapps/jabs_dashboard/main/deploy/bootstrap.sh
less bootstrap.sh
sudo bash bootstrap.sh
```

It asks before it installs anything. It:

1. installs the missing prerequisites (`git`, `python3-venv`) with `apt-get`, after a confirmation. It uses the first Python 3.11 or newer it finds (`python3`, then `python3.14` down to `python3.11`), so a newer interpreter that is installed but not the default is fine; the venv package is then the matching one (`python3.11-venv`);
2. creates the system account `jabs-dashboard` if it does not exist: `useradd --system --no-create-home --shell /usr/sbin/nologin`, so no login, no password and not in `sudo`. The web service and the periodic tasks run as it;
3. clones the newest release into `/opt/jabs-dashboard`, owned by root: the service can read its own code but never change it;
4. runs `./setup.sh` as root (virtual environment, dependencies, example config files, empty database) and then hands the files out: `config.yaml`, `agents.yaml` and `.env` are `root:jabs-dashboard` mode 0640 and `data/` belongs to `jabs-dashboard`;
5. installs the command `/usr/local/bin/jabs-dashboard`.

It does not start the web service unless you add `--install-units`. Running it again is safe: an existing clone is left alone (use [`update`](updating.md)).

| Option | Meaning |
| --- | --- |
| `--user NAME` | Service account to create and run the web service as (default `jabs-dashboard`) |
| `--dir DIR` | Install directory (default `/opt/jabs-dashboard`) |
| `--name NAME` | Name of the command and the units (default `jabs-dashboard`); use it with `--dir` for a second install |
| `--ref TAG` | Install this tag or branch instead of the newest release |
| `--yes` | Do not ask before installing packages |
| `--python CMD` | Create the virtual environment with this interpreter (a name on `PATH` or a path) instead of the one found automatically |
| `--no-deps` | Do not check or install prerequisites |
| `--install-units` | Also run `deploy/install.sh` (see [below](#what-deployinstallsh-does)) |
| `--dry-run` | Print every step and change nothing |

Then configure it. Run the command from any administrator account; it re-runs itself as root through `sudo` (the console edits root-owned config and controls the units):

```bash
jabs-dashboard
```

With arguments it runs a command instead of the console: `jabs-dashboard agent list`, `jabs-dashboard update --check`.

## Configure and start

The [admin console](admin-console.md) page lists every tab.

1. **Configure** (tab `2` Config). Select `config.yaml` and press `e` to edit it in your system editor: set the timezone, the drives you want charted and, if you want mail, the SMTP server and recipients. Do the same for `.env` (SMTP login, AWS keys). The files document themselves, so leave what you do not need. The console checks each file when you close the editor and offers to revert a mistake.

2. **Register your agents** (tab `1` Agents): press `a`, enter a name and the machine it runs on. The API key is shown once, with the two lines to put in that agent's `.env`:

   ```text
   JABS_DASHBOARD_URL=http://<this host>:5002
   JABS_AGENT_KEY=<the key>
   ```

3. **Install the services** (tab `5` Service): press `i`. Or, from a terminal:

   ```bash
   sudo /opt/jabs-dashboard/deploy/install.sh
   ```

   This runs a config check and then installs and starts a web service (gunicorn) and a timer that runs the periodic tasks every 5 minutes.

4. **Check it.** The service listens on `127.0.0.1:5002` by default, so open `http://localhost:5002/` and `/healthz` on the host itself. To reach it from other machines (and for agents) see [Reaching the dashboard](#reaching-the-dashboard). In the console, tab `5` Service shows the units and follows their journal, and tab `1` shows each agent's last contact once it reports.

To try the dashboard before installing services, run `jabs-dashboard web --dev` (<http://localhost:5002/>).

## Manual install

The same without the script, as root:

```bash
git clone --branch vX.Y.Z https://github.com/lampapps/jabs_dashboard.git /opt/jabs-dashboard   # a release tag from the Tags page
cd /opt/jabs-dashboard
./setup.sh
deploy/install.sh --wrapper-only          # the jabs-dashboard command
```

`setup.sh` creates the virtual environment, installs the dependencies, copies the example `config/config.yaml`, `config/agents.yaml` and `.env` (never overwriting existing files), and creates the empty database. It runs as root (the code tree and the config are root's) and ends by giving `data/` to the service account. If `python3` is older than 3.11, choose another interpreter: `PYTHON=python3.11 ./setup.sh` (needs `python3.11-venv`); `bootstrap.sh` does this for you. Once `.venv` exists its interpreter is kept, so [updates](updating.md) do not need `PYTHON`.

## What `deploy/install.sh` does

It installs the web service (`jabs-dashboard.service`) and the periodic tasks (`jabs-dashboard-tick.service` and `.timer`), runs the config check as the service account, starts them, and installs the `jabs-dashboard` command in `/usr/local/bin`. Running it again keeps the user of the installed units unless you pass a new one, so it is safe to run without options. It also runs the permission fix (config files `root:jabs-dashboard` 0640, `data/` owned by the service account).

The command is a small root-owned script that opens the admin console, or runs `python -m app ARGS`, always as root (it re-runs itself through `sudo` when you are not). The script never overwrites a file of that name that does not belong to this install.

| Option | Meaning |
| --- | --- |
| `--user NAME` | Run the services as this account (default: the installed unit's user, else `jabs-dashboard`). `root` is refused. |
| `--name UNIT` | Unit and command name (default `jabs-dashboard`). |
| `--no-start` | Install and enable the units without starting them. |
| `--bin-dir DIR` | Where the command goes (default `/usr/local/bin`). |
| `--no-wrapper` | Do not install the command. |
| `--wrapper-only` | Install only the command (the bootstrap script does this before the config exists). |
| `--render-only DIR` | Write the unit files and the command into DIR and change nothing on the system. |

```bash
systemctl status jabs-dashboard jabs-dashboard-tick.timer
journalctl -u jabs-dashboard -f            # web
journalctl -u jabs-dashboard-tick          # periodic tasks
sudo systemctl restart jabs-dashboard      # after editing config.yaml or .env
```

Logs go to the journal; there are no log files.

The units are hardened: `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict` (the whole file system is read-only to the service except `ReadWritePaths=<install>/data`), `ProtectHome=yes` (so keep the install, and any drive you chart, outside `/home`), `ProtectKernelTunables`, `ProtectKernelModules`, `ProtectControlGroups`, `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, `RestrictNamespaces`, `LockPersonality`, `SystemCallFilter=@system-service` and an empty `CapabilityBoundingSet`.

## Reaching the dashboard

`server.host` in `config.yaml` is `127.0.0.1` by default: only the machine itself can connect. Put a reverse proxy in front of it for TLS and for other machines, for example Caddy (`/etc/caddy/Caddyfile`):

```text
jabs.example.lan {
    reverse_proxy 127.0.0.1:5002
}
```

Agents then use `JABS_DASHBOARD_URL=https://jabs.example.lan`. Behind a proxy the dashboard sees the proxy's address as every client, so an agent's `allowed_ip` can never match. List the proxy under `server.trusted_proxies` in `config.yaml` (for example `["127.0.0.1"]`, or the proxy's LAN address when it runs on another machine) and restart: the dashboard then takes the client address from the `X-Forwarded-For` header that Caddy sets, but only on connections from a listed proxy. If a router rewrites the source address before it reaches the proxy, the real address is lost and `allowed_ip` should stay empty. Set `host: "0.0.0.0"` only on a trusted LAN where plain HTTP is acceptable: agents send their API key in a header, so anyone on the path can read it. The UI has no login, so also keep the port off the internet. The dashboard sends a Content-Security-Policy (`default-src 'self'`; images also from the hosts of your configured badge URLs), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.
