# songdock/core/: shared foundations

Small modules the jobs, players and screens all build on. None of them runs as a
service by itself except `dock_sdcard.py --ok` (by hand).

## dock_config.py: settings

Loads `~/.config/musicdock/config.toml` (mode 600; `MUSICDOCK_CONFIG` points
elsewhere, e.g. for root-run services) and checks it.

- `load()`: reads the file, fills in every default from `DEFAULTS`, checks types
  and ranges, and raises `ConfigError` with a readable message. Accepts both
  layouts: `[sync]` tables (0.7 and older) and `sync.key = value` dotted lines
  (`config.example.toml` since 2026-11-04).
- `expand_home()`: `~` means the home of the config file's owner, not root's, so
  the sync job (root) finds the login user's cache.
- `check_genres()`: validates `[genres]` (`unmatched`, the list of groups).
- `set_value()` / `update()`: change settings in the file *in place*, for
  `DockSetup.txt`: comments and column alignment kept, a commented-out
  `# group.setting = default` switched on, the result loaded and checked before an
  atomic swap. Nothing changes if the result wouldn't load.
- `type_mismatch()`: the warning when `server.type` doesn't match what the server
  calls itself.

`tests/test_config_example.py` keeps `config.example.toml` equal to `DEFAULTS`:
**a new setting needs a line in the example**.

## dock_record.py: the record (SQLite)

`/var/lib/musicdock/dock.db`, shared by the sync job (root) and the prepare job.
SQLite transactions survive power cuts. Opened through `Record`; older records are
brought up to date by `_add_column`.

| Table | Holds |
|---|---|
| `players` | one row per player (FireWire GUID = USB serial): model and where it came from, name, kind (stock / rockbox / generic), capacity, last sync, `full`, forgotten |
| `tracks` | what the dock put on each player: dbid (the iPod's track ID) → file, server song ID, names, encoding, album art, present / removed |
| `copied` | files copied but not yet in a saved iPod database (crash recovery) |
| `pending_plays` | plays read from players, waiting for the server; removed only when it confirms (`mark_sent`); a fingerprint stops duplicates |
| `playlists` | the playlists the dock manages on each player |
| `rated_favorites` | songs to favorite on the server (iPod ratings, On-The-Go, Rockbox Keep list) |
| `room_removed` | songs taken off a full player, with their iPod counts |

Key methods: `queue_plays` / `unsent_plays` / `mark_sent` (the play queue),
`songs_on_every_player` (what the cache may evict), `songs_on_any_player` (favorites
the server deleted are kept for these), `note_ratings` (favorites,
only ever added), `rename_songs` (follow a server that gave songs new IDs),
`forget_player` / `remember_player`, `backup_to` (the copy kept on each player).

## subsonic.py: the server client

A minimal Subsonic API client (Navidrome, Aurral, others).

- **Token auth:** each request sends md5(password + a fresh salt), never the
  password. Request URLs hold a working token, so they're never logged.
- **Several addresses** (`server.url` can be a list): each gets a quick TCP check
  (`reachable`) before the first request; a network failure mid-run moves to the
  next address that answers.
- **Short outages:** read-only requests are retried after 2, 5 and 15 s if they
  failed fast; `scrobble` and `star` never are (`safe_to_repeat`).
- `call(endpoint, **params)`, `download(song_id, dest)` (the original file,
  streamed), `cover_art(id)`. Errors are `SubsonicError` (`network` = couldn't
  reach it; `code` = the server's error code, e.g. 70 = not found).

## dock_safehours.py: safe hours

The daily window with no syncs (`sync.safe_hours`, default `07:00-10:00`, may wrap
midnight). `parse` / `text`, `active(now)`, `window_end`, `next_start`, and
`schedule_after()`: a one-off systemd timer that runs
`dock_resync.py --after-safe-hours` when the window ends. Standard library only.

## dock_progress.py: progress between jobs

Two small JSON files in `/run/musicdock` (RAM) so the prepare job and a sync
running at the same time can draw one PREPARE & SYNC screen: the prepare run's
counts (`write_prepare`, `mark_final`, `running_prepare`) and how much the batch
syncs have copied (`copied`, `write_copied`). A run only counts while its process is
alive, so a crash never leaves the combined screen behind. `screen_args()` turns
them into `dock_status.py` arguments.

## dock_log.py: logging for quiet services

`setup()` is `logging.basicConfig` with each line tagged with its syslog priority
(`<4>` …). Services set to keep only warnings (`LogLevelMax=warning`) would
otherwise drop their own warnings too, because systemd files every line at "info".

## dock_sdcard.py: is the SD card failing?

Called by `jobs/dock_usbport.py` every 30 s with the kernel's new messages. Counts
read/write errors naming the card (`mmcblk0`), ext4's stored error count, and a
root filesystem remounted read-only. A warning is tied to the card's ID (a new card
starts clean), kept on the card and in `/run` (in case the card can't be written),
and shown on DOCK READY as "SD card failing: replace". `warning()`, `describe()`
(for `musicdock-status`), and `--ok` (run with sudo) to clear it after checking.
Standard library only.
