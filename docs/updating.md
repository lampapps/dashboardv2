# Updating

An install follows release tags. Updates are never installed on their own, and the web UI cannot install anything: once a day the tick looks for newer tags (see [Update notices](update-notices.md)) and the Service tab and the Overview mention it. You decide when to install it:

```bash
jabs-dashboard update --check      # what is installed, what is the latest release
jabs-dashboard update              # asks, then installs the newest release
```

or press `v` (Update) in the console's Service tab, which runs the same command in the terminal because `sudo` may ask for your password. An update:

1. refuses if a tracked file has local changes, or if the clone is on a branch (a development copy; `--force` overrides the second);
2. fetches the tags, stops the web service and the timer, backs up the database to `data/backups/pre-update-<time>.sqlite`, and checks out the newest tag, printing the commit messages in between (each starts with its version);
3. runs `setup.sh` again (dependencies, missing config files, database migrations) and validates your configuration with the new code;
4. goes back to the previous version and puts the database back if step 3 fails, so a bad release leaves the install as it was;
5. reinstalls the systemd units and the command through `sudo deploy/install.sh` when files under `deploy/` changed, keeping the user already in use (`--no-units` skips this), and starts the services again, also when the update failed.

A console that is open keeps running the old version until you reopen it. `update --to vX.Y.Z` installs a specific release, including an older one to go back (a database migrated by a newer release is not downgraded; restore the `pre-update-*` backup if you need that). Your `config/`, `.env` and `data/` are untracked and never touched.

| Option | Meaning |
| --- | --- |
| `--check` | Only report whether a newer release exists |
| `--to TAG` | Install this release instead of the newest |
| `--yes` | Do not ask for confirmation |
| `--force` | Also update a clone that is on a branch |
| `--no-units` | Do not stop, reinstall or start the systemd units |

`update` works even when `config.yaml` is broken, and does not need the dashboard to be running.

## The first update by hand

An install made before this command existed (a clone of `main`) cannot update itself, so the first move to a release is done by hand, as the user that owns the install:

```bash
cd /opt/jabs-dashboard
git fetch --tags && git checkout --detach vX.Y.Z
./setup.sh
sudo deploy/install.sh        # units and command; keeps the installed user
```

Until a release tag exists, install with `--ref main` and update with `git pull` and `./setup.sh`; `update` refuses a branch without `--force`.
