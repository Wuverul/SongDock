# songdock/players/: talking to players

How the dock reads and writes each kind of player, and the bookkeeping around it.
The sync job (`jobs/dock_sync.py`) picks a handler; both handlers take the same
plan (`manifest.json`) and record, and return the same summary.

| File | What it does | Needs the venv |
|---|---|---|
| `ipod_handler.py` | One sync session for a stock-firmware iPod | yes (pygpod, mutagen) |
| `ipod_db.py` | The iPod's music database (iTunesDB), read and written without loading it whole | yes |
| `rockbox_handler.py` | Rockbox players and plain music-folder players | yes (mutagen, Pillow) |
| `dock_plays.py` | Send queued plays and favorites to the server | no |
| `dock_players.py` | `musicdock-players`: list players, forget or keep one | no |
| `dock_limits.py` | Notes about a player's size and model limits | no |
| `dock_restore.py` | One count for filling a new or wiped iPod | no |
| `dock_room.py` | Choosing songs to take off a full player (`make_room`, experimental) | no |

## ipod_handler.py: a stock-iPod sync

`sync_player()` runs one session, in an order that protects play data:

1. **Plays first.** `snapshot_play_data()` copies `Play Counts` (and the iTunesDB it
   refers to) off the iPod. Plays are matched to tracks *by position* in that
   snapshot (`plays_from_snapshot`), queued in the record (fsynced), then sent
   (`dock_plays`). Ratings and On-The-Go songs are noted for favoriting
   (`queue_favorites`, `read_on_the_go`). Only after that may the database change.
2. **Write mode only:** `check_supported()` (Classic, Video, nano 1G-4G),
   `ensure_sysinfo()` (the model and GUID the signature needs), `backup_player()`
   (iTunesDB, play files, ArtworkDB to the Pi; last 3 kept). From here to the end,
   temporary files go in the work folder on the SD card (`use_temp_folder`): pygpod
   holds each new cover in one until a save, and the Pi's `/tmp` is a small RAM disk.
3. **Reconcile** (`reconcile`): compare the iPod with the record; files copied
   before a crash are re-added without copying (`readd_copied`); a wiped iPod is
   recognised as a reset.
4. **Apply the plan** (`apply_plan`): removals (songs that left every target),
   format swaps (the old track stays until a save holds the new one, so counts
   can't be lost), additions (each file logged in `copied` first), names and genres
   following the plan without re-copying (`fill_missing_names`), album art
   (one image per album on Classic / nano 3G-4G), then playlists
   (`sync_playlists`; only the dock's own). Stops copying at the 47,000-song limit,
   when the player is full, or when safe hours open.
5. **Save** at the end, or hourly during a long copy (`checked_save`: refuses to
   write a database the iPod would reject); `refresh_backup()` makes each save the
   new restore point. On failure `restore_backup()` puts the database back.

`follow_plans()` keeps one session going while a prepare run hands over interim
plans. `pending_changes()` / `conversions_ready()` tell DOCK READY what the next
sync will do. A copy of the record is kept on the iPod
(`iPod_Control/musicdock/dock.db`).

## ipod_db.py: the iTunesDB, streamed

pygpod loads the whole database into objects (~35 KB per track at a save: too much
for a big iPod on a Pi). `StreamDatabase` keeps a small index (`TrackInfo`,
`PlaylistInfo`) and saves by streaming the previous file into a new one:

- unchanged track records copied byte for byte, edited ones parsed one at a time,
  new ones built by pygpod (`add_track`, file copy and album art);
- the master playlist's browse lists (`sort_order`: albums by album artist, disc,
  track), the album and artist lists rebuilt; other playlists copied minus removed
  tracks, or rebuilt;
- signed with hash58 over the finished file (`sign_hash58`), written to a temporary
  name on the iPod, fsynced, renamed into place.

Also: play counts merged after a save (`merge_play_counts`), shared album art
(`add_artwork`, `replace_artwork`, `art_users`), and **`OnTheGo`**: On-The-Go lists
are track positions too, so they're read when the database opens and rewritten to
follow every save. Measured at 40,000 tracks on a Pi Zero 2 W: open 12 s / 68 MB,
save 44 s / 114 MB peak.

## rockbox_handler.py: Rockbox and plain players

`sync_player()` with `kind="rockbox"` (a `.rockbox` folder) or `kind="generic"`
(anything else with `MediaDock.txt`). Music goes in
`MediaDock/<album artist>/<album>/NN title.ext` with a `cover.jpg` per album
(`write_cover`); each file carries the plan's names and its server song ID
(`write_tags`), so `reconcile()` can rebuild a lost record from the player. Nothing
outside `MediaDock/` is touched.

- **Rockbox:** plays from `.scrobbler.log` (`parse_scrobbler_log`, matched by
  artist and title, `plays_from_log`); the log is deleted only after its plays are
  queued. Playlists as `Playlists/*.m3u8` (only the dock's own, written only when
  their text changes). Songs added to `Playlists/Keep.m3u8` get favorited
  (`queue_keep_list`).
- **Generic:** no plays, no playlists; identified by an ID file the dock writes
  (`player_id`), since cheap players share USB serials.

Copies go to a temporary name, get tagged, are fsynced, then renamed.

## dock_plays.py: plays and favorites to the server

`upload_plays()` sends queued plays with `scrobble` (with the play time), in
batches; a play leaves the queue only when the server confirms. Because servers
answer "ok" for songs they don't have, `check_songs()` asks for each song first: one
that's gone is searched for by artist, title and length (`find_moved_song`) and
followed; with no single match its plays are kept back. `upload_favorites()` stars
songs the record queued (and, for an Aurral Flow song, its album: `star_album`).
Never sends `unstar`. Called by the sync and by every prepare check.

## dock_players.py: musicdock-players

`musicdock-players` lists the players in the record; `forget <name>` retires one (it
stops holding songs in the cache and isn't the one DOCK READY reports on) and
`keep <name>` brings it back. Names are matched the way people type them
(`match`): the iPod's name, an optional model hint, the end of its ID, or
`all others`. `model_text()` describes a model and says when it's a guess. The same
actions work from `DockSetup.txt`.

## dock_limits.py: size and model notes

Notes for the log, `MediaDock.txt` and `musicdock-status` (`player_notes`): large
libraries (20,000 / 30,000 songs), the model's song limit (`song_limits`, from
`MODEL_SONGS`: warn at 90%, stop adding at 94%; 47,000 for a ~50,000-song iPod),
the 128 GB ceiling of 6th-gen Classics (`storage_cap`, `usable_free`), a plan bigger
than the player (`fit_note`), and when ALAC would fit a big iPod (`alac_note`).

## dock_restore.py: filling a new or wiped iPod

While a player lacks at least 500 songs of its plan and is nearly empty, the
screens count songs on the player against the whole plan ("On iPod 12,341/40,000"),
with the time left at the pace so far (`status`, `left_text`). Kept in
`restore.json` next to the record so it survives restarts; ends when nothing is
missing or the player is full. (The separate RESTORING screen is switched off:
`SCREEN = False`.)

## dock_room.py: making room (experimental)

Only with `sync.make_room = true` (off by default; not yet tried on a real full
iPod). New songs that don't fit push off the oldest songs, just enough
(`pick`, `choose`), by whole album unless `make_room_albums = false`. A song's date
is the latest of its last play, its arrival, and a change to a playlist holding it
(`song_dates.json`, `new_dates`); nothing newer than `recent_play_months` goes.
Songs taken off come back when there's room or when played again
(`coming_back`).
