# Email alerts

Set `email.smtp_server` and `email.to_addrs` in `config.yaml` and the login in `.env`, then send a test (console: Diagnostics, or `jabs-dashboard testmail`). Port 465 uses implicit TLS; otherwise `use_tls` selects STARTTLS; without credentials mail is sent unauthenticated (a LAN relay).

- **Offline alert** when an agent is logged `down`, repeated per `max_alerts` and `repeat_interval_minutes`, with a recovery mail after the first contact. `offline_alerts: false` on an agent in `agents.yaml` opts out.
- **Digest** on the cron `email.digest.schedule`: finished runs, failed and stopped runs with their errors, agent outages and, unless `updates.in_digest` is `false`, the components that are [out of date](update-notices.md). Skipped when nothing happened.
