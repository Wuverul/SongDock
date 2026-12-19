# SongDock

> **Name (2026-10-23):** the project is **SongDock** (formerly "Music Dock";
> user's choice after checking SimpleSong/SimpleSync/StrumSong - taken or
> off-message - and avoiding Apple marks like "Tunes"/"iPod"). Only the
> display name changed. Internal names stay as they were, on purpose:
> `MediaDock.txt` (the opt-in: renaming it would un-opt existing iPods),
> `MediaDock README.txt`, `MediaDock/` on Rockbox, `musicdock-*` units and
> commands, `~/musicdock`, `/var/lib/musicdock`. Two comments in
> `pi/install.sh` (`JOURNAL_WANT`, `WIFI_WANT`) still say "Music Dock": they
> are compared with the files already installed, and changing them would
> rewrite those files (and ask for a reboot) on every existing dock.

> The developer's own hosts, addresses and device IDs are in
> `CLAUDE.local.md` (git-ignored, never published).

> **`TASKS.md` is the project's private task list (user, 2026-10-30;
> git-ignored, never published).** Update it in
> the same change as any work, and whenever a task or plan is added, changed
> or proven on hardware, so it never has to be rebuilt by hand. Read it when
> asked about project status. **Two files since 2026-11-15** (user: the list
> had got hard to follow): `TASKS.md` is a one-page dashboard for a person -
> progress per milestone, one line per task, sorted into the user's hardware
> tests, decisions, things to build, and "watch for" (deployed, just notice);
> keep its counts right. `TASKS-notes.md` (also git-ignored) keeps the
> details: test logs, what counts as a pass, the reasoning.

A Raspberry Pi dock that keeps an iPod's music in sync with a Navidrome server:
it uploads what was played, pulls the current weekly playlists, and charges the
player overnight. An e-ink screen shows whether it's safe to unplug.

## Scope

- **In scope:** the dock (Pi) and the player-side sync.
- **Out of scope:** the music server (Navidrome until 2026-11-25; **Aurral** since,
  `server.type = "subsonic"`), music discovery, and the purge rules.
  The server is a separate project run by the server owner. The dock only reads
  playlists, reports plays, and marks keepers through the Subsonic API.
- Discovery tracks are held on the server for 1–2 months, so the dock has time
  to report plays before anything is purged.
- **Later (user, 2026-10-26; not now - the dock comes first):** a **desktop
  app for macOS and Windows**, standalone, doing what the dock does with a
  GUI: review the changes before syncing, choose to sync, and show status
  during and after. Same engine where possible (handlers, ipod_db, plan,
  record), so a player can move between the two.
- **Requirement for that: the record lives on the player's root.** The
  dock's SQLite record (or the part of it about that player) is stored in
  the top folder of the iPod/player, so a player synced by the desktop app
  and then docked (or the other way round) is understood by the other side
  and carries on from there. Today the dock only writes a *backup copy*
  there (`iPod_Control/musicdock/dock.db`, Rockbox/generic
  `MediaDock/.musicdock/dock.db`) and never reads it. Design points when
  this is built: which copy wins when both changed (the player's copy
  should be the per-player source of truth; the dock's record keeps its
  cross-player data, e.g. `songs_on_every_player`); plays queued but not
  yet sent by one side must not be sent twice or dropped by the other;
  the copy log (`copied`) and managed playlists travel with the player;
  write it atomically (temp + rename), as the iTunesDB.

## Hardware

- **Raspberry Pi Zero W (first gen):** ARMv6, single core, 512MB RAM, 2.4GHz
  Wi-Fi only. Runs **Raspberry Pi OS Lite (32-bit)** (the only kind ARMv6
  runs). **The user's Pi Zero 2 W (since 2026-10-23) runs 64-bit** (Debian 13
  trixie, arm64; 64-bit Python and ffmpeg): its glibc per-thread malloc
  arenas (up to 64 MB each, vs 1 MB on 32-bit) caused the OOM that
  `limit_malloc_arenas()` fixes. A 64-bit card won't boot a Zero W; a 32-bit
  one works in both. Claude Code can't run on
  the Pi; develop on the Mac, deploy over SSH.
- **Display:** Waveshare 2.13" e-Paper HAT **V4** (250x122), driver
  `epd2in13_V4`. **V3 and V2 bundled too (2026-10-24, untested on
  hardware):** `[display] model` = v4 (default) / v3 / v2 picks the driver
  through `dock_status.Panel`. V3 works like V4 (same partial-update scheme:
  old-image RAM 0x26 written by us, then `displayPartial`). V2's `init()`
  takes FULL_UPDATE/PART_UPDATE and its `displayPartial` writes 0x26 itself,
  so V2 gets full refreshes only (`partial_ok` False) until tested on a real
  panel. All three need only the bundled `epdconfig.py` functions. Image must be rotated **270°** (confirmed on hardware). SPI is
  enabled.
- **Network:** the Pi has a fixed IP. It needs SSH from the development machine and a route to the Navidrome server.
- **Players:** iPod Nano 4th gen, **stock firmware** (Rockbox doesn't
  support it). 16GB. Plays AAC/MP3/ALAC, **not FLAC**. The dock converts to
  **MP3 (LAME V0)** for it (decided 2026-10-16; see Notes). **Since 2026-11-02 also
  an iPod Classic 7th gen** flash-modded to ~460 GB, **still on stock firmware**
  (the user prefers the stock UI, so a Rockbox conversion is unlikely; decided
  2026-10-16): storage beyond the Pi's (see "Resilience without a mirror"). Details
  in CLAUDE.local.md.
- **Connection:** Pi "USB" port → micro-USB OTG adapter → USB-A to 30-pin
  cable. The Pi powers and charges the iPod.

## Architecture

Two independent jobs share one e-ink screen:

1. **Prepare job** (scheduled, never touches the player). Fetches the target
   playlists from Navidrome, downloads tracks not yet cached, converts them to
   the player's format, and prunes tracks that left the playlists. Screens:
   `idle`, `preparing`.
2. **Sync job** (runs when the player docks). Screens: `syncing`, `safe`,
   `failed`. Steps, in order:
   1. Show `syncing` **before** mounting anything.
   2. Mount the player.
   3. Read play data, queue it on the Pi (flushed to disk), then try to
      upload the queue to Navidrome. If the server is unreachable, keep
      going: plays stay queued and the sync still copies music.
   4. Read the on-device keep list and mark those tracks on the server.
   5. Copy new tracks from the cache, remove purged ones, update playlists.
   6. Flush, unmount, show `safe` (or `failed`).

**Device handlers.** One sync engine, with one handler per player type. Only
the "write tracks / read plays" step differs:

| | Stock iPod (now) | Rockbox (`rockbox_handler.py`, built 2026-10-23) |
|---|---|---|
| Library | `iTunesDB` (signed), via **pygpod** | Plain files in `MediaDock/<album artist>/<album>/NN title.ext` + `Playlists/*.m3u8` (absolute paths) |
| Play data | Play-count changes since last sync | `.scrobbler.log`, timestamped (`#TZ/UNKNOWN` = local clock); `S` (skipped) ignored; matched by artist+title(+album, length) to the record |
| Formats | FLAC → MP3 LAME V0 (`convert_to`, `mp3_quality`: `v0`–`v9` or constant `128k`–`320k`; `alac`/`aac` also supported). The manifest records each track's `encoding`; changing settings re-converts on the next run | Same MP3 cache as stock (user's choice, 2026-10-23: one dock serves both). `type = "rockbox"` keeps FLAC instead and then refuses stock iPods |
| Keep signal | Unskipped play count (user, 2026-10-18): played a lot = keep. Plays already reach Navidrome; how keepers are marked there is TBD | `Keep.m3u8` playlist |
| Album art | Thumbnails in `iPod_Control/Artwork/` (ArtworkDB), made from the embedded cover when each track is added. Ignores art inside the file. | `cover.jpg` (baseline JPEG, <= 600 px, made from the embedded cover) in the album folder |

pygpod is **pre-alpha** and untested on the Nano 4G, so prove it with a manual
test (read DB, add one track **with album art**, play it, check the art shows,
read the play count back) before building
on it. libgpod is the fallback.

**Conversion runs on the Pi** in the prepare job, at low priority (`nice`):
```
ffmpeg -i in.flac -c:a libmp3lame -q:a 0 -id3v2_version 3 -map_metadata 0 \
  -c:v copy -disposition:v attached_pic out.mp3
```
Not `-c:a aac`: ffmpeg's built-in AAC encoder adds audible artifacts (Notes).
The cache holds only the **weekly rotation**, not the whole library. The static
core library is also loaded **through the dock** (one long first sync; faster
on a Pi Zero 2 W), never by Finder/iTunes: Finder replaces the whole iTunesDB,
wiping the dock's tracks and IDs. Keep the SD card (64GB; 57G root filesystem) under ~80% full.

