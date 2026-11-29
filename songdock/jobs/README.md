# songdock/jobs/: the programs systemd runs

Each file here is a program, started by a service or timer from `pi/` (installed by
`pi/install.sh` into `/etc/systemd/system/`). The two big ones are the **prepare
job** (gets music ready, never touches a player) and the **sync job** (runs when a
player docks). The rest keep the dock tidy around them.

| File | Started by | Runs as | Python |
|---|---|---|---|
| `dock_prepare.py` | `musicdock-prepare.timer` (1 min after boot, then every `check_interval_minutes` after the last run ends) | login user, nice 19 | venv |
| `dock_sync.py` | udev rule → `musicdock-sync@<device>.service` | root | venv |
| `dock_boot.py` | `musicdock-boot.service`, once per power-on | root | system |
| `dock_resync.py` | `musicdock-resync.path` (a request file appears), or the after-safe-hours timer | root | system |
| `dock_timer.py` | `musicdock-settings.path` (config.toml changed), and the installer | root | system |
| `dock_update.py` | `musicdock-update.timer`, every 15 min | root | system |
| `dock_usbport.py` | `musicdock-usbport.timer`, every 30 s | root | system |
| `dock_wifiprefer.py` | `musicdock-wifiprefer.timer`, every 5 min | root | system |

"venv" = `/opt/songdock/venv/bin/python` (pygpod, mutagen); "system" =
`/usr/bin/python3` with the apt packages only (Pillow and gpiozero for the screen).

## dock_prepare.py: the prepare job

Brings the cache (`~/musicdock/cache/`) in line with what the players should hold,
and writes the plan the sync job applies (`cache/manifest.json`). This file is the
program and the run's order; the work itself is split across
[`songdock/prepare/`](../prepare/README.md), one file per kind (targets, names,
guards, formats, loudness, covers, cache). One run (`prepare()`):

1. **Gather** (`gather_songs()`): the targets from the server (favorites and
   `#ipod` playlists), the guards (re-numbered songs followed, unreadable playlists
   kept, a rescan's answer held back), one name per album and artist, genres and
   singles albums, and which songs are lossless.
2. **Plan the cache:** each song's format and file, what's cached, what must be made
   or re-made, and what can stay uncached because every player already has it.
3. **Loudness, retirement, covers:** cached MP3s measured and lowered by album; songs
   that left every list kept for the grace period; covers and Ogg tags put right in
   cached files.
4. **Fetch and convert** the rest in parallel, within the cache's room (dropping
   copies of songs every player already has when it's full), handing an interim plan
   to a docked iPod every `batch_size()` songs on multi-core Pis.
5. **The plan:** `manifest.json`, written only when it changed.

`main()` then sends queued plays and favorites, redraws DOCK READY with what the next
sync will do (`pending_args`), and asks a docked iPod to re-sync when the plan
changed (`has_pending` → `dock_resync.request`).

It waits for any running sync before starting (`wait_for_syncs`: the iPod comes
first) and caps glibc's memory arenas (`limit_malloc_arenas`; a 64-bit Pi ran out
of memory without it).

Options: `--dry-run` (say what a run would do), `--show-plan` (print the staged
plan, no network), `--genres` (preview the Genres menu from the server),
`--config`, `--cache-dir`, `--preview-dir`.

## dock_sync.py: the sync job

Runs when a player docks. In order (the safety rules in CLAUDE.md):

1. Draws SYNCING **before** mounting anything (a crash then leaves "don't remove"
   on screen, the safe failure). `safe_hours_now()` instead shows SAFE HOURS and
   schedules a later sync, without mounting.
2. Identifies the player (`player_identity`: USB serial = FireWire GUID), mounts it
   **read-only** (`BlockDevice`), and checks it opted in (`opt_in_status`:
   `MediaDock.txt`). A FAT flagged as not cleanly unmounted is repaired first
   (`read_plays_before_repair`, then `BlockDevice.repair`).
3. Makes it writable only in write mode, and hands it to
   `players/ipod_handler.sync_player` (stock iPods) or
   `players/rockbox_handler.sync_player` (`.rockbox` folder, or a plain music
   player) via `make_ipod_work()`; while a prepare run is still handing over plans,
   it follows them (`next_plan`).
4. Handles `wifi.txt` and `DockSetup.txt` (`handle_wifi_file`,
   `handle_setup_file`), rewrites `MediaDock.txt` and the iPod's guide.
5. Unmounts, ejects, and shows SAFE TO REMOVE (or FAILED with `failure_text`: what
   happened and what to do). `schedule_rest()` puts DOCK READY back after 10 min;
   `ask_for_followup()` asks for the next sync if more music was prepared meanwhile.

One sync at a time (`acquire_lock`). For testing without hardware:
`--fake-device ./folder` (a folder stands in for the player; screens saved as
PNGs), `--fake-fail mount|unmount`, `--panel` (fake player, real screen),
`--list-only`, `--write`, `--device`, `--mount-point`.

## dock_boot.py: power-on screens

STARTING UP, updated in place every 10 s (partial refresh) with Wi-Fi, IP and
clock until all are ready (`ready()`), then DOCK READY ("Powered on …"). A
leftover SYNCING becomes FAILED ("Sync interrupted by restart"). Not ready after
5 min: OFFLINE naming what's missing (`problem()`), and it keeps waiting.
`--preview-dir` saves every frame.

## dock_resync.py: sync an iPod left on the dock

After a sync the iPod stays on USB, charging, with its disk ejected. When the
prepare job has new music it leaves a request file (`request()`); this then
re-plugs every known, ejected Apple device by toggling its USB `authorized` flag
(no power cut), so udev starts a normal sync. Draws CONNECTING first and restores
the previous screen if no sync starts within a minute. `--after-safe-hours` (from
the safe-hours timer) also re-plugs iPods whose disk is still up.

## dock_timer.py: the check interval

Writes `sync.check_interval_minutes` into a drop-in for the prepare timer
(`musicdock-prepare.timer.d/50-check-interval.conf`) and reloads systemd only when
it changed. Reads just that one setting, so a half-edited config elsewhere doesn't
stop it.

## dock_update.py: automatic updates

Once a day asks GitHub for the latest release. A higher version is announced on
DOCK READY for 4 hours, then installed when no player is connected and nothing is
running (`blocker`). Only releases signed with a key in `pi/release_signers` install
(`signature_ok`, OpenSSH `ssh-keygen -Y`); the version inside must match. It unpacks
next to the code, masks syncs, swaps the folders, runs the installer, and swaps
back if that fails. `sync.auto_update = false` only announces. `--check` prints the
latest release.

## dock_usbport.py: USB and Wi-Fi watch

Reads new kernel messages every 30 s:
- a failed plug-in that left the USB port dead → USB NOT WORKING ("Restart the
  dock"). Detection only: reviving the port crashed the kernel once;
- the Wi-Fi chip's firmware timing out for 3 minutes → restarts the Pi (never during
  a sync or update, at most once an hour);
- SD card errors → `core/dock_sdcard.check`, and a screen redraw when the warning
  appears.

## dock_wifiprefer.py: back to the preferred Wi-Fi

NetworkManager never leaves a working network for a better one. Every 5 minutes,
if a saved network with a higher priority than the current one is visible with a
usable signal (`better_network`), it switches; never during a sync; on failure it
rejoins the previous one and skips that network for 30 minutes. Uses saved profiles
only: no password is read or logged.
