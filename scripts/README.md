# scripts/: tools for developing and releasing

Run these on a Mac or Linux computer, from the project folder. None of them runs on
the dock itself. `MUSICDOCK_PI=user@pi-address` (e.g. in `~/.zshrc`) saves typing the
Pi's address.

| Script | What it does |
|---|---|
| `deploy.sh [user@pi]` | Development deploy: runs the tests, refuses if a private key is in the tree, rsyncs the project to `~/musicdock/app` on the Pi (no music, previews, local configs or task files), then runs `sudo pi/install.sh` there over SSH (asks for the Pi's password; deliberately no password-free sudo) |
| `status.sh [user@pi] [--since …]` | Runs `musicdock-status` on the Pi over SSH |
| `backup_dock.sh [user@pi]` | Copies the dock's settings, record and plan files to `~/SongDock-backups` (newest 30 kept, mode 700; no music). The record is copied with SQLite's backup API. `--install` sets up a launchd job on macOS that tries every hour until the day's backup is made, only on AC power, keeping the Mac awake while it copies (`caffeinate -s`) (it runs a copy from `~/Library/Application Support/SongDock/`, since launchd can't read `~/Documents`). Restoring: INSTALL.md, "Backups" |
| `make_release.sh` | Builds `dist/songdock/` and `dist/songdock-<VERSION>.tar.gz`: only what runs on the Pi plus the docs. Refuses on failing tests or personal details, checks every tracked module is included, and signs the package (`.tar.gz.sig`, needs the release key's passphrase) |
| `check_personal.sh [--history]` | Looks for personal details (patterns in the git-ignored `.personal-patterns`) in the tracked files, or with `--history` in every version, commit message and author. The pre-push hook and `make_release.sh` run it |
| `test_pygpod.sh [latest\|<version>]` | Runs the whole test suite against a pygpod version in a throwaway virtual environment (the iPod tests need pygpod, mutagen and Pillow). CI runs it for the pinned and the newest pygpod |

Releasing, in short: bump `VERSION`, add the CHANGELOG section, `make_release.sh`,
tag `v<version>`, upload the `.tar.gz` and `.tar.gz.sig` to the GitHub release. Docks
with automatic updates install it within a day.