**Targets** (`[sync] targets` in config): `"starred"` (starred songs; starred
albums expand to their tracks) and/or `"playlist:<name>"`. On the user's dock
(2026-11-28): `targets = ["starred"]`, with 36 playlists synced by their `#ipod` tag
(Aurral Flows, Top Songs, Chillhop seasons...) and no Favorites playlist
(`favorites_playlist = ""`). A song in several targets is stored and copied once
(keyed by Navidrome song ID, which is the same via every endpoint; every
cached track also has a MusicBrainz recording ID, none shared). Playlists are
found by name, remembered by ID (renames survive); a playlist that can't be
found stops the run rather than pruning its tracks. `"starred"` also becomes a
player playlist named by `favorites_playlist` (default "Favorites"; "" for
none), in artist/album/track order. **Choosing playlists:** any
playlist whose Navidrome comment contains `playlist_tag` (default `#ipod`,
whole word, any case) is synced; removing the tag unsyncs it at the next run.
The user edits comments in the Navidrome web UI (the field is easy to miss;
Navidrome returns it from getPlaylists/getPlaylist). Config `playlist:`
entries remain for playlists the user can't edit (e.g. service-owned dynamic
ones); a playlist both tagged and configured counts once. If the server lists
no playlists at all but some were tagged last run, the run stops without
pruning.
**Tags in names (user, 2026-11-25, for Aurral, whose web UI can't edit comments):**
`#ipod`, `#lossless` and `#singles` count in a playlist's name as in its comment
(`playlist_has_tag`). The dock's tags come off the name on the player and in the plan's
`target` (`strip_tags`, `dock_tags`), so moving a tag from comment to name neither
renames nor re-adds the playlist. Aurral stores a Subsonic `comment` as the playlist's
description (API only) and sends it back when set.

## Safety rules (do not simplify these away)

- **Only players that opted in are touched.** An iPod opts in with a
  `MediaDock.txt` file in its top folder (any case). Without it the dock reads
  nothing (no plays) and writes nothing, and shows `notsynced` ("No
  MediaDock.txt on this iPod" / "Not an iPod"). Players the record already
  syncs get the marker created on their next write-mode sync. Every player is
  mounted read-only first and remounted read-write only after this check.

- **Never clear play data until the server confirms it received it, or it is
  durably queued on the Pi** (written and fsynced before the iPod's copy can be
  cleared). Queued plays are removed only after the server confirms them. A
  failed sync or an unreachable server must lose nothing. (User decision,
  2026-10-16: music still syncs when the server is down; plays wait.)
- **Read the iPod's play data before any database write.** `Play Counts`
  entries have no track IDs; they match tracks by position in `iTunesDB`, so
  after the DB changes they would be credited to the wrong tracks. Never leave
  a `Play Counts` file behind across a DB rewrite. On-The-Go files
  (`OTGPlaylistInfo*`) are positions too: every save rewrites them (`ipod_db.OnTheGo`).
- **Show `syncing` before mounting.** A crash then leaves "do not remove" on
  screen, which is the safe failure.
- **The prepare job never draws over `syncing`** (nor `safe`, `failed`, or
  the boot screens: it passes `--only-over none,idle,preparing`). Only the sync job (or
  `--force`) can replace it. This is enforced and tested in `dock_status.py`.
  One exception: at power-on, `dock_boot.py` replaces a leftover `syncing`
  with `failed` ("Sync interrupted by restart"), because after a reboot no
  sync is running and nothing is mounted. It reports the interruption rather
  than hiding it.
- **All jobs share one screen-state file** (`/var/lib/musicdock/dock_status.json`
  on the Pi), or the check above can't see another job's screen.
- **A player flagged as not cleanly unmounted is repaired before it's made writable**
  (`BlockDevice.repair`, FAT only, drafted 2026-11-01, not on hardware): plays queued first from
  the read-only mount; not clean afterwards = FAILED, never read-write.
- **Stock iPod: back up `iPod_Control/iTunes/` before every database write.**
  On failure, restore the backup and show `failed`.
- **Never delete from the player before its play data has been uploaded.**
- **Every e-ink screen shows the time**, so a stale screen can't pass as
  current. Exception: `starting` and `offline` (boot) show uptime until the
  clock is set from the network, because the Pi Zero has no clock battery.
- **Rate-limit e-ink redraws** and always put the panel to sleep after drawing.
  Exception: the boot screen's partial-update burst (`PartialUpdates`, every
  10s for at most 5 min) keeps the panel awake between frames, because the
  driver's `sleep()` closes SPI. It always sleeps when the burst ends, even on
  error.

## Credentials

- Config lives at `~/.config/musicdock/config.toml` on the Pi, mode `600`.
- **`config.example.toml` layout (user, 2026-11-04):** four tiers for a person setting
  up, top to bottom: 1. REQUIRED (`server.*`, `sync.safe_hours` - on by default, the
  user picks the window - and `device.write`, still false until the first read-only dock
  checks out), 2. CHECK THESE, 3. OPTIONAL, 4. ADVANCED. Lines are `group.setting =
  value` (TOML dotted keys) because a `[sync]` table can't be opened twice; tiers 3-4
  are commented out showing the code's default, so docks follow later defaults. The
  genre list moved to `genres.example.toml` (a copy in each config froze it). Setting
  names and groups are unchanged, so older `[section]` configs load as before.
  `dock_config.set_value` (DockSetup.txt) handles both layouts and switches a
  `# group.setting = default` line on in place; a pasted `[group]` block in a dotted
  file gets a hint in the load error. `tests/test_config_example.py` keeps the example
  equal to `DEFAULTS` (every setting shown, defaults right, lines <= 88 columns);
  `ExampleLayoutSettingsTests` re-runs every DockSetup test on the example. **A new
  setting needs a line in the example** (the test fails otherwise).
- Use Subsonic **token auth** (salted hash), not the plaintext password.
- Never commit credentials. See `.gitignore` and `config.example.toml`.
- The dock signs in as the user's own account on the music server, because play
  counts are per user.

## Files

**Folder READMEs (user, 2026-11-28):** every folder (`songdock/` and each of its
folders, `pi/`, `scripts/`, `tests/`, `docs/`, `vendor/`, `.github/workflows/`) has a
README.md describing each file: what it does, how it works, its main functions.
**Keep them in step**: a new file, or a function whose role changes, gets its line there
in the same change.

**Layout (user, 2026-10-31):** code is in `songdock/<core|jobs|prepare|players|music|screen|report|setup>/`,
tools in `scripts/` (`scripts/deploy.sh`, `scripts/make_release.sh`, `scripts/check_personal.sh`,
`scripts/status.sh`). Modules keep flat names and import each other by name: `songdock/dock_paths.py`
puts every folder on the path, and each file that runs directly imports it first (`ROOT` =
VERSION, vendor/, pi/; `script(name)` to run another module). `tests/test_layout.py` checks every
service and script. Paths below without a folder are in one of these. Docks move with the release
(its installer rewrites the services). **Code lives in `/opt/songdock` (app/ + venv/), owned by root
(security review, 2026-11-02):** root services ran code the login user could edit, so that account
was root without the sudo password. `install.sh` copies itself there and re-runs from the copy;
`deploy.sh` always runs it with sudo (password each deploy, user's choice: no NOPASSWD carve-out,
which would reopen the hole). The updater installs in place there; the installer finds the dock's
user from the prepare unit's `User=`. `tests/test_layout.py` checks no service runs from `@HOME@`.

- `dock_status.py`: e-ink status screens (`idle`, `preparing`, `syncing`,
  `safe`, `failed`), with a Wi-Fi indicator and IP address. `--preview out.png`
  renders without hardware; `--wifi -56|off` and `--ip` fake readings for
  previews. `DOCK_STATE_FILE` overrides where screen state is kept.
- `dock_sync.py`: sync job (runs under the venv). Identifies the player from
  udev (`ID_SERIAL_SHORT` = FireWire GUID, `ID_MODEL_ID`), mounts it (read-only
  unless `[device] write = true`), runs `ipod_handler.sync_player` between
  mount and unmount (6 steps on `syncing`), unmounts/ejects, shows `safe`
  (added/removed/plays sent/queued) or `failed`. `--list-only` = the Phase 2
  check; `--write` forces a full sync (for fake devices). `--fake-device DIR` uses a folder
  and writes screen PNGs to `previews/`; `--fake-fail mount|unmount` tests
  error paths.
- `dock_boot.py`: boot screens, run once per power-on by
  `musicdock-boot.service` (not ordered after the network, so it starts
  early). Shows `starting`, updated in place every 10s as Wi-Fi, IP, and
  network time arrive, then `idle --boot` ("Powered on <time>") once all are
  ready. After 5 min without them it shows `offline` (names the SSID or the
  time server, and points to the serial console at 115200 baud) and keeps
  waiting with no time limit. Syncs are ordered after this service, so they
  wait for the network too. `--preview-dir` saves every frame as a PNG.
- `pi/`: udev rule, `musicdock-sync@.service` template (ordered after the boot
  service), `musicdock-boot.service`, `install.sh`.
- **Persistent journal:** Raspberry Pi OS ships `Storage=volatile`
  (`/usr/lib/systemd/journald.conf.d/40-rpi-volatile-storage.conf`), which
  lost the logs of the 2026-10-17 outage. install.sh adds
  `/etc/systemd/journald.conf.d/50-musicdock-persistent.conf`
  (`Storage=persistent`, `SystemMaxUse=50M`); `journalctl -b -1` then shows
  the previous boot.
- **2026-10-17 "freeze" was a Wi-Fi problem, not a crash:** the Pi roamed to an access point that associated it but passed no traffic (DHCP never completed; NetworkManager gave up after 45 s and retried the same one).
  A Pi Zero's green LED is solid when idle, so it isn't a hang sign.
- `scripts/deploy.sh user@host`: runs tests, rsyncs to `~/musicdock/app` (the source),
  then `sudo pi/install.sh` there, which installs into `/opt/songdock`
  on the Pi (cache stays in `~/musicdock/cache`).
- `dock_players.py`: `musicdock-players` (installed like musicdock-status)
  lists the players in the record; `forget` / `keep <name>` set/clear
  `players.forgotten_at`, so the player stops holding songs in the cache
  (`songs_on_every_player`) and isn't DOCK READY's / the report's player.
  History and queued plays stay; `mark_synced` clears it (docking it again
  brings it back, logged). Use when replacing an iPod (the user plans a
  Nano -> Classic move). Players are named as people know them: the iPod's
  own name (`players.name`, from the iTunesDB master playlist, saved each
  sync; the user's Nano is the name in its backups) + an optional model
  hint `(nano)` / ID end `(AB12)`, or `all others`; curly/straight
  apostrophes and case don't matter. `Record` adds new columns to older
  records (`_add_column`).
- `dock_setup.py`: **`DockSetup.txt` on an opted-in iPod** (write mode
  only; user's choice of name, 2026-10-23), like wifi.txt: `Forget=` /
  `Keep=` lines, all or nothing (a bad line changes nothing and the file
  stays), deleted on success; can't forget the iPod being synced.
  **Settings lines** (written to config.toml by `dock_config.update`:
  edited in place, comments and column kept, loaded and checked before an
  atomic swap, mode 600, owner kept when run as root): `PlaylistTag=`
  (`none` = off; one word), `SyncStarred=` / `SyncFavorites=` yes|no
  (adds/removes "starred" in `targets`; `targets = []` is now valid when a
  tag is set = playlists only; both off is refused), `Server=` +
  `Username=` + `Password=` (Server always needs both: the current
  sign-in is never sent to an address someone typed; user/password alone
  are fine), `NewLibrary=yes`. A new sign-in is tried first (`ping`;
  code 40/41 = refused); a new address must have one of up to 5 of this
  iPod's songs (`getSong`), else it's another library: needs
  NewLibrary=yes and no unsent plays (they'd be lost). Passwords are
  never logged or shown. Runs after wifi.txt, so a new server is checked
  on the final network. Anyone who can dock an opted-in iPod can use it,
  like wifi.txt (physical access = control). Screens
  `setup` (DOCK UPDATED) / `setupfail` (SETUP NOT USED); a wifi.txt
  result takes precedence on screen. Every write sync then rewrites
  **MediaDock.txt** (existing spelling kept) with the known iPods (name,
  model, ID end, tracks, last sync / forgotten), a one-line DockSetup.txt
  example pointing to the README, and the last DockSetup.txt outcome
  (carried over between syncs). Runs after the music and wifi.txt; never
  fails the sync.
- `dock_guide.py`: **`MediaDock README.txt`**, a user manual on every
  write-synced iPod (user request, 2026-10-23): the files a person can add
  or edit there (MediaDock.txt, wifi.txt, DockSetup.txt) with every
  setting, how music is chosen in Navidrome (built from the config: tag,
  Favorites name, grace days, configured playlists), what the screens
  mean, and not to use Finder/iTunes. Rewritten only when its text
  changes. **Keep it in step** when a file's settings or a screen change
  (`tests/test_dock_guide.py` checks the main settings appear).
  MediaDock.txt points to it rather than repeating the details.
- `dock_report.py`: read-only status report, installed as
  `/usr/local/bin/musicdock-status` (wrapper sets the venv and
  `MUSICDOCK_CONFIG`). Dock (uptime, temp, throttling, memory, SD, Wi-Fi),
  current screen, iPod (last sync, tracks, next sync +/-, plays), plan and
  cache, activity from the journal (`--since`, default 24 h: checks, batch
  progress + ETA, sessions, outages counted separately), and Problems
  (failed units, real ERRORs not explained by an outage, heat, disk, plays
  stuck > 1 day). Opens the record with `mode=ro`; reads the journal as
  `-o short-unix` (JSON is ~5x slower on the Zero). Not on the e-ink screen
  by the user's choice. `status.sh [user@host]` runs it from the Mac
  (`MUSICDOCK_PI`).
- **`dock_prepare.py` split (user, 2026-11-28):** its helpers live in `songdock/prepare/`
  (`prepare_common`, `_targets`, `_names`, `_guards`, `_formats`, `_loudness`, `_covers`,
  `_cache`; see that README), re-exported whole so `dock_prepare.<name>` still works.
  Below, `dock_prepare.X` / "the prepare job's X" may mean one of those files. A test
  patching a moved function patches its own module. `prepare()` (~600 lines) is next.
- `dock_prepare.py`: prepare job (`musicdock-prepare.timer`: 1 min after boot -
  in practice once the boot screens and network are done - then every 5 min
  after the previous run ends (`OnUnitInactiveSec`); only redraws/rewrites the
  manifest when something changed; it
  first waits for any running `musicdock-sync@*`, since the iPod comes first; runs as the login user at nice 19). Starred songs + starred
  albums' tracks → `cache/tracks/<id>.<ext>` (stock iPod: FLAC etc. → MP3 V0;
  MP3/AAC/ALAC kept), prunes unstarred, writes `cache/manifest.json` (the sync
  plan the sync applies): each track's `sources` (targets it came from) and
  `encoding`, plus `playlists` (id, name, ordered `song_ids`; no `changed`:
  Navidrome smart playlists bump it on every read, which rewrote the 600 KB
  manifest every 5 min, ~55 GB/year of SD writes - fixed 2026-10-18) for
  the sync to recreate on the player. Built in `cache/tmp/`, renamed when
  complete. `--dry-run` shows what a run would do; `--show-plan` prints the
  staged plan (no network). **Covers:** embedded covers over 600px / 300 KB /
  non-JPEG are replaced with a 600px baseline JPEG via mutagen (tags only;
  audio bytes untouched), one decode per album; recorded per track as
  `cover`/`cover_max`, so cached tracks are checked once. **No embedded
  cover** (art only in the album folder, which Navidrome shows but a
  converted file never carries; seen 2026-10-19 on Purity Ring's 2025 album,
  Virtual Self, a Chillhop compilation): `add_server_cover` embeds
  Navidrome's `getCoverArt` (song's `coverArt` ID, 600px, fetched once per
  ID) → `cover: navidrome`; the server having none → `missing` (not asked
  again). `none` from older manifests is rechecked once; a network error
  leaves it `none` for the next run. `apply_plan` adds the art in place to
  tracks already on the player (`cover: navidrome`, no artwork; pygpod's
  `_add_artwork_for_track`, no re-copy). Runs under the venv
  (`musicdock-prepare.service` uses `/opt/songdock/venv/bin/python`; install.sh
  creates the venv from `pi/requirements.txt`). Without mutagen it logs a
  warning and leaves covers as they are.
  **Parallelism:** `[sync] workers = "auto"` = CPU cores - 1 (min 1), worked
  out each run (1 on the Zero W, 3 on a Zero 2 W - no reinstall after a board
  swap). A thread pool of workers+1 overlaps the next download with current
  conversions; `ConversionSlots` caps concurrent ffmpeg runs and drops to one
  at a time above 75 C. Space is reserved per track when it starts, and
  only workers+1 tracks are handed to the pool at a time (queueing the whole
  batch reserved space for all of it: 432 queued FLACs tripped the cache
  limit at 4.7 GB on 2026-10-17). No CPU
  pinning or systemd CPUQuota: the worker count leaves a core's worth free,
  and nice 19 lets a sync preempt. **Memory:** `limit_malloc_arenas()` caps glibc
  malloc arenas at 2 (`mallopt(M_ARENA_MAX)`) at start: per-thread arenas
  kept freed memory and a run on the Zero 2 W (415 MB) was OOM-killed at
  ~230 MB after 116 tracks (2026-10-23).
- `dock_record.py`: the SQLite record (`/var/lib/musicdock/dock.db`; players,
  tracks, pending_plays, playlists). `dock_plays.py`: upload queued plays
  (batches of 25; leave the queue only on server confirmation). Both the sync
  and every prepare check send queued plays.
- `ipod_handler.py`: stock-iPod handler (pygpod). Snapshot + queue plays,
  SysInfo recovery, backup/restore (on the Pi under `backups/<GUID>/`, last 3),
  reconcile, apply the staged plan, playlists, `sync_player` session. A copy of
  the record is saved on the player at `iPod_Control/musicdock/dock.db`.
- `ipod_db.py` (2026-10-26, Phase 5: 40,000-track / 400 GB libraries are a
  requirement): **`StreamDatabase`, the iTunesDB without loading it all.**
  pygpod parses everything into objects - measured on a fake Classic 7G:
  1,500 tracks 33 MB open / 79 MB peak saving, 10,000 = 220 / 356 MB,
  40,000 = 880 MB / 1.28 GB (iTunesDB 74 MB, ~1.85 KB/track); the Pi has
  ~290 MB free, so pygpod tops out around 7-8k tracks. StreamDatabase
  keeps an index (`TrackInfo`, slotted, ~1.4 KB/track) and saves by
  streaming the previous file (a copy on the Pi) into a new one:
  unchanged mhits copied byte for byte, edited ones parsed one at a time,
  new ones built by pygpod (`_create_mhit`, file copy, ArtworkManager)
  and held only until the save; master playlist + browse lists (disc/
  track ties, replacing the old `install_sort_order` patch), album and
  artist lists rebuilt; other playlists copied minus removed tracks or
  rebuilt; unknown sections (e.g. type 5) copied raw, in the file's own
  section order; hash58 = HMAC-SHA1 in chunks (`sign_hash58`). Written on
  the Pi, then to `iTunesDB.musicdock-new` on the player, fsync, rename
  (pygpod overwrote in place). Play counts: `merge_play_counts` (as
  pygpod's apply), play files deleted only after a save. Shared art lives
  here now (`add_artwork`, `art_users`, `_drop_art`). Databases pygpod
  didn't write (missing sections) are tidied by pygpod once if <= 3000
  tracks. **Measured at 40,000 tracks on the Pi:** open 12 s / 68 MB,
  save 44 s / peak 114 MB (SD to SD; on the dock the USB write of the
  74 MB file dominates, ~40-60 s per save). **Checked on the Nano's real
  database:** saved unchanged = all 1454 mhits and every list identical;
  the whole file differs only in the signature and the master's entry
  position numbers (renumbered 0..n-1 like libgpod; pygpod left gaps).
  **On the real Nano, 2026-10-26** (deployed as e495200): a 77-song test
  playlist arrived in 3 batch syncs (+30, +25, +22; ~80 s each, one save
  each, peak 52 MB vs ~96-103 MB with pygpod), then deleting it removed
  all 77 + the playlist in 39 s (peak 45 MB). After each: signature
  valid, saved DB and record held the same tracks (1455 at the end, as
  before the test), copy log empty, no errors.
  `tests/test_ipod_db.py` makes the same changes through pygpod and
  StreamDatabase and compares what pygpod reads back. The handler opens it
  with `open_database(mount, work_dir, snapshot)` (from the session's
  snapshot: no second USB read). Saves: hourly, after `SAVE_AFTER` (2000)
  unsaved tracks (each holds ~30 KB until saved), or at the end, with a
  copy log (see "Resumable long syncs"). Copied files and the folder
  after the DB rename are fsynced (`_fsync_file`/`_fsync_dir`).
  **One sync follows a whole prepare run (2026-10-26):** plans handed
  over mid-run carry `"interim": true`; `ipod_handler.follow_plans`
  applies each with one session (`new_session`) and `final=False`
  (copy only, save on the clock), then the final plan with removals,
  playlists and the closing save. `dock_sync.next_plan` polls
  manifest.json every 30 s for a newer `generated` and returns None once
  `dock_progress.running_prepare()` is gone (crashed run: finish with the
  last plan). It never waits for the prepare process to exit: the end of
  a run waits for a running sync (deadlock otherwise) - the final plan on
  disk is the signal. Mid-run batches that find this sync running skip
  their resync request, as before. **Batch size (2026-10-26, user's
  rule):** `sync_batch_size = "auto"` (default) = songs to prepare this
  run / 20, kept to 25-500 (`dock_prepare.batch_size`); a number forces
  it, 0 = off. Verified the same day with 10: one sync 12:14-12:51
  followed 8 plans, +120, one save, peak 44 MB. Replaces ~1,600 per-batch sessions
  (~1.5 min each at 40k) per 40k-track run. **Not yet built:** a session
  spanning several prepare runs (the next run still waits for the sync
  to end, so a cache-limited 400 GB sync is ~one session per run),
  `TimeoutStartSec=24h` on musicdock-sync@ (sessions over a day need
  `infinity`, an install change), counting copy-logged songs as held for
  cache eviction, fsck of a dirty FAT on mount, the `Restoring n / N`
  screen. backup_player still re-reads iTunes/ over USB at the start.
- `rockbox_handler.py`: **Rockbox players** (2026-10-23; built against fake
  players; **first hardware run 2026-10-25** with a USB flash drive +
  empty `.rockbox`: 1454 tracks in 34.5 min, 101 cover.jpg, 7 playlists,
  all 1646 entries resolve; identified by the drive's USB serial. Still
  untested: a real Rockbox player's USB identity and `.scrobbler.log`).
  Chosen per player by a `.rockbox` folder (`opt_in_status` accepts
  `.rockbox` or `iPod_Control`; MediaDock.txt still required). Same plan,
  cache and record; the record's dbid is the file's path. Only
  `MediaDock/` is managed: files there carry the plan's title/artist/album/
  genre + `MUSICDOCK_NAVIDROME_ID` (mutagen easy tags), so `reconcile`
  re-adopts them if the record is lost; untagged files there are left
  alone; `.musicdock-tmp-*` leftovers deleted. Copies go to a temp name,
  get tagged, fsync, then rename, then the record. Removals delete the file
  and emptied album/artist folders. Name/genre changes re-tag in place
  (record `genre` column, added 2026-10-23). Playlists only written when
  their text changes; ones the dock didn't make are never touched. Plays:
  log snapshotted, queued (committed), and only then deleted, in write
  mode only; unmatched plays queue without a song. Record copy at
  `MediaDock/.musicdock/dock.db`. The iPod README gets a Rockbox paragraph
  (Last.fm Log setting, Database Auto Update). **`Playlists/Keep.m3u8` (2026-10-31):** the dock makes it empty and never writes it again; each write sync reads it before copying (paths matched from `MediaDock/`, any case, drive prefix allowed) and favorites through `Record.note_ratings`, like stock ratings; only ever adds. A Navidrome playlist named Keep isn't written over it. **Safe hours stop copying here too (2026-10-31):** `deadline` as on stock; a swap's old file goes just before its copy, so an early stop leaves no song missing. Only Apple devices can be re-plugged, so others show "replug after 10:00 AM".
- **Stock-iPod compatibility switch (2026-10-23):** `DockSetup.txt`
  `StockCompatible=no|yes` sets `[device] type` to `rockbox` / `stock_ipod`.
  **Failsafe (user requirement):** `=no` is refused while
  `Record.active_stock_players()` isn't empty - players not forgotten whose
  `players.kind` (set by each handler at every sync) is `stock` or NULL
  (not seen since kinds were recorded: assumed stock) - including the
  docked one; `Forget=`/`Keep=` lines in the same file are counted
  (`dock_setup.stock_blocker`). **A stock iPod on a Rockbox-only dock** is no
  longer refused up front: `dock_sync` runs `ipod_handler.sync_player` with
  write=False (plays read, music untouched), then wifi.txt and DockSetup.txt
  as usual, so `StockCompatible=yes` from that iPod switches the dock back
  (result `stock_compatible: True`, DOCK UPDATED; the music follows after
  the next prepare run via auto re-sync). Without that it fails with "Stock
  iPod: dock is set up for Rockbox" (or SETUP NOT USED with the reason).
- **Plays and favorites check their song first (2026-11-10):** Navidrome answers "ok" to
  `scrobble` or `star` for a song ID it doesn't have, and drops it. So `dock_plays.
  check_songs` asks `getSong` for each queued song: gone (code 70) = searched by the
  names the dock knows (`find_moved_song`: artist incl. "The"/guests, title without
  "(feat. ...)", length within 2 s, exactly one) and moved there with `Record.
  rename_songs` (plays, favorite, players' tracks: no re-copy); no single match = its
  plays kept back (`pending_plays.gone_at`), shown in musicdock-status, never sent.
- `subsonic.py`: token-auth client. Request URLs contain a working token: never
  log them. **Short outages (2026-11-01):** requests that only read are tried again after 2, 5
  and 15 s if they failed within 10 s (`RETRY_WAITS`; a slower failure is a timeout, likely a
  real outage), and a failed name lookup always (`name_lookup`: the resolver's 5 s x 2
  timeouts kept the first 6 real ones, 2026-11-02, from being retried); `scrobble` and `star` never are. Name lookups to the user's server fail for
  moments now and then: a known cause on the server side, not this project's to fix.
  **A failed lookup never guesses:** `album_fields` returns {} only for code 70 (no such
  album) and raises otherwise, stopping the run with the plan untouched. It used to return {},
  so one DNS failure on 2026-11-01 ranked an album as empty and swapped 9 songs to their other
  copy and back (kept off the iPod only by safe hours). Network errors reading playlists are
  passed on too, so an outage logs "Server unreachable", not a failed run. **Fallback addresses (2026-10-23):** `[server] url` may be a
  list in priority order (e.g. home LAN address, then a public one; user's
  choice over combining several servers' libraries, which was judged too
  risky). Before the first request each address gets a 5 s TCP check
  (`reachable`), so an unreachable home address doesn't cost a 60 s
  timeout per run; a network error mid-run moves to the next address that
  answers (a server *answering* with an error never switches). Logs
  addresses only. `DockSetup.txt` `Server=` takes them comma-separated. `dock_config.py`: loads config.toml (`MUSICDOCK_CONFIG` overrides).
- **`wifi.txt` verified on a real network change (2026-10-18,** between two
  of the user's SSIDs). WI-FI CHANGED now shows the new IP at the bottom (no
  "Safe to remove" line), so the dock can be found again.
- **`wifi.txt` on an opted-in iPod** (`dock_wifi.py`; write mode only, after
  the music): `SSID=` / `Password=` / optional `Hidden=yes`. The password goes
  into a root-only NetworkManager keyfile (`/etc/NetworkManager/system-
  connections/musicdock-<ssid>.nmconnection`, priority 10), never a command
  line or the log; existing networks stay saved. Joined + address = success:
  wifi.txt deleted, `wifi` screen ("Now on ...", Navidrome reachable or not).
  Failure: previous network brought back, the new profile deleted, wifi.txt
  kept, `wififail` screen with the reason. Read-only mode just reports it.
- **DOCK READY shows the next sync** (prepare job, `pending_args`): "Next sync:
  +19 -3 tracks" or "iPod is up to date" for the most recently synced player
  (record vs manifest via `ipod_handler.pending_changes`), plus "12/19 tracks
  prepared" while converting and "Last sync ... · updated ...". Redrawn only
  when those arguments differ from what's on screen.
- **Ogg/Opus tags (2026-10-18):** Vorbis comments live on the audio stream,
  so `-map_metadata 0` dropped them; Leashes' 3 Ogg/Opus tracks reached the
  Nano titled by their Navidrome ID (pygpod falls back to the file name) with
  no artist. Now: `-map_metadata 0:s:a:0` for ogg/oga/opus sources;
  `fill_missing_tags` fills title/artist/album/track/disc/year from Navidrome
  after every conversion (only empty fields, ID3v2.3); cached Ogg-sourced
  files are checked each run and repaired in place; `ipod_handler.
  fill_missing_names` fixes such tracks already on the player in the
  iTunesDB (no re-copy) and on add. Opus covers carried over already; ffmpeg
  7.1 doesn't carry Vorbis covers.
- **One album, one name (2026-10-18):** Navidrome groups albums by ID, but
  a song's `album` field comes from its own tags and can differ ("Hold Your
  Colour" vs "Hold Your Colour (2007 re-release)"; "Inertia" vs "Inertia
  (deluxe digital)"). The iPod groups by name, so such a song split off.
  `unify_album_names` gives every song of an album ID the album's own name
  (from starred-album reads, else one `getAlbum` per disagreeing album).
  `fill_missing_names` also moves tracks already on the player to the
  plan's album name (iTunesDB only, no re-copy).
- **Auto re-sync of a docked iPod (2026-10-18, user: "right away"):** after
  eject the Nano stays on USB (charging; block device size 0). When a
  prepare run changes the plan and the last-synced player has pending
  changes, it writes `/var/lib/musicdock/resync.request`;
  `musicdock-resync.path` runs `dock_resync.py` as root, which deletes the
  request, skips if a sync runs, and for Apple USB devices whose serial is a
  synced player's GUID and whose disk is ejected writes `authorized` 0 then
  1 (2 s apart). It first draws `connecting` ("CONNECTING... New music
  ready", --only-over resting screens), which also stops the unplug rule
  (fired by the drop) from redrawing DOCK READY - that redraw delayed
  SYNCING by ~12 s in the first test. The sync's forced SYNCING replaces it;
  if none does within 60 s, the previous screen is restored (`--at`).
  udev then starts the normal sync. `[device] auto_resync`
  (default true) turns it off. Interrupts playback while docked. Verified on
  the real Nano 2026-10-18 (re-plug -> sync in 6 s).
- **One copy per recording (2026-10-19, user: "favor the album listing",
  verify first):** `merge_same_recordings` treats songs as one recording
  only with the same MusicBrainz recording ID (else ISRC) and lengths within
  2 s; no IDs, no merge. Keeps the copy whose release ranks best (album,
  untyped, EP, single, live, compilation; then more tracks, earlier year);
  the kept copy takes the other's targets and playlist places (once).
  Verified on 9 Kitsune² songs on two albums: spectrograms matched 0.999+
  (one was 1.9 dB louder), while studio vs live scored 0.2; 13 same-title
  Porter Robinson pairs (live/studio, different IDs) are left alone.
- **A single goes under its album (user, 2026-10-31):** a one-track release with no
  type now ranks as a single (femtanyl's "DINNER!" was beating the EP it's on). And
  `find_album_copies` looks through the **whole library**, not only the targets: a
  single-ranked song alone from its release, with an album/EP copy of the same recording
  (ID + length, as above), is replaced by that copy even if the album isn't selected. Never
  moves to a compilation, soundtrack, live, remix, demo, DJ mix or mixtape. Answers are in the
  manifest's `album_copies`: no copy = searched again weekly; a found copy is read every run,
  and a failed read stops the run (else it would swap back); gone (code 70) returns the single.
  A swap is a new song ID: copied again, iPod counts start over, later plays go to the
  album's song in Navidrome (`take_history` covers one ID only). Dry run on the real library:
  7 found, 3 still to move. **On the Nano 2026-11-01:** femtanyl DINNER!, AND IM GONE, KATAMARI
  swapped in one automatic sync (+3 -3, ~1 min), no errors.
- **Simplified genres (2026-10-19, `dock_genres.py`):** Navidrome songs carry
  several genre tags, and the iPod showed each combination as a genre (56
  for 78 albums). `[genres]` in the config is an ordered list of groups
  (name + keywords; whole-word match, `release:<type>` matches the album's
  release type, `album:<words>` the album name, e.g. `album:chillhop`; `artist:<name>`
  (2026-11-10) an artist or album artist by whole name, checked before every tag
  keyword: tags can't tell Snail's House from Emancipator; `not:<words>` (2026-11-11)
  keeps songs with such a tag out of a group, so they go on to the next (also past the
  group's own `artist:` rules: Electronic's Snail's House rule + "not:kawaii future
  bass"): Ambient "not:house"; an album with no tags at all takes the genre most of its
  artist's tagged songs got (`borrow_artist_genres`; half of the 50 "Other" albums); one still placed nowhere asks outside (`dock_lookup.py`, user 2026-11-14, `[sync] genre_lookup`, default on, `GenreLookup=`): MusicBrainz by recording ID (recording, else release group, else artist genres; group/artist asked once per album: 1 request/s), else Deezer by ISRC (Navidrome's or MusicBrainz's; album genres, broad). Probed on the 61 "Other" albums: MusicBrainz 10, Deezer +29; MB user tags unusable (lyrics, "_to_do"), Deezer name search wrong (Sever -> Carmina Burana). Through the same list; kept in the plan's `web_genres` ({album id: genres, checked}), empty answers asked again after 30 days, 50 albums a run, a network failure keeps nothing. Only IDs are sent. Hand-made configs (tests) without the key never look up; Lofi / Chill dropped bare
  "lo fi", a sound on indie/future bass records, for "lo fi hip hop"). A
  song gets the first group matching any tag (order = priority, so adding
  albums never reshuffles; user's choice over counting). Only songs no group
  matches go by count: their tag carried by the most synced albums
  (`unmatched = ""`, default; no tags = "Other"). Then each album takes its
  songs' majority group. The default list has the user's groups first, then
  general categories from Discogs/iTunes top-level genres (Classical,
  Country, Jazz, Metal, ...) for libraries this one doesn't cover. The prepare job writes it
  as each track's `genre` in the manifest (`album_types` caches release
  types); `fill_missing_names` applies it in the iTunesDB only (no re-copy;
  Navidrome and cached files untouched). Preview: `dock_prepare.py
  --genres`. **Clean-up (user, 2026-11-28: 16 one-album genres):** `playlist:<words>`
  rules (synced playlists' names; `plan_genres(playlists=)`); a group name may be listed
  twice (votes by name; a last "Indie Pop" for bare "alternative"); an unmatched tag is
  a genre only on `MIN_TAG_ALBUMS` (3) albums, else the song is untagged (artist, web
  lookup, then a playlist >= 60% one genre, `borrow_playlist_genres`, else Other);
  `JUNK_TAGS` ignored; `normalize` keeps every alphabet, drops accents. Holiday stays
  its own genre (user). **~190 subgenres added pre-emptively** (user, same day: existing
  categories only, nothing on the library may move): checked on the Pi's plan by
  assigning with and without them; keywords that moved songs were left out (turntablism,
  film, chillstep, folktronica, new wave, raggacore, baroque pop, future garage on the
  Pi's list); only VOX POPULI moved, Other -> Soundtracks ("bandes originales"). Default list on the real library: 9 genres. Navidrome
  sometimes sends `releaseTypes` as one string ("album;compilation");
  `dock_genres.release_types` handles both (it was read letter by letter
  in `merge_same_recordings`).
- **Album track order on the iPod (2026-10-19):** the stock firmware browses
  by sort lists stored in the iTunesDB (MHOD 52/53). pygpod 0.0.6 sorts each
  by one field with a stable sort, so an album's tracks kept their add order
  ("Hold Your Colour", track 10, added first, showed as track 1).
  `install_sort_order()` (called by `checked_save`) pre-orders the tracks
  like iTunes/libgpod - albums by album artist/disc/track. **An album is never split
  (user, 2026-11-03):** the iPod makes an album of each name + album artist (`ipod_db.album_key`;
  track artist only when there's none), the album list (mhia) and each track's album ID follow
  it, `fill_missing_names` sets the album artist (MHOD 22) from the plan, `unify_album_artists`
  gives every song of a Navidrome album one album artist, and "<Artist> Singles" get that
  artist as theirs. The Artists menu still goes by track artist. Before: (artist added 2026-11-03: "Home" by
  Blackmill and "HOME" by SIAMÉS sort as one name, alternated by track number, and the
  firmware, which starts an album wherever album or artist changes, showed 8 of each;
  `ipod_db.sort_order`, marker version 2), artists by album/disc/track,
  genres by artist/album/disc/track - before pygpod's sort. A marker
  (`iPod_Control/musicdock/sort-order`) makes the next write sync re-save
  once so existing players get corrected lists. **Names differing only in case still
  merge (proven on the Classic 2026-11-05):** with "Home" on album ID 309 and "HOME" on 234
  (mhit 0x120, written by ipod_db; pygpod doesn't parse that field), separate mhia entries
  and different album artists, the iPod listed two albums but played both as one (1-14
  Blackmill, 15-23 SIAMÉS): the firmware matches an album's tracks by name, ignoring case.
  `dock_prepare.separate_album_names` gives such albums "<name> (<album artist>)" on the
  player; with that the Classic keeps them apart (16:02 sync).
- **Supported players (2026-10-19, user: Classic, Video and Nano only; no
  touch/shuffle):** `ipod_handler.SIGNED_GENERATIONS` (Classic 1-3, Nano
  3G/4G: hash58 required) and `UNSIGNED_GENERATIONS` (Video 5G/5.5G, Nano
  1G/2G: none required, following libgpod; pygpod 0.0.6 signs them with
  hash58 anyway, which the firmware ignores). `check_supported` runs in
  `ensure_sysinfo` before SysInfo is touched; anything else (Nano 5G hash72,
  Nano 6G+ hashAB, shuffles, older iPods) fails with "<model> isn't
  supported". `REPRESENTATIVE_MODELS` covers each supported USB product ID.
  Only the Nano 4G is tested on hardware. **HFS+ (Mac-formatted) iPods:**
  `dock_sync` reads their plays read-only (the Pi kernel has `hfsplus`),
  then fails with "Mac-formatted iPod (see guide)": a restore to FAT32
  would wipe unread plays.
- **No plan = no music changes (2026-10-23):** a fresh install has no
  `manifest.json` until its first prepare run *finishes* (hours for a big
  library). A sync before that used to apply `{}` as the plan and removed
  1238 of 1240 tracks from the Nano (plays were sent first; nothing lost on
  the server). Now `sync_player` only reads and sends plays when the manifest
  has no `tracks` key, and `apply_plan` raises on one.
- **Playlists re-adopted after a lost record (2026-10-23):** after the move
  to the Zero 2 W (fresh record), tracks were re-adopted by Navidrome ID but
  the 7 dock playlists were treated as "the player's own" and never updated
  (111 new songs missing from them). Worse, they were nearly *empty*: the
  morning's mass removal (1238 tracks) had emptied them, and nothing
  refilled them since, so the Nano had no working playlists all day.
  `sync_playlists` now adopts a playlist whose name matches a planned one
  and whose tracks are all the dock's - known to the record by dbid, or
  carrying a Navidrome ID (old hand-copied adoptions have no comment) - or
  that is empty (stock iPods can't make named playlists themselves);
  Rockbox: every line under `/MediaDock/`, or none. A playlist with any
  other track stays hands-off. The record copy on the player couldn't help:
  the new dock's first sync had already overwritten it. **Verified on the
  Nano 2026-10-23:** all 7 adopted; Favorites 701, the four Chillhop mixes
  188/184/184/164, DnB 95, Nostalgia 79 = the plan exactly.
- **Removals only for songs that left every target:** `targeted_ids` = ready
  tracks + manifest `skipped` (targeted but not cached right now), so a failed
  download or a full cache never removes a song from the player.
- **Dark mode:** `[display] theme = "dark"` / `"light"` (2026-10-23, user
  request); `invert = true` is the older spelling and still counts when no
  theme is set (`dock_status.dark_mode()`; the user's Pi config still uses
  `invert = true`, for a black PETG case). Inverts every rendered frame as
  the last step of `render()`. No extra e-ink wear (bistable; wear comes
  from refreshes, not colour). `dock_status` reads `[display]` straight
  from the config (`MUSICDOCK_CONFIG`, set in every unit), so screens work
  before server settings exist.
- **Check interval:** `[sync] check_interval_minutes` (1-1440, default 5;
  2026-10-23, user request) is how often the prepare timer runs. Only root
  can change the timer, so `musicdock-settings.path` (PathChanged on
  config.toml) starts `musicdock-settings.service` (root), which runs
  `dock_timer.py`: reads just that setting (invalid/missing = 5), writes
  `/etc/systemd/system/musicdock-prepare.timer.d/50-check-interval.conf`
  (empty `OnUnitInactiveSec=` first, or the values add up), daemon-reload,
  restart the timer - only when the value changed. install.sh runs it once.
  **Bug (found 2026-10-25):** an empty `OnUnitInactiveSec=` clears *every*
  trigger of the timer, OnBootSec too; after the next reboot no first run
  happened, so OnUnitInactiveSec (counted from a run's end) never fired and
  the dock stopped checking for ~2 days (`TimersMonotonic` showed only
  OnUnitInactiveUSec, timer "elapsed", NEXT "-"). The drop-in now sets
  `OnBootSec=1min` again; the text changed, so it's rewritten on the next
  run. Without sudo, a no-op config save (`: >> config.toml`) triggers
  musicdock-settings.path, which applies it.
  PathChanged firing on DockSetup.txt's atomic replace (rename) is
  unverified on hardware.
- **Removal grace period:** `[sync] removal_grace_days` (0-30, default 7). A
  track that leaves every target leaves the plan at once (so the next sync
  removes it from the player) but its cache file is kept that long
  (`retired.json`, `KeptTracks`); re-adding it reuses the file. Kept files are
  deleted oldest-first when the SD card is below 25% free or when they'd block
  new music (cache limit). An old format of a still-wanted song (e.g. .m4a
  after switching to MP3) is deleted at once.
- **Back to DOCK READY after a sync:** `dock_status.py --rest` swaps SAFE (and
  FAILED, on unplug only) for `idle` with "Last synced 3:02 PM (+79 -0, 5
  plays)" / "Last sync failed ...". Triggered by the udev `remove` rule for the
  USB disk (`musicdock-rest@unplug`, keeps the result up >= 60 s in case the
  player drops USB after eject) and a transient systemd timer 10 min after a
  successful sync (`musicdock-rest@timer`, SAFE only). Uses `--only-over`
  under the panel lock, so it never covers a new sync.
- **Wi-Fi indicator refresh:** NetworkManager dispatcher hook
  `pi/90-musicdock-wifi` (wlan0 up/down) starts `musicdock-wifi-refresh.service`
  (5s settle) → `dock_status.py --refresh`, which redraws a resting screen
  (`idle`, `safe`, `failed`) only if connectivity changed, keeping its original
  time (`--at`). Every draw saves its content args, `drawn_at`, and `wifi_on`
  in the state file for this.
- **Updating pygpod (2026-11-05; its author asked us to keep up, after 0.0.6 -> 0.2.3):**
  the docks install the version pinned in `pi/requirements.txt` (install.sh runs
  `pip install -r`, so changing the pin moves every dock at its next install/update).
  `scripts/test_pygpod.sh [latest|<version>]` runs the whole suite against a version in a
  throwaway venv (the Mac then runs the iPod tests too); `.github/workflows/tests.yml`
  does pinned + latest on every push and weekly, so a breaking release shows up first.
  To move: run it against the new version, compare on copies of real databases (the
  Pi's backups: `/var/lib/musicdock/backups/<GUID>/<time>/`; re-save unchanged must be
  byte-identical, new tracks' fields diffed), change the pin, deploy, sync a real iPod.
  The dock writes the iTunesDB itself (ipod_db) and uses pygpod for new tracks' mhits,
  play-count parsing, cover thumbnails (ArtworkManager) and model tables; private names
  it relies on: `_write_record`, `_parse_mhit`, `_read_scsi_serial`, ArtworkManager
  internals (0.0.6 compaction patch, skipped on 0.1+). **0.2.3 vs 0.0.6 on the real
  Nano/Classic databases:** reading and unchanged saves identical, cover formats and
  play counts identical; new tracks gain gapless data (pregap/postgap/sample count) and
  a correct date added (0.0.6 wrote UTC as local time: 8 h off). On 0.1+: no compaction
  patch (it left thumbnails unwritten), pygpod's `recover()` runs before a write sync,
  and a failed sync keeps the player's ArtworkDB (`restore_backup`).
- **pygpod on the Pi** lives in a venv: `/opt/songdock/venv`, root's (until 2026-11-02 `~/musicdock/venv`; created with
  `--system-site-packages` to use apt's Pillow/gpiozero; `pip install
  pygpod==0.0.6 mutagen==1.47.0`; mutagen 1.48.1 since 2026-12-18). Raspberry Pi OS blocks system-wide pip.
- **pygpod benchmark on the Pi Zero W (2026-10-16):** 82 tracks (810 MB) added
  to a fake iPod folder (`~/musicdock/bench-ipod`, SD to SD) in 18.2 min,
  13.3 s/track avg; ~6-8 s for tracks with <=1200px covers. Save and reopen
  0.3 s each at 83 tracks (signature valid); RSS 20-24 MB, peak 153 MB while
  decoding a 4000x4000 cover; no throttling. Big embedded covers dominate:
  4000px 87 s, 3000px 32-52 s per track (resized again for every track). The
  Nano's largest thumbnail is 240x240. Covers are now shrunk to 600px in the
  prepare job (60 of 82 shrunk; cache 773 -> 624 MB). Re-run with shrunk
  covers: 82 tracks in 7.8 min (5.7 s/track, slowest 6.5 s), peak memory
  28 MB. USB write speed to the real iPod not yet measured.
- **Flash-free progress updates:** repeated draws of the same screen are
  partial refreshes (only changed pixels, no flash), even from a fresh
  process: `draw_on_panel` writes the saved last frame
  (`/run/musicdock/dock_status.frame.png`: RAM, created at boot by
  `/etc/tmpfiles.d/musicdock.conf` from install.sh; next to the state file
  off the Pi; a reboot loses it, so the first draw is full) into the panel's old-image
  RAM (0x26), then `displayPartial`. Full refresh on a screen change, every
  `FULL_REFRESH_EVERY` (20) draws against ghosting, or when the frame is
  unknown (deleted before each draw, saved after, so a failed draw forces a
  full one). Progress redraws stay rate-limited to one per 30 s. Verified
  on the panel 2026-10-18 (no flash between progress updates).
- Panel access is serialized by `dock_status.panel_lock()` (flock next to the
  state file); the screen-state check and draw happen under it.
- **Generic music-folder players (2026-10-24, user: "super basic for
  cheap generic MP3 players"):** a drive with `MediaDock.txt` but neither
  `iPod_Control` nor `.rockbox`. `rockbox_handler` with `kind="generic"`:
  same `MediaDock/` files, `apply_plan(playlists=False)` (tagged playlists'
  songs still copied), no plays (`summary["plays_supported"] = False` ->
  SAFE shows "No play count - unsupported", `--no-plays`). Identified by
  `MediaDock/.musicdock/player-id` (`SD` + 14 hex), created only in write
  mode, since cheap players share USB serials; a read-only dock skips them.
  **Verified 2026-10-25 with a USB flash drive** (USB 0x55a9): no
  MediaDock.txt -> NOT SYNCED "No MediaDock.txt on this player", nothing
  written; with it -> 1454 tracks at ~1.4 s/track (vs 2.75 s to the Nano),
  no playlists. Test players were then deleted from the record (backup
  `dock.db.before-test-players-*`). **Hardware gotcha:** a bad plug-in
  (USB `error -71`) made the kernel disable the port
  (`usb1-port1/disable` = 1); nothing was detected until a reboot. Fixed
  by `dock_usbport.py` (below).
- `dock_artists.py` (2026-10-30, user request): one Artists listing per
  artist. The prepare job gives each song one artist and moves anyone else
  to the title ("(feat. X)", unless the title names them, e.g. a remix).
  **Rule (user's final call, same day; replaces an equal-partners exception
  for "Porter Robinson & Madeon"):** the album's artist, first name if it has
  several, without any feat. part (2026-11-06: "femtanyl feat. X" singles were
  their own listing; the album artist field loses it too, and the album's own
  credit is never a guest). Spellings differing only by a leading "The" are one
  artist, and the "The" one wins (2026-11-10: "Prodigy" from an album artist "Prodigy •
  The Prodigy" vs "The Prodigy"; `same_artist`); on compilations (album artist contains "Various") the first name
  in the track's credit. "Chillhop Music" is treated as an artist. `feat.`/
  `ft.`/`featuring`/`w/` always separate. A comma, `&` or `/` separates only
  with evidence: Navidrome's `artists` names a part separately or has `;`,
  or a part appears alone in the library. Without it the credit stays whole
  and goes in the manifest's `unsplit_artists`, shown in MediaDock.txt and
  musicdock-status. `artists` can't decide it alone: it often holds a whole
  credit as one name. Spellings differing only in case or punctuation take
  the most common. **`[sync] artist_aliases`** (user, 2026-11-04; `DockSetup.txt`
  `ArtistAliases=`, `;`-separated, replaces the list): `"other spelling = name"`, for an
  artist tagged two ways that the case/punctuation rule can't join (on the Classic: one
  artist also written in Japanese, listed twice). `apply_aliases` runs first, even with
  `primary_artist = false`: whole names only (case/punctuation ignored), alone or as one
  name of a credit, in artist, album artist and Navidrome's `artists`/`albumArtists`.
  Names only, no re-copy. `KEEP_NAMES` + `[sync] artist_names` (`DockSetup.txt` `ArtistNames=`, separated by `;`, replaces the list; 2026-10-31) are never split;
  `primary_artist = false` turns it all off. **`[sync] compilation_albums`** (user,
  2026-10-30; `DockSetup.txt` `CompilationAlbums=`): albums whose name
  contains the words list as one artist, ahead of the rules above, e.g.
  "Now That's What I Call Music", or "Chillhop Essentials = Chillhop
  Releases" to name it. Empty by default; the user's Pi has that Chillhop
  entry (27 albums, 720 songs). **`label:` entries (user, 2026-11-10: Chillhop albums
  not named "Essentials"):** "label:Chillhop = Chillhop Releases" picks albums whose
  record label or album artist has the words (whole words), and only compilations
  (flag, "compilation" release type, "Various Artists", or the label as album artist),
  so a label's single-artist albums keep their artist (`label_artist`). Labels come
  from getAlbum, kept in the plan's `album_labels` (one lookup per album). `fill_missing_names` makes
  title and artist follow the plan like the album, in the iTunesDB only (no
  re-copy); Rockbox re-tags. The album artist field itself is left alone.
  **On the Nano 2026-10-30** (first version): one sync renamed 345 tracks
  with no re-copy; albums stayed whole, guests show in titles.
- `dock_icons.py` (2026-10-26, user request): 22 px 1-bit icons as text
  rows ("#" = white), drawn for this project - a click-wheel player (stock
  iPod), beamed notes (Rockbox), a USB plug (generic) - in the top bar's
  right corner of SYNCING and PREPARE & SYNC (`--device
  stock|rockbox|generic`; `KIND_ICON`). The user's own icon images
  (tmp/, unknown licence) were replaced by these at their request, so
  nothing of unclear licence is published; also no Rockbox/USB logos. Text, not PNG: deploy.sh excludes *.png. dock_sync sets
  `PLAYER["kind"]` after mounting (the first "Mounting player" screen has
  no icon); dock_status keeps a sync screen's icon on redraws that don't
  pass `--device` (the prepare job's PREPARE & SYNC updates). The title
  is centred in the bar left of the icon (`title_room`): with the Pi's
  DejaVu Sans Bold, "PREPARE & SYNC" nearly touched it. **Previews on the
  Mac use a fallback font** (no DejaVu), smaller than the real screens:
  judge layouts from `--preview` renders made on the Pi.
- `dock_limits.py` (2026-10-26, user's thresholds): notes - 20k songs
  "Large library: syncs may be slower", 30k "slowdowns or crashes may
  occur", 45k (stock) "close to the limit"; songs = max(on the player,
  planned for it). **Cutoff:** `STOCK_LIMIT` = 47,000 - apply_plan stops
  adding once the stock iPod's DB holds that many (`not_added_limit`);
  stock iPods reportedly fail ~50k (user's web search), 47k = buffer. A
  stock iPod over 250 GB (`players.capacity`, recorded each write sync by
  `dock_sync.size_notes` from the mount's size) still on MP3 gets an ALAC
  suggestion only if `plan_bytes` x 3.3 fits in 80% of it (ALAC ~9x faster
  to convert, ~3.3x the size: copying/cache ~3x longer; 512 GB holds
  ~15-17k ALAC songs). Shown as warnings in the sync log, an "About this
  iPod" section in MediaDock.txt (`marker_text(notes=)`), and
  musicdock-status Problems.
  **Limits by model (user, 2026-11-09):** `MODEL_SONGS` (iFlash's compatibility table,
  the user's source of truth: ~20,000 for the 30 GB Videos, ~50,000 for bigger Videos and
  every Classic; nanos not listed) scales the warning/cutoff (90% / 94%: 45,000/47,000 or
  18,000/18,800); unlisted models keep 45,000/47,000. `players.model_source` (sysinfo /
  serial / guess / manual) says where the model came from; a USB-ID guess stays "guess"
  in MediaDock.txt and musicdock-status (`dock_players.model_text`) until `Model=` in
  DockSetup.txt (`ipod_handler.model_change` / `set_model`) sets it, only to a model with
  the same signature, database version, music folders and cover formats.
  **128 GB on a 6th-gen Classic (user, 2026-11-25, 0.8.0):** iFlash's same page: the 6th
  and 6.5th gen (B029, B147, B145, B150, B565, B562) address the disk with LBA28, so they
  "only show and use up to 128Gb"; the rest use LBA48. `storage_cap` = 2^37 bytes for those
  models when `model_source` is sysinfo/serial/manual; a guess or None (older records)
  caps nothing, because every Classic shares a USB ID (the user's 7th gen is recorded as a
  guessed xB029). `usable_free` replaces the handler's free-space reads (apply_plan): free
  below the cap = total used vs the cap, so a capped iPod fills to 128 GB and the rest is
  "player full". `storage_note` (in `player_notes`) warns when the storage is bigger, or
  says the model is a guess; `fit_note`/`alac_note` use the capped size. Filling under the
  cap doesn't place clusters under it (vfat allocates anywhere in a bigger partition), so
  the note says to restore in iTunes/Finder, which formats 128 GB.
- `dock_safehours.py` (2026-10-26, user request: "grab your iPod before a
  morning commute"): `[sync] safe_hours`, **default "07:00-10:00"** (user's
  choice; existing configs without the key get it too), "off" (or "") =
  none; may wrap midnight; DockSetup.txt `SafeHours=` (writes "off" when
  turned off, so the file says so). In the window: dock_sync's
  `safe_hours_now` runs before mounting - shows SAFE HOURS, doesn't mount
  (iPod charges, stays usable), schedules `dock_resync.py
  --after-safe-hours` with a transient systemd timer at the window's end
  (`schedule_after`: unit musicdock-after-safe-hours, RemainAfterElapse=no;
  "already exists" = scheduled). That mode re-plugs known iPods even with
  their disk up (never mounted), or puts DOCK READY over SAFE HOURS if
  none is docked. dock_resync defers its own requests in the window. A
  sync running when the window opens: `deadline` = next window start;
  apply_plan stops copying (`session["paused"]`), follow_plans stops
  following, the final pass still does playlists + the save; dock_sync
  schedules the after-job and shows SAFE HOURS ("Synced +N, rest after
  10:00 AM"). Prepare keeps converting (no iPod). Rockbox/generic: only
  the "don't start" part (no deadline in their copy loop). Not on
  hardware yet. A reboot inside the window drops the transient timer; a
  docked iPod then syncs at boot only after the window (the boot-time
  sync is blocked and reschedules).
- **SAFE HOURS with a player docked (user, 2026-10-31):** the window opening used to
  change nothing on screen unless a sync tried to start, so an iPod docked overnight
  showed DOCK READY. A finished prepare run now draws SAFE HOURS
  (`safe_hours_args`) if a player is connected, and DOCK READY once the window closes
  or the player leaves, so within one check interval. A run that fails early (server
  down) doesn't draw.
- `dock_restore.py` (2026-10-26, user request; ran on a wiped Nano 2026-11-01): a player
  holding fewer than `RESTORE_MIN` (500) songs of its plan and missing >= 500 starts a
  restore (2026-11-02: a grown plan on a well-filled Nano used to start one that never ended);
  a full player (`players.full`) ends it (restore.json next to the record: start
  time + songs then; survives reboots); it lasts until nothing is
  missing. Screens count songs on the player / whole plan: the sync's
  SYNCING detail becomes "On iPod 12,341/40,000: artist - title" and
  PREPARE & SYNC gets "On iPod n/N" (`--restored/--restore-total`).
  **RESTORING screen off (user, 2026-11-09: kept going wrong, not needed;
  the true count on SYNCING is what matters):** `dock_restore.SCREEN = False`.
  Its code stays (in DRAW_OVER, CONNECTING_OVER, usbport SHOW_OVER, REFRESHABLE):
  with SCREEN on, the prepare job draws RESTORING instead of PREPARING and DOCK
  READY, with "Preparing n/m" or "Next sync: +n" and the time left from the pace
  since the start (after 25 songs). The prepare job keeps the
  pending check on DOCK READY's arguments (`pending`), not the screen's.
  **The sync counts it after reconcile (2026-11-04):** `sync_player(on_reconciled=)`
  passes the songs really on the player; before, a wiped iPod still looked full in the
  record and no restore started. A restore shows SYNCING over a finished (`final`) run.
- **A failed sync (2026-11-04):** a run's failed last sync ends the run (else its
  "Synced n/37" showed on the next sync for `FINAL_FOR`). No restore from backup when the
  player can't be written (`ipod_handler.UNWRITABLE`: unplugged, or made read-only after
  an error; seen 2026-11-03, when the restore's own error replaced the real one); a
  failed restore never hides the error. FAILED shows `dock_sync.failure_text`: what
  happened + what to do (`--detail`, small line), e.g. "Player disconnected" / "Plug it
  in again to finish"; the dock's own messages pass through.
- **`server.type` (user, 2026-11-26: keep Navidrome a first-class choice, add generic
  Subsonic):** `"navidrome"` (default; a config without the line, i.e. every older one)
  or `"subsonic"` (Aurral and other Subsonic servers); `ServerType=` in DockSetup.txt.
  `dock_prepare.identify_server` pings at the start of each run: Navidrome answers
  `type: "navidrome"`, Aurral `type: "Aurral"` (3.1.0); `dock_config.type_mismatch` -> a
  log warning, and musicdock-status Problems (from the plan's `"server": {type,
  version}`). The run carries on either way. Most behavior adapts to what the server
  sends (missing release types/sample rates/labels), so the type mostly decides the
  iPod guide's tag advice (comment field on Navidrome, name elsewhere) and the check.
  `tests/test_server_types.py` runs the whole prepare job against a Navidrome-like and
  an Aurral-like fake. Wording is "the server" in logs/screens/guides; Navidrome is
  named only where it's about Navidrome. Placeholder password now "your-password"
  (the old "your-navidrome-password" still refused).
- **Same picture, other bytes (2026-12-14; `same_picture`):** Aurral sends an album's
  cover from one source, then another (500 vs 512 px, a slightly different crop and
  compression); comparing bytes, 12 albums went A, B, A in 2.5 weeks, each time
  re-embedding every cached song of the album (~0.4 GB a day of SD writes) and swapping
  the art on the iPod. A refreshed cover now keeps the stored image when a 16x16 RGB
  thumbnail of the centre square differs by <= 5 on average and <= 1 of its 768 values
  by over 24 (measured: same art <= 4.5 and 0; Monstercat covers differing only in
  colour and title 0.8%+ of values; greyscale alone couldn't tell those apart).
- **ID3 in front of FLAC (2026-12-13):** `sniff_suffix` skips ID3v2 tags (stacked too)
  before deciding; NOFX - Don't Call Me White (FLAC behind a 193 KB ID3 tag) was cached
  as raw FLAC named .mp3 and would have reached the iPod as a 0 s track.
- **Covers go into cached files once (user, 2026-11-26: "make sure this doesn't happen
  repeatedly"):** putting a cover in copies the whole file (the first pass, 759 + 952 + ...
  files over 3+ checks at 400 new covers a check, is ~40 GB of SD writes; one-off).
  Repeats are blocked three ways: Aurral's covers are byte-identical on every fetch
  (checked: 12 of 12 WebP, same hash as saved hours before), so the stale re-reads change
  nothing; `carries_cover` reads a file's tags and skips one that already holds the
  cover (a check cut off records nothing in the plan); a file that can't take a cover
  (not `COVER_EXTENSIONS`, or an error) gets `art_skipped` in the plan and is tried again
  only when its album's cover changes. Tests: `test_covers_go_in_once_and_never_again`
  and the three after it.
- **Aurral Flows settle before they change (user, 2026-12-14; `settle_flows`):** Aurral
  rebuilds its Flows each Sunday: emptied around midnight, refilled over ~9 h (2026-12-13);
  on 2026-12-06 the refill failed and they sat at 0-2 songs for a week (the dock took it
  as meant: no `listed` count, 3% of the plan). Now a Flow (`"flow": true`) keeps the
  last plan's `song_ids` until the server's new list has been unchanged for `FLOW_SETTLE`
  (12 h), or `FLOW_SHRINK_HOLD` (8 days) when it's under half the old size; `cache/
  flows.json` keeps {playlist: ids, since}. Meanwhile its old songs ride the unreadable
  path (skipped, files kept, `still=`), and new songs only that Flow wants leave the
  targets (not fetched yet). The user docks every couple of weeks: a day behind is fine.
- **Missing favorites (user, 2026-12-14; `keep_missing_favorites`):** the Dec 6 Flow
  rebuild deleted 6 starred songs (4 rated on the Classic); starring doesn't protect a
  Flow song on Aurral. A song in the last plan as a favorite ("starred" or "missing"),
  no longer targeted and on a player (`Record.songs_on_any_player`), is asked with
  getSong (<= `MISSING_CHECKS` 50 a check, after the rescan guard): code 70 = kept in
  `skipped` with sources ["missing"] and listed in the dock's playlist "Missing from
  <server>" (target `missing`, name from the ping's type); still there = the user
  unstarred it, let go; a network error = kept unlabelled. Back on the server under its
  ID: starred again (only ever adds); under another ID (same artist + title, length
  within 2 s, in the targets): the new copy replaces it. The 6 from Dec 6 were seeded by
  hand into the plan (they had left it before this was built).
- **Unreadable playlists (user, 2026-11-28: "treat it as unreadable"; `keep_unreadable_
  playlists`):** Aurral after a permissions change let clients browse but not play or
  download (download = HTTP 500, which the dock already treats as "unreachable": batch
  stopped, songs kept); New to You listed 30 songs and returned none, and the rescan
  guard's playlist rule held every change for 18 h, set to give up (and take its songs
  off the iPod) at 24 h. Now a playlist with `listed` but no songs keeps its last
  plan's `song_ids` (marked `"unreadable"`), its songs not otherwise targeted go into
  the plan's `skipped` (kept on players, cache files kept by song ID, never retired),
  they're excluded from `follow_new_ids` (`still=`: a same-named new song would
  otherwise take their place), and the run carries on. No time limit. The guard keeps
  only the "over half the plan gone" rule (kept songs count as there).
- **Rescan guard (user, 2026-11-26; `dock_prepare.check_shrink`):** found on the real
  Navidrome mid-rescan (music folders changed): getPlaylists/getPlaylist kept each
  playlist's `songCount` (e.g. 1605) but returned 0 entries, and getStarred2 nothing; a run
  would have planned an empty iPod. After `follow_new_ids` (so a server move passes), the
  run raises `HeldBack` (a `PrepareError`; main logs a warning and exits 0, not failed)
  when a playlist has `listed` (its songCount, now kept in the plan's playlist records)
  but no songs, or more than `SHRINK_SHARE` (half) of the last plan's songs (tracks +
  on_player + skipped, if >= `SHRINK_MIN` 100) are gone. Nothing changes; `cache/
  shrink.json` keeps since/until/why (musicdock-status Problems shows it). Still so after
  `SHRINK_HOLD` (24 h) = taken as meant, the run carries on; the file goes once the
  answer is normal. albums.json is now saved after the check (a rescan's empty favorites
  would have cost a re-read of every album). `tests/test_rescan_guard.py`.
- **Aurral fixes (2026-11-26):** `safe_name`: cache names over `MAX_NAME` (230) get the
  ID's start + a SHA-1 (Errno 36 on 255-byte names; names that fit unchanged).
  `sniff_suffix`: a download whose first bytes aren't the listed format (Aurral listed
  2 FLACs as MP3; mp3gain refused them) is skipped (`WrongFormat`, error False) and its
  real format kept in `cache/formats.json`, applied by `correct_formats` next run.
  `match_renamed` (last pass of `match_new_ids`): same title words any order, one
  artist's words inside the other's, unique by name on both sides, then length within
  2 s and a target in common; on the real 21 re-matched songs: 10 followed, all right.
  `probe_audio` (ffprobe) gives the sample rate for ALAC when the server has none.
  `add_server_cover` runs `normalize_cover` first (WebP -> JPEG).
- `dock_sdcard.py` (2026-11-26, user request; core, stdlib only): **SD card failing
  warning.** `dock_usbport.check` (root, every 30 s) passes it the new kernel lines:
  errors naming `mmcblk0` (I/O, `error -110`, recovery failed, `EXT4-fs error (device
  mmcblk0...`, remount read-only; never `mmc1` = Wi-Fi, nor bare `mmc0` timeouts), plus
  ext4's `errors_count` (kept in the superblock: survives restarts) and a read-only root,
  each counted only when new (a failing card isn't written every 30 s). Kept in
  `/var/lib/musicdock/sdcard.json` and `/run/musicdock/sdcard.json` (RAM, for a card that
  can't be written), tied to the card's CID (a new card starts clean); `dock_sdcard.py
  --ok` (sudo) clears it, keeping counted ext4 errors behind it. DOCK READY shows
  "SD card failing: replace" white on black in place of the IP (`--sd-warning on|off`
  fakes it for previews); `--refresh` redraws when it comes or goes; musicdock-status
  lists it first in Problems. Only DOCK READY shows it (other resting screens return to it).
- `scripts/backup_dock.sh` (2026-11-26, user: no budget for a new card): pulls a
  `.tar.gz` over SSH to `~/SongDock-backups` (mode 700, newest 30): config `*.toml`,
  `/var/lib/musicdock/*.json`, cache `*.json`, and the record via SQLite's backup API
  (copied in the Pi's /tmp = RAM). `--install` = launchd agent `com.songdock.backup`,
  hourly (`StartInterval`; user, 2026-12-14: a closed laptop on battery ran it in a
  short dark wake and slept mid-copy, 6 of 18 days): a scheduled run exits if today's
  backup exists, skips on battery (logged once a day), copies under `caffeinate -s`
  (AC only), SSH `ServerAliveInterval` 15 x 4; it runs a copy in `~/Library/Application
  Support/SongDock/` because launchd jobs can't read ~/Documents (TCC: "Operation not
  permitted", exit 126). Shipped in releases. Restore steps in INSTALL.md "Backups".
- `dock_wifiprefer.py` (2026-10-26, user request, after the dock sat on
  the far fallback network for ~14 h at 0.15 MB/s): NetworkManager joins
  the best saved network but never leaves a working one. Root timer
  `musicdock-wifiprefer.timer` (OnBootSec 10 min, every 5 min,
  `LogLevelMax=warning`): if a saved, autoconnecting profile with a higher
  `autoconnect-priority` than the active one is visible at signal >= 40
  (`--rescan auto`), `nmcli connection up` it; never during a sync; on
  failure rejoin the previous one and skip that profile for 30 min
  (/run/musicdock/wifiprefer.json). Leaves an unknown active profile or no
  connection to NetworkManager. Parses `nmcli -t` with escaped colons
  (`split_terse`). System python3, stdlib + dock_wifi. Dry run on the Pi
  2026-10-26: on the preferred network picks nothing; from the fallback
  it'd pick the preferred one.
- `dock_usbport.py` (2026-10-25, user request): `musicdock-usbport.timer`
  (root, every 30 s, `AccuracySec=5s`; `LogLevelMax=warning` keeps
  systemd's start/finish lines out of the journal) reads new kernel
  messages (`journalctl -k`, cursor in `/run/musicdock/usbport.json`).
  After "usbN-portM: attempt power cycle" / "unable to enumerate USB
  device" with no "New USB device found" / "USB disconnect" for 60 s, and
  no sync running, it shows `usbstuck` (USB NOT WORKING, "Restart the
  dock"; only over resting screens, once per failure; boot's --force
  replaces it). **Detection only, by user decision ("I don't want to risk
  crashes"):** unbinding + rebinding dwc_otg to revive the port **crashed
  the kernel** (NULL pointer dereference in dwc_otg_driver_remove, 6.18,
  Zero 2 W; USB gone until a power cycle). Never reset the controller.
  Also: the port's sysfs `disable` reads 1 whenever nothing is plugged in
  on dwc_otg (0 once a device is configured), so it can't show a dead
  port. System python3, stdlib only. **Wi-Fi watch (user, 2026-11-11):** the same run
  restarts the dock when the Wi-Fi chip's firmware has timed out (`brcmf ... -110`) for
  `WIFI_DEAD_FOR` (3 min) and still is, never during a sync or an update, at most once
  an hour (`/var/lib/musicdock/wifiwatch.json`). Seen 2026-11-10 23:32: "mmc1:
  Controller never released inhibit bit(s)", then timeouts every 6 s, offline 31 min
  until a power cut. install.sh also turns Wi-Fi power saving off (NetworkManager
  `wifi.powersave = 2` + `iw`), a known trigger on the BCM43430.
- **`[device] flac` (2026-10-24, user request):** default true; only used
  with `type = "rockbox"`. false = `dock_prepare.format_mode` returns
  `rockbox_no_flac`: FLAC -> `convert_to`, everything else (Ogg/Opus/MP3)
  as-is. Changing it renames cache files (`f.flac` <-> `f.mp3`), so the
  existing old-format handling swaps them. `DockSetup.txt` `FLAC=yes|no`
  (accepted on a stock-compatible dock too, noted "used once the dock is
  Rockbox-only").
- `tests/`: `python3 -m unittest discover -s tests -v`. **On the Pi** /tmp is
  a 208 MB tmpfs and the handler keeps `FREE_SPACE_MARGIN` (200 MB) free on
  a player, so the handler tests' fake iPods (in /tmp) need /tmp nearly
  empty: a stray 10 MB file there made 40 of them fail as "player full"
  (2026-10-26). **Tests never touch a live dock's state (2026-11-04):** they used
  to read and rewrite /run/musicdock's progress files on the Pi (a real prepare
  run failed 4 sync tests). `tests/isolate_state.py` sets `DOCK_STATE_FILE` to a
  temp folder, and `dock_progress.folder()` puts it first; a new test module that
  runs prepare/sync code must import it (after `dock_paths`).
  **A write sync's temporary files go in `work/<GUID>/tmp` (2026-11-29):** pygpod
  spools each new cover's thumbnails (~0.35 MB on a Classic) until the next save, in
  `tempfile`'s folder; /tmp filled after 611 new singles on the Classic ("No space left
  on device", 22 min into an hourly save interval). `ipod_handler.use_temp_folder`.

## Development workflow

- Develop and test on the Mac. Use a folder or USB stick as a fake device, a
  sample `.scrobbler.log`, and `--preview` for screens.
- Deploy to the Pi with `rsync` or `scp` over SSH (key-based login).
- Test only hardware-specific behavior on the Pi: USB detection, mounting, the
  panel.
- Python only on the Pi. It's ARMv6, so avoid dependencies without armhf/ARMv6
  builds. Prefer `apt` packages: `python3-pil`, `python3-spidev`,
  `python3-gpiozero`, `ffmpeg`.
- udev only *triggers* a systemd service. Never do long work inside a udev rule,
  because udev kills it.

## Phase 4 plan: stock iPod sync (agreed 2026-10-16)

The user's priorities: **plays are always logged, and the dock always knows
what is and isn't on the iPod.**

- **How plays map to songs:** `Play Counts` entry #N → track #N in the
  *current* `iTunesDB` → its `dbid` (64-bit persistent ID, set when the dock
  adds the track and kept by pygpod across rewrites; `ipod_path` as a
  cross-check) → the Pi's table → Navidrome song ID. `track_id` and position
  are not stable; titles aren't unique; a file hash can't match the server's
  FLAC. The iPod logs a count plus the *last* play time only, so repeat plays
  between syncs get approximate times.
- **Pi database: SQLite** (`sqlite3` is in the standard library; transactions
  survive power cuts), in `/var/lib/musicdock/`. Tables:
  - `tracks`: iPod FireWire GUID + `dbid` + `ipod_path` → Navidrome ID, plus
    MusicBrainz recording ID (when tagged) and artist/album/title/track/
    duration, encoding, date added, and present/removed state. The extra
    fields let the dock re-find a song if Navidrome's ID changes (the server
    owner may move files). Keyed by GUID so each player has its own map.
  - `pending_plays`: Navidrome ID, play time, sent state (the queue above).
- **iPod-side backup of the mapping:** also store the Navidrome ID in a
  non-displayed field of each track record (the comment field is a
  candidate - test that the Nano doesn't show it), so a lost SD card can be
  rebuilt by reading the iPod.
- **Reconcile at every sync**, before changing anything: compare the iPod's
  actual `iTunesDB` and `Music/` files with the `tracks` table. Missing tracks
  are marked removed; tracks the dock didn't add are left alone and logged;
  files with no DB entry (orphans) are reported and removed.
- **Order of a sync:** reconcile → copy and parse play data → queue plays
  (fsync) → upload what can be sent → back up `iPod_Control/iTunes/` → open
  with pygpod (deletes `Play Counts`, already queued) → remove tracks that left
  the targets (`delete_file=True`) → add new tracks → save → unmount.
- **Resumable long syncs:** (2026-10-26, replacing saves every 25 tracks)
  the DB is saved at the end of a sync or after `SAVE_EVERY` (60 min) of
  copying - a save rewrites the whole DB, ~1 min at 40,000 tracks (user:
  "it's relatively safe to assume the iPod will not be intentionally
  removed early"). Each copied file goes into the record's `copied` log
  first (path, Navidrome ID, plan entry); after a crash the next sync's
  reconcile re-adds logged files the DB lacks (`readd_copied`,
  `StreamDatabase.add_existing`: no re-copy) instead of deleting them as
  orphans. Tracks are recorded present only after a save has them
  (`apply_plan`'s `pending`; `sync_playlists` sees them too). After each
  save `refresh_backup` makes the backup that saved state (DB from the
  Pi's copy; play files the save merged are dropped from it), so a later
  failure restores to the last save, not the session start. Progress on the `syncing`
  screen: `Copying 12/72: Artist - Title`.
- **Before every save:** confirm `requires_hash` / HASH58 and the GUID (else
  pygpod writes an unsigned DB the iPod rejects); start artwork IDs at 100.

## Requirement: resilience without a mirror (2026-10-16)

The player's storage may exceed the Pi's (e.g. 200 GB of music on a 512 GB
iPod vs a 64 GB SD card). The dock must still be able to **rebuild a wiped
or reset player completely**. Wipes are rare, so a multi-day rebuild is
acceptable; a normal sync over ~50 GB is unlikely but must work.

- **Source of truth is Navidrome**, not the Pi's files: what the player
  should hold = its targets (starred + tagged/configured playlists). The
  cache is a speed-up; the Pi's SQLite record adds mappings and pending
  plays. A rebuild needs only Navidrome + the targets.
- **Hybrid cache (built 2026-10-23):** mirror every targeted track while it
  fits under `max_cache_gb` / 80% of the card. When over, evict only songs
  `Record.songs_on_every_player()` shows **present on every player** the
  record knows (DB saved), in the encoding the plan wants (an older one
  needs the new file to be replaced), largest first. Eviction happens only
  to make room for a song a player lacks, never for another held one (no
  churn). **A dropped song stays dropped (2026-12-18):** a held song the last plan
  listed in `on_player` isn't fetched back when room frees up (it was: the same
  ALACs downloaded and converted up to 6 times a week, ~5.6 GB of SD writes); it
  returns only if a player lacks it. So the cache no longer refills to a raised
  `max_cache_gb` with songs it once dropped. Held songs without a cache file are listed in the manifest's
  `on_player` (full entries, no `file`): `targeted_ids` keeps them on the
  player and `apply_plan` still applies name/genre fixes to them. A reset
  or newly added player holds nothing, so nothing is evicted until it's
  rebuilt. An unreadable record = nothing held (the cache just stops
  filling). Eviction is about efficiency, not safety: Navidrome has every
  song, so ignoring a player only costs re-downloads if it docks again.
  **A full player no longer blocks eviction (user, 2026-10-30):** a final
  sync that left songs or swaps out for lack of room (or hit the 47k limit)
  sets `players.full`; `songs_on_every_player` ignores such a player while
  another has room. **Every player full (2026-11-02):** nothing is evicted
  (`Record.every_player_full`, prepare's `players_full`): the Nano lost one cached song per
  check to songs it couldn't take. DOCK READY then says "Player full: n waiting"
  (`--player-full`), and `has_pending` doesn't count those adds, so a docked player isn't
  re-plugged for them (removals and swaps still are). The next sync with nothing left out clears it, and
  prepare fetches again what it lacks.
  **Eviction order (user, 2026-10-30):** songs not played in `[sync]
  recent_play_months` (default 3, 0 = ignore; `RecentPlayMonths=`) go first,
  then largest first. Last played = the later of Navidrome's `played` and the
  record's plays. Only the cache copy goes: songs stay on the players.
- **What a single is (user, 2026-11-16; `dock_artists.is_single`, for both groupings below):**
  1. the release's own type (`releaseTypes`, MusicBrainz tags): "single" = yes at any length,
  ep/album/compilation/... = no (remix albums stay albums); 2. untagged: every title the same
  after `base_title` strips version parts (remix, mix, edit, instrumental, VIP, feat. ...), or the
  release named after its tracks ("A / B"); 3. else <= `[sync] singles_max_tracks` (default 1;
  `SinglesTracks=`). Chosen over a "remix in the title" rule, which would pull a bonus remix out
  of a normal album. Checked on the user's releases (Cat Mall, Icarus, WWW tagged single;
  Virtual Paradise, Holic, Black Mamba EP tagged ep; Dreamfields one song; Forgive Me Please three
  songs). `release_shapes` looks up releases with <= 12 plan songs (getAlbum; album_info keeps
  `_titles`), kept in the plan's `release_shapes` (`SHAPE_VERSION`). Every plan song of a single
  moves together. Hand-made configs (tests) default to 1.
- **Release types from MusicBrainz (user, 2026-11-25):** Aurral sends no `releaseTypes`
  at all, so `is_single` fell back to track counts (DRESS TO IMPRESS, Forever Young: singles
  of several versions, never grouped). `release_shapes(type_fetch=)` asks
  `dock_lookup.release_group_types` for a release the server gives no type: the release group
  named in Aurral's album ID (`album:release-group:<mbid>`), else the album's MBID (a release)
  -> its group. Behind `genre_lookup` (the outside-lookups setting); <= `MAX_TYPE_LOOKUPS`
  (200) a check; answered shapes keep `"asked": True`; a failure keeps last run's shape.
  `SHAPE_VERSION` 2 made every shape be looked up again once.
- **Album covers from the server (user, 2026-11-25):** a song shows its album's cover (a
  single on an album: the album's; a single on none: its own release's), and a cover changed
  on the server reaches the player. Aurral gives every song its album's `coverArt`, but its
  files carry whatever release they came from (RAVEPOP's 10 had 5 covers, mostly another
  single's). `album_cover_id`: the song's coverArt when it isn't its own (Navidrome's
  `mf-<song id>_...` is the file's own: unchanged there). `album_art` fetches each once into
  `cache/covers/<art>.jpg` (`normalize_cover`: <= 600 px JPEG, server bytes kept when already
  one, so the hash is stable), `cache/covers.json` (not the plan: its times would rewrite the
  plan every check) remembers them, and the stalest 20 (or 1/40) are fetched again each check:
  a server can't say a cover changed. Cached files get it embedded (`embed_cover`, tmp copy +
  swap; new conversions as they're made); the plan's `art` = what the file carries (`on_player`
  entries: what they should show). **Stock iPods:** the record's `tracks.art` says what each
  shows; `apply_plan` swaps others in place (`StreamDatabase.replace_artwork`: old image freed
  once unused, shared per album as before), recorded at the next save. Rockbox/generic: new
  copies get it, files already there keep theirs.
- **Singles albums (user, 2026-10-31):** `dock_artists.group_singles`: an artist with
  `[sync] singles_album_min` (default 4, 0 off; `SinglesAlbum=`) albums whose real track count
  is 1 (`album_song_counts` in the plan) gets them as "<Artist> Singles", after the genres. Names
  only, in the iTunesDB, no re-copy; tracks sort by title. Art isn't shared in an album named
  "... Singles". Rockbox keeps each in its own folder (`folder_album`, cover.jpg is per folder).
- **Playlist singles (user, 2026-11-10):** `[sync] singles_tag` (default `#singles`, ""
  off; `SinglesTag=`): a playlist with it in its comment syncs, and each of its songs
  that is the only song of its album in the plan goes in "<Playlist> Singles" (album
  artist "Various Artists"; first playlist by name if in two; "<Artist> Singles" always
  wins, user: the playlist album only tidies the Albums menu), `dock_artists.
  playlist_singles`, names only. `[sync] playlist_prefixes` (e.g. ["MixSync:"], a sync
  tool's prefix; "M:"-style initials stay) come off playlist names on the player
  (`player_playlist_name`; the plan's `target` keeps the server name, so the player
  renames its playlist instead of adding one). A second song of the album in
  the plan sends it back. Albums ending " Singles" list by title on the iPod
  (`ipod_db.sort_order`) and never share covers. Can't equal `playlist_tag`.
  **Every synced playlist by default (user, 2026-11-25):** `[sync] playlist_singles`
  (default true, `PlaylistSingles=`; hand-made configs without the key: off) marks every
  tagged or configured playlist "singles", no tag needed (Favorites never). false = only
  `singles_tag` playlists. On the Classic's Navidrome plan it changed nothing (its lone-song
  playlists already had #singles); it's for Aurral, whose playlists can't get comments in its UI.
- `dock_share.py` (user, 2026-10-30): `musicdock-status --share`, for bug reports and
  friends helping out; prints only, sends nothing. A fixed list of facts (add new
  settings to `SHARED_SETTINGS` on purpose); error lines lose library names, then
  `scrub` removes server, sign-in, Wi-Fi, player and playlist names, IP/MAC/GUID, home
  paths. Speeds come from new log lines (`Conversion:`, `Copied ... MB in`).
- `dock_update.py` (user, 2026-10-30): root timer, every 15 min; GitHub at most
  daily. Higher version: `install_after` = now + 4 h in
  /var/lib/musicdock/update.json, shown on DOCK READY (`--update-note`, added by
  the prepare job; a find starts a prepare run) and musicdock-status. Then installs
  when no USB storage or Apple device is connected and no sync or prepare is going
  (user's rule; replaces waiting for safe hours). **Signed releases:** OpenSSH's
  `ssh-keygen -Y` (no new software; verified Mac to Pi, tampered file refused).
  Private key ~/.ssh/songdock-release, on the Mac, with a passphrase; public in
  `pi/release_signers` as `songdock-release <key>`, shipped in the package, so the
  dock's installed code decides what it trusts. `make_release.sh` signs; upload
  `.tar.gz` and `.tar.gz.sig`. To change keys: list old and new in a release signed
  with the old one. If the key is lost, the next release is installed by hand.
  Install: verify, unpack to `<app>.new`, version inside must match; mask
  `musicdock-sync@.service` (--runtime), stop the prepare timer, swap folders, run
  install.sh with SUDO_USER = the folder's owner; failure swaps back and reruns the
  old installer. No `release_signers`, or auto_update false: only announces. The
  developer's Pi has auto_update false: deploy.sh runs ahead of releases. `mask
  --runtime` on a template and a real install are not yet tried on hardware.
- **iPod ratings (checked 2026-10-31):** only byte 0x1F of each mhit (0-100, steps of
  20), arriving via `Play Counts` (entry offset 12; 0 = unchanged). `iTunesControl` is
  20 MB of zeros and `Extras.itdb` only empty Genius tables. Every sync logs
  `Ratings: n rated songs...` (`log_ratings`). Verified on the Nano the same day: 5 and 4
  stars given by hand arrived after a re-plug. **Favoriting (user):** `[sync] favorite_rating`
  (default 4, 0 off; `FavoriteRating=`), passed in the plan. `Record.note_ratings` keeps
  `rated_favorites`: a song at or above it is queued once; only dropping below allows
  another. Sent with `star` by the sync and every prepare check. Stock iPods only.
  **Only ever adds (user):** no code may send `unstar`; a test fails if any does. A song
  already a favorite (the plan's "starred" source, song or album) gets nothing sent.
  **Flow songs bring their album (user, 2026-11-25):** a song rated from an Aurral Flow
  (playlist ID `flow:...`, marked `"flow": true` in the plan by `dock_prepare.flow_mark`)
  also gets its album starred, so the whole album syncs. `[sync] favorite_flow_albums`
  (default true, `FavoriteFlowAlbums=`; the plan carries it). `ipod_handler.flow_songs` ->
  `rated_favorites.with_album`; `dock_plays.star_album` reads the album from getSong (no
  album ID: the song alone) and stars it before the song, so a network failure keeps both.
  **On-The-Go favorites too (user, 2026-11-26):** a song in an On-The-Go list
  (`OTGPlaylistInfo`, and lists saved from it, `_1`, `_2`...) counts like a rating at the
  favorite level (`[sync] favorite_on_the_go`, default true, `FavoriteOnTheGo=`; the plan
  carries it; hand-made configs: off). Kept out of `low` while in a list, so it isn't
  re-sent each sync. **Lists stay on the iPod (user's choice over clearing them like
  iTunes) and must follow every DB rewrite:** their entries are track-list positions, like
  Play Counts. `ipod_db.OnTheGo` reads them as (dbid, comment) when the DB opens; `save()`
  rewrites them after the rename (a song gone from the iPod leaves the list; a swapped one
  is followed by its comment). `iPod_Control/musicdock/otg.json` (file sha256 -> songs) is
  written before the rename, so a cut between the two writes still reads right.
- **Making room on a full player (`dock_room.py`, user, 2026-10-30):** new songs
  that don't fit push off the oldest songs, just enough, and never one dated
  within `recent_play_months` (date = latest of last play, added to the player,
  a playlist holding it changing; favorites have no date of their own). Not
  enough = PLAYER FULL (`nospace`). `make_room` (default **off**, user's call before 0.7.2: removing music should be a choice; `MakeRoom=`). **Experimental (user, 2026-11-26):** no good way to fill an iPod for a test, so it's marked experimental in README, INSTALL and the iPod guide and off the 0.8.0 list. Removed
  songs stay in the plan, listed in `room_removed` with their iPod counts: they
  count as held, return only into free room (counts restored) or as new songs
  once their date is recent. Format swaps never push songs off. Dates live in
  cache/song_dates.json, not the plan; no file = nothing removed. Playlist dates
  are when the dock saw the song list change: Navidrome's `changed` moves on
  every read of a smart playlist. Not on hardware yet. **By album (user, 2026-11-01;
  built 2026-11-04):** `[sync] make_room_albums` (default true; `MakeRoomAlbums=`;
  the plan carries `make_room_albums` only with `make_room`): a song's date is its
  album's (newest of the album's songs in the plan, `Rules.date`; `Rules.added` from
  the record's `added_at`), only whole albums go (`dock_room.choose` groups for
  `pick`; an album with any song not allowed to go stays), and a recent play brings a
  removed album back whole. Album = `dock_room.album_key`: album artist + `folder_album`
  or `album`, case ignored, so "<Artist> Singles" songs stay apart. **Logged and brought back (user,
  2026-11-04):** MediaDock.txt lists songs taken off (`Record.room_removed_songs`,
  `dock_setup.removed_lines`). A song taken off that's played again in Navidrome's own
  apps (its `played` date, via the dates file) is "coming back" (`dock_room.coming_back`):
  +adds on DOCK READY, and `dock_prepare.played_again` (only newly recent songs,
  cache/coming_back.json) makes the run ask a docked iPod to sync.
- **Songs too big for the cache (2026-10-26, user: "people do some crazy
  things"):** a run stops at the first song that doesn't fit, so one that
  can't fit even in an emptied cache would block everything after it
  forever (tiny SD card, long FLAC mix; a conversion reserves 2x the
  size). `cache_room` = min(max_cache_gb, 80% of the card - everything
  else on it); songs over `MAX_FILE_SHARE` (half) of it are skipped
  ("too big for this dock's cache", error False: they stay on players)
  and the run carries on. Logged at info (it repeats every run). Docs: 8
  GB card works (~3 GB of cache), 4 GB doesn't (system ~3 GB).
  **Memory isn't a song-size problem:** downloads stream in 64 KB chunks,
  ffmpeg streams, copies stream, mutagen touches tags only. The memory
  risk is decoding a huge embedded cover (~10 bytes/pixel; JPEGs use
  `draft`, other formats decode in full). `shrink_cover` removes a cover
  over `max_cover_pixels()` (a quarter of RAM / 10 B: ~10 MP on a Zero;
  three conversions may decode at once) and returns "none", so the caller
  embeds Navidrome's 600 px cover. Residual: mutagen still reads a huge
  cover's bytes (not its pixels) into memory.
- **Rolling batches for big jobs (built 2026-10-23):** missing songs are
  fetched in priority order (songs the player lacks first; among them
  playlist songs before starred-only ones; held songs last, while room
  lasts). The prepare job fills the cache and writes the plan; the auto
  re-sync syncs the docked player; the next prepare run (5 min later)
  evicts what was just copied and fetches the next batch. A prepare run
  waits for a running sync before it *starts*.
- **Concurrent batches (2026-10-23, user request):** within a run, every
  `[sync] sync_batch_size` (default 25; 0 = off) newly prepared tracks,
  `hand_over()` writes an interim plan (`build_manifest(waiting=True)`:
  ready tracks + every not-yet-prepared song in `skipped` as "waiting to be
  prepared", so the sync removes nothing) and `on_batch` asks for a re-sync
  of a docked iPod; conversion carries on, so USB copying overlaps
  conversion (today's 903-track run: ~3 h conversion then ~2.75 h copying,
  one after the other). Only with 2+ CPU cores (`os.cpu_count()`; on a
  Zero W a sync would just slow the one core). A batch that finds a sync
  still running skips the request; the end of the run waits for the
  running sync, then asks, so the last tracks aren't stranded. The final
  plan always replaces an interim one. Skipped batches combine by
  themselves: every plan lists everything ready, and a sync copies all of
  it that's missing. **No idle gap:** as a sync ends, `dock_sync.
  ask_for_followup` asks for the next one if the plan on disk is newer
  (`generated` differs) than the one it applied and has changes for this
  player - only then, so a full player or missing file never loops - and
  `dock_resync` now waits up to `SYNC_END_WAIT` (120 s) for that sync to
  end instead of skipping at once (unit timeout raised to 5 min).
  **Verified on hardware 2026-10-23:** 47 tracks; batch 1 (25) handed over
  at 13:25:52, synced 13:25:55-13:29:17 while the other 22 converted
  (done 13:29:58), final sync of 22 done 13:31:54, removed 0 both times.
  The follow-up path wasn't needed (batch sync ended before the run).
- **PREPARE & SYNC screen (`prepsync`, 2026-10-23, user design):** while a
  batch sync copies during a prepare run: header PREPARE & SYNC (inverted),
  "Converting done/total", "Synced n/to-copy" (to-copy also counts songs reused from the cache; the batch count is kept but not shown, user 2026-10-23), "Do not remove ·
  time", bar = (converted + synced) / (2 x total). `dock_progress.py` keeps
  one JSON per writer in /run/musicdock (prepare: run id, started/total,
  batches, pid; sync: copied so far this run, syncs), and a run only counts
  while its prepare pid is alive (cleared in a `finally`). The sync draws
  it from its copy step instead of SYNCING; the prepare job redraws it
  (only over prepsync, 30 s rate limit) to keep the conversion count
  current. Treated like SYNCING everywhere: in SYNC_SCREENS (prepare
  screens never cover it), dock_boot turns a leftover one into "Sync
  interrupted by restart", not in CONNECTING_OVER.
  Tested end to end (`test_player_bigger_than_cache_fills_over_several_syncs`);
  not yet on hardware with a full cache. Not built: a `Restoring 12,340 /
  40,000` screen (the sync shows `Copying n/N` per batch).
- **Reset detection:** if every known track is missing at once, log "player
  appears to have been reset" and rebuild, instead of 1,000s of removals.
- **SysInfo recovery:** a reset wipes `SysInfo`, and pygpod then writes an
  unsigned DB. Store each player's model number in the record (keyed by
  FireWire GUID) once known, and rewrite `SysInfo` when it's missing.
- **Back up the record:** copy the SQLite DB (small) onto the player at each
  sync, and keep the Navidrome ID in each track record (see Phase 4 plan), so
  either side can rebuild the other if one is lost.
- **Throughput:** Wi-Fi ~2-4 MB/s (estimate; 200 GB ~15-30 h); **USB to the
  Nano measured ~1.3-1.5 MB/s effective** (first full sync; the Nano reports
  its write cache disabled, and the vfat mount uses `flush` - try without
  `flush` on a later sync and compare), so 200 GB of copying ~40+ h.
  FLAC->MP3 conversion was the bottleneck on the Zero W (~song length per
  track, ~60 s per audio minute: 200 GB of FLAC ~20 days).
  **Measured on the Zero 2 W (2026-10-23, 903-track run, 3 workers):**
  - Per ffmpeg: **9.6 s per minute of audio** (6.2x real time).
  - Whole job (3 workers, downloads/covers overlapping): **3.7 s per minute
    of audio**, i.e. 16 audio min per wall min = 87% of 3x ideal; ~16x the
    Zero W. Short tracks make track counts misleading: measure audio
    minutes (start = journal `Converting <label>`, end = cache file mtime,
    length from the MP3; script kept on the Pi as `~/convrate.py`).
  - Rate fell ~18% (17.4 -> 14.2 audio min/min) on large FLACs (Pendulum,
    40-60 MB each: slower downloads and decodes).
  - 200 GB of FLAC (~35,000 audio min) ~1.5 days of conversion.
  - **USB copy to the Nano on the Zero 2 W (2026-10-23, auto re-sync after
    the run):** 902 tracks / 5.41 GB in 41 min (11:31-12:12) = **2.75
    s/track, 2.2 MB/s** (USB measured 1.7 MB/s instantaneous) vs ~11
    s/track, 1.3-1.5 MB/s on the Zero W: most of the Zero W's time was CPU
    (pygpod DB + artwork), not USB. So on the Zero 2 W conversion is the
    bottleneck again (200 GB: ~26 h copying vs ~36 h conversion), and with
    concurrent batches copying adds almost nothing.
  - ~50 C with a heatsink, never throttled; downloads ~2.5 MB/s on a good
    Wi-Fi network.
  - Memory with `limit_malloc_arenas()`: the job (RSS + swap) held ~75-100
    MB for 300+ tracks (vs ~230 MB RSS and OOM at 116 before), rose to
    ~120-150 MB during the large FLACs (~track 330) and then **stayed flat
    at ~135-150 MB to the end** (903 tracks, 2 h 52 min, finished 11:30;
    1292/1292 ready, 0 skipped, no OOM). Confirmed fixed for a full run;
    profile with `tracemalloc` if a run ever passes ~200 MB.
  Plays recorded since the last sync are lost in a wipe; server-purged
  discovery tracks can't return.
- **Optional accelerators (not required):** "Mac mode" - run the dock's own
  sync engine on the Mac against the mounted player and hand the resulting
  record to the Pi (never Finder); or a larger microSD card so the cache can
  mirror again.

## Phase plan

1. ✅ Display working on hardware
2. ✅ Dock core: detect → mount → unmount → `safe` (Nano on the real dock,
   2026-10-16: udev → `musicdock-sync@sda1` in ~1 s, whole run 23 s, eject
   works, no throttling while charging; the Nano reports its write cache
   disabled)
3. ✅ Server side: play upload, starred/playlist fetch, prepare job with
   conversion (real play upload verified 2026-10-16)
4. ✅ Stock iPod handler via pygpod. Read-only dock on the real Nano
   (2026-10-16): adopted the 3 hand-copied MP3s, sent 4 plays, ~30 s. **First
   full sync (write = true), 2026-10-16:** 79 tracks + Favorites + Mel Test
   in 15.4 min (copy step 14.8 min, ~11 s/track vs 5.7 s SD-to-SD), played
   back fine. The user's Pi config now has `write = true`.
5. Large stock-firmware players: hybrid cache, rolling batches, rebuild
   (see "Resilience without a mirror"). Reset detection, SysInfo recovery,
   record backup and the cache side are built; hardware test with a cache
   smaller than the library pending. Rockbox handler built 2026-10-23
   (fake players only; see `rockbox_handler.py`).
   **Lossless for chosen songs (user, 2026-10-26): built 2026-10-30, not
   yet deployed or played on an iPod.** `dock_prepare.song_format` picks
   each song's format; `[sync] lossless_tag` (default `#lossless`, "" =
   off, `LosslessTag=` in DockSetup.txt; can't equal `playlist_tag`).
   `lossless_songs` reads the tagged playlists (needn't be synced; a
   failed read or an empty listing stops the run, or songs would swap back
   to MP3). ALAC = encoding `alac 16`: `aresample=<rate>:osf=s16p:
   dither_method=triangular`, rate from `alac_rate` (<= 48 kHz kept, 96 ->
   48, 88.2 -> 44.1, unknown -> 44.1); old `alac` files are redone. Checked
   on the Pi with real files: a 16/44.1 FLAC decodes identical after
   conversion; 24/96 (112 MB) -> 16/48 (36.6 MB), about 14 s for 5 min;
   tags and cover kept; on a fake iPod an MP3 was replaced by the ALAC: one
   file, one playlist entry, art kept. pygpod labels .m4a "AAC audio file"
   in the iTunesDB whatever the codec. **Still to check on the Nano:** that
   it plays these. A hi-res ALAC *source* (.m4a, stock dock, tagged or not)
   is converted the same way (`hires_alac`: over 16-bit, or over 48 kHz at
   800+ kbps, since Navidrome reports AAC as 16-bit). Limit: gap (b)
   below is open. **Only with an iPod in the record (user, 2026-10-30):**
   `active_player_kinds` must hold `stock` (Rockbox-only dock with `flac =
   false`: `rockbox`), so a generics-only dock gets plain MP3; only kinds
   a finished sync recorded count, so a generic's first sync can't open
   it. An unreadable record keeps last run's state. A mixed dock has one
   cache: its generic player does get the ALAC. **Replacing keeps counts:**
   plays are queued and sent before the swap; `TrackInfo.take_history`
   carries the iPod's count, skips, rating, last played to the new track.
   **DOCK READY shows pending swaps (user, 2026-10-30):** "Lossless
   pending: 109 songs" / "Format changes: n songs" instead of "up to
   date" (a small extra row beside +/- counts); `pending_conversions`.
   They also count for the auto re-sync, so a docked iPod swaps by itself.
   **Swaps can't lose counts (user, 2026-10-30):** the old track stays in
   the iTunesDB until the save holding the new one, which took its history
   in memory; the old file goes after that save. Cut short at any point,
   the iPod has one or the other. Before the save, `readd_copied` sees the
   old track has that song, clears the log entry, and the new file is an
   orphan. Safe hours stop before the next swap. Both files must fit for a
   moment; on a tight player a save between swaps frees the old ones.
   Rockbox still deletes first (no counts on the player to lose; a song
   can be missing until the next sync).
   **Space (user, 2026-10-30):** `swaps_without_room` starts only swaps
   whose new file is cached and fits (songs the player lacks first, then
   the smallest increases). The rest keep their format; names follow the plan;
   `players.swaps_no_room` holds the count, which `conversions_ready` takes
   off the pending swaps: DOCK READY "No room to convert n", no re-syncs.
   **Sizes in the plan:** eviction drops the largest files first, so the
   average of what's cached undercounted dropped ALACs. `on_player` entries
   keep their real `size`; those never measured, and `skipped` entries,
   carry `estimate` (`estimated_size`). `plan_bytes` totals them,
   `fit_note` warns when the plan exceeds the player, `alac_bytes` grows
   only MP3s from lossless sources.
   The notes below are the original plan:
   1. **Hi-res down-conversion first.** `audio_options` for `alac` is
      only `-c:a alac`, so 24-bit / 96 kHz FLAC stays hi-res: 3-4x the
      size, and stock iPod firmware is believed not to play ALAC above
      16-bit / 48 kHz (confirm on the Classic). Convert to 16-bit 44.1
      kHz (`-sample_fmt s16p -ar 44100`, or keep 48 kHz sources at 48);
      record it in `encoding` so existing ALAC files are redone. MP3 V0
      is unaffected (LAME already outputs 16-bit).
   2. **A `#lossless` playlist tag** (setting e.g. `[sync] lossless_tag =
      "#lossless"`, "none" = ignore it - the per-dock switch, e.g. off
      for a dock serving a 16 GB Nano; `LosslessTag=` in DockSetup.txt;
      whole word, any case, like `playlist_tag`). Any song in a playlist
      whose comment has it gets lossless *when the server has a lossless
      source* (FLAC/ALAC/WAV): ALAC for stock iPods, FLAC as-is for
      Rockbox; everything else as now (MP3 V0). The playlist needn't be
      synced (a "Lossless" list of albums/songs works); a song in any
      #lossless playlist wins. Playlists only: Navidrome has no editable
      album/song comment (tags come from the files, which the server
      owner controls). Most of the machinery exists: each manifest track
      already has its own `encoding`, a changed encoding already re-
      converts and replaces the song on the player, and stock iPods mix
      MP3 and ALAC fine. Work: choose the format per song in the prepare
      job instead of per dock, the setting + DockSetup + guide, tests.
   **Format rules (user, 2026-10-26): never "upgrade" a lossy source.**
   Lossless output (ALAC/FLAC) only from a lossless source (FLAC, WAV,
   ALAC). MP3 and AAC/M4A sources stay as they are (today:
   `NATIVE_FORMATS` keeps them - correct). OGG/Opus (and other lossy
   formats an iPod can't play) always become MP3 for stock iPods and basic
   music players - never ALAC. Gaps today, to close with this work:
   (a) `convert_to = "alac"` turns OGG/Opus into ALAC (everything not
   native goes to `convert_to`); the per-song format choice must send
   lossy sources to MP3, and the stale-encoding check must compare each
   song with *its* format, not the dock's (or OGG songs re-convert every
   run). (b) A Rockbox-only dock (`type = "rockbox"`) copies OGG as-is,
   which Rockbox plays but a basic player docked there may not: one cache
   holds one format per song. **Closed 2026-10-30 (user's option, over a
   second cached copy per kind):** `serves_basic_player`: with a `generic`
   player in the record, a Rockbox-only dock's mode becomes `rockbox_basic`:
   anything but MP3/M4A -> `convert_to` (MP3 if that's alac), FLAC too, for
   every player on the dock. Forgetting the generic swaps back. Before a
   first sync finishes the dock keeps the server's formats, so a generic's
   first sync can get OGG, replaced by the next. Songs in #lossless stay
   FLAC while a Rockbox player is listed (a mixed dock's generic gets them too).
   3. **Space:** dock_limits' notes and the ALAC suggestion should count
      lossless songs at their real size (`plan_bytes` uses cached sizes,
      so mostly right once they're cached). ~25-30 MB per CD-quality ALAC
      song: a 512 GB Classic holds ~15-20k all-ALAC songs vs ~60k MP3 V0.
6. 3D-printed dock enclosure
7. Documentation, setup guide, and packaging for friends. **v0.5.0 released
   2026-10-24** (tag `v0.5.0`, GitHub release with `songdock-0.5.0.tar.gz`,
   MIT; VERSION file drives `make_release.sh`; CHANGELOG.md). **Release notes (user,
   2026-11-28):** don't mention the 0.7.2 minimum for automatic updates any more; a
   release's "To update" line just says docks install it by themselves, or by hand as in
   INSTALL.md ("Updating"). **0.5.1 (2026-10-25)** = 0.5.0 + the timer fix only, built from branch `release-0.5` (cherry-pick), so untested features on main (generic players, `flac`) wait for 0.6.0. **0.6.0 (2026-10-25)** from main: generic players, Rockbox on hardware (flash drive), `flac`, USB NOT WORKING, "player" wording. **0.7.1 (2026-10-30)**: `#lossless` playlists (ALAC), one artist listing per artist, compilation_albums. **0.7.2 (2026-10-30)**: making room on full players (opt-in), automatic signed updates, swaps that can't lose counts, `--share`. First signed release: `make_release.sh` signs (needs the passphrase at a real terminal), upload `.tar.gz` and `.tar.gz.sig`. **0.7.3 (2026-10-31)**: Singles albums, ratings to favorites, Keep.m3u8, SAFE HOURS while docked, ArtistNames=, folder layout. The first release a 0.7.2 dock can update to by itself: `install.sh` clears UPDATING because 0.7.2's updater can't find dock_status.py after the move. **0.8.1 (2026-11-28)**: 0.8.0 + only the unreadable-playlist fix (released from main, nothing else since). **0.8.0 (2026-11-27)**: Aurral / generic Subsonic (`server.type`), On-The-Go favorites, album covers from the server, SD card warning, backups, rescan guard, and the name/genre/singles work since 0.7.6; released with unplug-mid-write still unproven (said so in README and CHANGELOG; user's call). Tested on the Mac and the Pi (898). **0.7.0 (2026-10-26)**: streaming iPod database (ipod_db), hourly/end saves + copy log, one sync per prepare run, auto batch size, safe hours (default 7-10 AM), RESTORING, Wi-Fi switch-back, size notes + 47k cutoff, oversized song/cover skips, player icons. Released before plays through the new code were tried on hardware (user's call: no outside users yet). The first build attempt would have shipped without ipod_db.py: make_release.sh now copies every top-level module and checks against git. **Built
   2026-10-16:** README.md, INSTALL.md, `make_release.sh` (builds
   `dist/music-dock/` + `dist/music-dock-<date>.tar.gz`: only Pi code, pi/,
   vendor/, docs; refuses to build on failing tests or personal data; no macOS
   tar metadata). Verified by unpacking on the Pi, importing every module and
   running `install.sh --check`. **Fresh install, 2026-10-23:** the Pi Zero 2
   W was set up from scratch; the only problem was Wi-Fi (WPA2/WPA3 + the
   Raspberry Pi OS brcmfmac bug, now fixed by install.sh); once connected,
   everything worked (user). Not yet done from the release tarball itself.
   The friend (iPod classic) is still the first outside install. Original plan:
   README (hardware list, OS image, SSH key setup, one-command install);
   `install.sh` installs apt deps (ffmpeg, rsync, python3-pil/-gpiozero/
   -spidev/-lgpio, fonts-dejavu-core), enables SPI (`raspi-config nonint
   do_spi 0`), fetches a pinned Waveshare e-Paper lib, creates the venv and a
   mode-600 config from the template; clear errors for unsupported setups
   (no NetworkManager, other display); placeholder server URL in
   `config.example.toml`; display model/rotation as config if needed.
   The guide must warn: a docked iPod with `MediaDock.txt` gets the dock
   owner's library and its plays go to the owner's Navidrome account; how to
   add/remove `MediaDock.txt` (disk mode on a computer).

## Notes

- The user wants album art on the player. Prepared tracks already embed the
  cover (1200x1200 JPEG). The stock-iPod handler must also write the iPod's
  artwork database; libgpod may need `iPod_Control/Device/SysInfoExtended` to
  know the Nano's thumbnail sizes (unverified on the Nano 4G).
- The user's Nano (inspected on the Mac 2026-10-15, after a factory restore on
  Windows): USB product ID 0x1263 (Nano 4G), **FAT32** on an MBR partition
  (16.2 GB), so Linux can write it. `iTunesDB`
  is version 0x75 and **signed (hash58)** - any DB writer must re-sign it, or
  the iPod shows no music. hash58 needs the FireWire GUID, which is the USB
  serial number (the user's is in CLAUDE.local.md; read it at dock time from udev
  `ID_SERIAL_SHORT` rather than hard-coding). `iPod_Control/Device/SysInfo` is
  empty and there's no `SysInfoExtended` or `Artwork/` yet; libgpod
  conventionally expects `FirewireGuid` in SysInfo.
- **pygpod manual test (2026-10-16, on the Mac): passed.** pygpod 0.0.6
  (PyPI, pure Python) identified the Nano as Nano 4G / hash58 once `SysInfo`
  had `ModelNumStr: xB903` and `FirewireGuid: 0x<the GUID>`, reproduced
  iTunes' own signature exactly, added a track with artwork (6 thumbnail
  sizes), and the iPod played it and recorded 1 play in `Play Counts`. Without
  a model in SysInfo, pygpod assumes no signature and writes an unsigned
  (rejected) DB - always check `requires_hash` before saving.
- **Sync memory (investigated 2026-10-23, after a batch sync ran the Zero 2
  W out of memory):** (1) **Removals:** pygpod's `remove_artwork` flags a
  rebuild, and `_rebuild_ithmb` rewrites each `.ithmb` in place - opening
  it `"wb"` truncates it, so it first reads *every* surviving image of that
  size into a list. The Nano's art is 460 MB in 6 sizes (two of 169 MB,
  one ~115 KB image per track per size: per-track covers, not per-album
  like iTunes), so a removal sync held 169+ MB (likely more: 115 KB
  blocks sit under glibc's 128 KB mmap threshold, so freed memory may not
  return before the next size) and rewrote 460 MB over USB (7.5 min).
  Replaced by `install_artwork_compaction()`: stream one image at a time to
  `.compact` + fsync + rename, offsets updated only after; and only when a
  file is >= `COMPACT_WASTE` (25%) unused. Measured: 60 covers, half
  removed: 3.52 -> 0.15 MB peak, same files; real Nano, 30 removed: save
  2 s, no rewrite. (2) **Baseline:** opening the DB = 21 MB (python +
  pygpod) + 37 MB for 1443 tracks (~26 KB/track from a 3 MB file) + 24 MB
  parsing a 1.6 MB ArtworkDB = 83 MB; a save adds ~14 MB (peak 102). The
  sync also kept the play snapshot (a second full DB) alive all session
  and `plays_from_snapshot` loaded it a third time: now reused and `del`'d
  before the live DB opens (scratch test 139 -> 102 MB). Real sync peak
  148 -> 96 MB. **Concurrent batches back on by default (sync_batch_size
  25, 2026-10-23)** after shared album art: a 73-track run (+14 reused
  from the grace-period cache) on the Zero 2 W did 3 batch syncs (39, 26,
  22 tracks, 0 removed) beside 3 conversions; sync ~80-90 MB, prepare ~95
  MB, free RAM never below ~150 MB with 270+ MB swap free; iPod complete
  1.25 min after conversion ended. A test watchdog (stop prepare if RAM +
  swap free < 80 MB during a sync) never fired. Not built (optional
  hardening): pausing conversions during a sync, deferring removals to a
  run's last sync.
- **Shared album art (2026-10-23):** one image per album instead of per
  track on SIGNED_GENERATIONS (Classic 1-3, Nano 3G/4G): tracks with the
  same album name and source cover size share an image via mhii_link
  (`install_shared_artwork` wraps pygpod's `_add_artwork_for_track` and
  `remove_track`: an image another track still shows is never deleted, and
  its owner (`mhii` song_id) moves to a remaining track). Existing art is
  converted once (`share_existing_artwork`, marker `iPod_Control/musicdock/
  shared-art`). On the real Nano: 1413 images -> 118 (15 of 95 albums keep
  several: genuinely different covers), .ithmb 451 -> 39 MB, conversion
  sync ~1 min, peak 103 MB. **Right after the conversion (iPod docked
  through it) the album list showed no art and playing a song crashed the
  iPod; after a restart (Menu + center) everything was correct** - covers
  in the list, Now Playing, per-track variants (verified by the user).
  Cause unknown (likely stale state in the iPod across a big art change);
  README tells users to restart once. Video / nano 1G-2G keep per-track
  art (their firmware finds art per track, unverified). Also fixed:
  pygpod's ArtworkDB writer wrote an emptied list record back with its old
  entries (`if not rec.children: return rec.raw_bytes`), resurrecting the
  last image removed; compaction now swaps files in together with their
  ArtworkDB and keeps `.before-compact` until the sync succeeds
  (`undo_compaction` on restore, `recover_compaction` after a crash).
- **pygpod's USB fallback (found 2026-10-23):** if SysInfo has no model,
  pygpod scans `/sys/bus/usb` (no pyusb needed) and takes the model of the
  *first Apple USB device* it finds. Harmless on the dock (one port, and
  `ensure_sysinfo` writes the model before any write; `checked_save` still
  checks the GUID), but it made `test_refuses_to_save_unsigned` pass the
  save on the Pi while the Nano was plugged in. Tests that need "no model"
  must patch `pygpod.device.usb.detect_ipod_usb`.
- **pygpod deletes `Play Counts` (and `iTunesStats`, `PlayCounts.plist`)
  every time `Database()` opens**, after merging them into memory, even if
  nothing is saved. That violates "never clear play data until the server
  confirms". The handler must copy and parse those files itself
  (`pygpod.db.playcounts.parse_play_counts`) and upload them before letting
  pygpod open the DB. Play times are Mac-epoch seconds in the iPod's local
  time, with no time zone.
- **Pending plays:** the queue lives on the Pi (e.g. a JSON-lines file in
  `/var/lib/musicdock/`, one entry per play with the Navidrome song ID and
  time). The sync uploads it when it can; every prepare check also flushes
  it whenever Navidrome is reachable, so plays don't wait for the next dock.
  The final screen says how many plays are still queued. Mapping an iPod
  track to its Navidrome ID needs a record kept when the dock adds the track
  (design in Phase 4).
- **Play upload verified end to end (2026-10-16):** the real BLOOM play from
  the Nano's Play Counts (00:14:46, read via `ipod_handler`) went through the
  record's queue and `dock_plays.upload_plays`; Navidrome's playCount went 1
  -> 2 and `played` = 2026-10-16T00:14:46-07:00. The Pi's timezone
  (America/Los_Angeles) must match the iPod's clock for times to be right.
- **Handler rehearsal on the Pi (2026-10-16):** the real staged plan applied
  to a fake iPod built from the Nano backup (throwaway record via
  `MUSICDOCK_RECORD`): 82 tracks + Favorites (72) + Mel Test (22) in 7.7 min;
  second run a no-op. The backup's old AAC BLOOM was adopted by metadata
  match and replaced by the MP3 (different format = replace).
- **Navidrome album names can differ from file tags** ("Inertia (deluxe
  digital)" vs a TALB of "Inertia"); the handler passes Navidrome's album
  name to pygpod so the player matches Navidrome and editions don't merge.
- **The real Nano's 3 hand-copied MP3s** (BLOOM, Don't Care Crown, Make
  Love) will be adopted on the first dock sync (title + artist + length
  match, same format), not duplicated.
- **pygpod's `remove_track()` leaves the audio file on the iPod by default.**
  Pass `delete_file=True`, or removed tracks pile up as orphans (seen
  2026-10-16). Artwork is removed either way.
- **Album art replaced the built-in games' icons** (Klondike etc.) after the
  first pygpod write (user, 2026-10-16; cosmetic). pygpod's `ArtworkManager`
  numbers images from 1 (`_next_image_id = 1`); the games seem to use low
  image IDs too. iTunes/libgpod reportedly start at 100 (unverified). New
  artwork now starts at 100; the first 3 covers keep low IDs, so the icons stay
  replaced. **User doesn't use the games and accepts this (2026-10-16): no
  re-numbering needed.** Purely cosmetic; nothing else looks art up by ID.
- **Confirmed in real use (2026-10-16):** prepare picked up 19 new tracks on
  its own; the dock synced them + 12 plays and created MediaDock.txt on the
  Nano; a prepare run that started mid-sync waited for it; unplug -> DOCK
  READY with the summary; 5-min checks don't rewrite the manifest.
- **Removals confirmed on the real Nano (2026-10-16):** unstarring Daft Punk
  "Human After All" + a Renard album -> prepare pruned 29 from the cache within
  5 min, DOCK READY showed the pending removals, the next dock removed all 29
  (each logged with its reason, record history kept, Favorites updated) in 44 s.
- **Real-use checks** (tested on fake iPods / fake servers first):
  plays queued while Navidrome is down: verified 2026-11-12 from the record
  (2 plays queued 2026-10-23 01:34 with the server unreachable, sent 11:30,
  once each; none of 594 ever sent twice). Docking during boot: verified (2026-10-23
  Nano, 2026-10-25 flash drive at 12 s; the sync waited for the boot
  screens). wifi.txt on a real network: verified 2026-10-18 and 2026-10-23.
- **Manual test with 3 tracks passed on the Nano (2026-10-16):** MP3s
  (2 converted V0, 1 original 320k with a 4000x4000 cover) played cleanly,
  showed art, and sorted correctly. Not yet tested on the Pi itself.
- **Gapless (checked 2026-10-25, not built):** stock iPods with gapless
  support (Classic, video 5.5G, nano 2G+) read pregap/postgap/samplecount/
  gapless_data/gapless_track_flag from the iTunesDB (mhit 0xB8/0xBC/0xC8/
  0xF8/0x100); iTunes fills them. pygpod 0.0.6 reads them but never writes
  them: all 1413 tracks on the Nano had zeros. The dock's MP3s carry the
  LAME/Xing delay+padding (ffmpeg "Lavc61.19"; values computed like
  gtkpod's mp3_get_track_gapless matched a decoded sample count exactly).
  **User hears no gaps on the Nano's albums**, so nothing was built; build
  it only if a gap is actually heard (e.g. a friend's Classic). Probe
  script idea: walk MP3 frames, gapless_data = bytes up to the 8th-from-
  last frame, samplecount = frames x 1152 - delay - padding (+1 frame for
  CBR "Info").
- **Navidrome re-index (2026-11-04):** a Navidrome update can give every song a new ID
  (3,572 at once; the server owner's upgrade). `dock_prepare.follow_new_ids` runs after
  the name tidying: songs gone from the last plan are matched to new ones
  (`match_new_ids`: MusicBrainz recording + length, else artist/title/album/track/disc/
  length; one-to-one only) and followed: cache files renamed (set-aside ones return),
  the last plan re-keyed, `Record.rename_songs` (tracks, pending_plays, room_removed,
  copied incl. its entry JSON, rated_favorites), coming_back.json; the iPod's ID comment
  follows in `fill_missing_names` (no re-copy). Dry runs only report. Plan entries carry
  `mbid`. Unmatched ones are logged ("gone ... without a match").
  **Another server (Aurral, 2026-11-25):** lengths are rounded differently (140 of 299
  songs a second longer than Navidrome said), so after an exact pass `match_new_ids`
  matches the same keys without the length, lengths within `SAME_LENGTH` (2 s), still
  one-to-one. Dry run before the switch: 6,943 followed, 525 gone (untagged playlists,
  albums not on Aurral).
  **Starred albums cached (user, 2026-11-25):** `starred_songs` keeps each starred
  album's getAlbum answer in `cache/albums.json` with getStarred2's summary of it
  (`album_summary`: songCount, duration, name, artist, year, MBID). A check re-reads only
  albums whose summary changed, new ones, and the `REFRESH_EACH_CHECK` (20, or 1/40)
  stalest copies, so every album is re-read about daily. No songCount = read every time.
  Dry runs don't write it. On Aurral: 765 albums 560 s -> 12.6 s (20 read, same 6,287 songs).
  **The plan file follows at once:** `follow_new_ids` rewrites manifest.json with the
  re-keyed plan right after the record (found on the real switch: the record had new
  IDs while the plan kept the old ones until the run's first batch, ~1.5 h, and a sync
  then would have removed 6,967 songs; the dock was set to write = false meanwhile).
- **No clipping (user, 2026-11-04; built, not on hardware yet):** loud masters made
  into MP3 decode above 0 dBFS and the player clips them (33 of 40 sampled converted
  songs, up to +3 dB; why the user's ALACs sounded better). `dock_prepare`: every
  cached MP3 (converted or copied) is measured once (`decoded_peak`, ffmpeg astats on a
  float decode, ~3 s on the Zero 2 W; plan field `peak` = at full level), then lowered
  with **mp3gain** (`lower`: frame gain, exact 1.5 dB steps `GAIN_STEP`, no re-encoding,
  ~60 ms; `-s s` writes no tag) to `CLIP_CEILING` (-0.2 dBFS). **One amount per album
  (user's rule):** `album_key` (Navidrome albumId), steps = its loudest MP3's need,
  never decreasing (`settle_albums`, `align` before and after a run's conversions).
  The encoding label carries it ("mp3 v0 -1.5dB": `gain_label`/`base_label`/
  `label_steps`); settings changes compare `base_label`, and the full label makes
  players swap. An unchecked MP3 isn't "held" (fetched to be checked). Without mp3gain
  (older install) a warning and no lowering. **AAC kept as-is (2026-11-12, Vulpey -
  Sever: a 256 kbps AAC at +4.2 dBFS crackled on the iPod):** measured once too (as
  it's fetched, or the cached copy; unmeasured = not held); one over the ceiling
  (`loud_aac`, from the last plan's `peak`) becomes MP3 on the next run (`song_format`
  `loud=`) and is lowered like the rest; once an MP3 it stays one (no flip-back). No
  aacgain in Debian. Checked on the Pi: the MP3 keeps the float peaks (1.628 vs the
  AAC's 1.627), -4.5 dB leaves 0 samples over. Not covered: `convert_to = "aac"`.
  Tried and rejected: re-encoding with ffmpeg `volume`
  (~2x conversion time), a -14 LUFS target (ebur128 true peak is as slow as encoding,
  and it isn't what the user wanted).
- **ffmpeg's built-in AAC encoder produces audible high-frequency artifacts**
  (user heard them on the Nano; measured 8-15 noise bursts per 28s vs 1 for
  Apple's encoder, and decoded peaks up to +3 dBFS on loud masters). The Pi
  has no fdkaac. LAME MP3 V0 via ffmpeg `libmp3lame` measured clean (0 bursts,
  no overs) and ~4x faster on the Pi Zero; ALAC is lossless and ~9x faster but
  ~3.3x larger. Test material and the pre-test iPod backup are in `tmp/`
  (git-ignored).
- Don't draw on the panel inside a long-running process: the Waveshare driver
  holds the GPIO pins (and a busy-looping thread) until the process exits,
  which blocks other jobs ("GPIO busy") and slows conversion. `Screen` and
  `dock_boot` draw via short-lived `dock_status.py` child processes. Their exit
  sometimes logged a "GPIO busy" traceback anyway, with nothing else drawing:
  gpiozero's exit hook re-claims each pin and the kernel can answer EBUSY.
  Harmless; `release_pins` (registered after the driver's import, so it runs
  first) closes them quietly with one retry (2026-11-04).
