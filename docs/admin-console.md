# Admin console

`jabs-dashboard` (no arguments) opens a full-screen console for the person administering the dashboard: everything the command line does, and nothing the web UI already shows. Switch tabs with `1` to `6` or the mouse; the footer lists the keys for the current tab; `r` refreshes and `q` quits.

| Tab | What you can do |
| --- | --- |
| 1 Agents | See settings, last contact, reported version and whether an update is available. Add, edit, rename, enable or disable, issue a new key, remove. A new key is shown once, with the lines for the agent's `.env` |
| 2 Files | Check `config.yaml`, `agents.yaml` and `.env` (valid, safe permissions). **Edit** opens the file in your system editor (`$VISUAL`, `$EDITOR`, else the system default such as nano) and validates it afterwards: edit again, revert or keep. Offers a service restart after `config.yaml` or `.env` changes |
| 3 Database | Version, size and row counts. Back up, restore, check integrity, vacuum, migrate, reset, purge storage samples, and delete runs for an agent or job, or mark individual runs (Space) and delete just those. Runs are listed with time, status, target, size, id and message |
| 4 Diagnostics | Run the tick now, send a test mail, preview and send the digest, preview and test-send an offline alert (marked `[TEST]`, changes no state), find which agent an API key belongs to, view internal state, look up the newest releases (`u`), run the development server |
| 5 Service | State of the web service, tick service and timer; start, stop, restart, install or reinstall the units (`i`) and update to the newest release (`v`), all through `sudo`; the journal of the selected unit follows it. Pick a range (1 hour to 30 days, 24 hours by default; `o` widens it) and a minimum priority, filter with `/` (case-insensitive text or a regular expression, applied at once to the loaded lines) and press `f` to pause or resume following (scrolling up pauses, End resumes). Lines are not wrapped; scroll sideways for long ones. Errors are red, warnings yellow, successes green; colour codes a program prints are kept |
| 6 Docs | Read the install's Markdown files (the README, these pages, AGENTS and so on). Links between documents work and `b` goes back; web links are shown but never opened |

The header shows the version and the host name, so several consoles open at once are easy to tell apart; the Files tab repeats them. Run it as the user that owns the install. It refuses to start as root when the install belongs to someone else, because root-owned files would stop the dashboard writing its own database. Units are found by their working directory; if that fails, pass `--unit NAME`. Administrative changes are recorded in the journal as `jabs-admin` (never keys or passwords). It needs the `textual` package, installed by `./setup.sh`.

Install and update run in the terminal, not in a window, so `sudo` can ask for your password.
