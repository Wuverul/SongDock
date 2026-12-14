# songdock/prepare/: the prepare job's parts

The prepare job (`jobs/dock_prepare.py`) gets music ready for the next sync without
touching a player. Its pieces live here, one file per kind of work. `dock_prepare.py`
keeps the program itself: `prepare()` (one run, stage by stage), `gather_songs()`
(the first stage), the command line and the screens it draws.

`dock_prepare.py` imports every file here whole (`from prepare_x import *`), so the
old names still work everywhere: `dock_prepare.target_tracks`, `from dock_prepare
import needs_conversion`. The files import each other in layers, lowest first, with
no cycles:

```
prepare_common  ←  formats, covers, names, guards, cache
prepare_formats ←  loudness, guards
prepare_names   ←  targets
```

They need the venv only for what they already needed (mutagen, Pillow for covers and
tags); all logging goes to the one `dock_prepare` logger, so the journal reads as
before. **When a test replaces one of these functions**, it must patch the module the
function lives in (e.g. `prepare_covers.max_cover_pixels`), because that's where its
callers look it up.

## One run, in order

1. **Gather** (`gather_songs` in `dock_prepare.py`): targets from the server
   (`prepare_targets`), names, genres and singles (`prepare_names`, `music/`), the
   guards (`prepare_guards`), lossless and loud-AAC songs.
2. **Plan the cache:** each song's format and file (`prepare_formats`), what's
   already cached, what must be (re)made, what's held on every player.
3. **Loudness:** cached MP3s measured once and lowered by album (`prepare_loudness`).
4. **Retire** songs that left every list (`prepare_cache.retire_unwanted`).
5. **Covers** on cached files (`prepare_covers.check_cached_covers`,
   `put_album_covers`) and Ogg tags (`prepare_formats.fill_ogg_tags`).
6. **Fetch and convert** the missing songs in parallel, within the cache's room,
   handing plans to a docked iPod in batches (in `prepare()`).
7. **Write the plan** (`manifest.json`), only when it changed.

## The files

### prepare_common.py: shared pieces
- `PrepareError` (a run can't go on), `HeldBack` (a rescan's answer: wait, not a
  failure), `WrongFormat` (a download wasn't the listed format).
- `write_json_atomic`, `write_bytes_atomic` (temp file + rename), `fsync_file`,
  `read_manifest` (the last plan, `{}` if none).
- `label(song)` ("Artist - Title" for the log), `unique_ids`, `DAY`, `SAME_LENGTH`.

### prepare_targets.py: what the players should hold
- `target_tracks()`: the configured targets as one de-duplicated set of songs, the
  targets each came from, and the playlist records for the plan.
- `starred_songs()`: starred songs plus every song of a starred album; album answers
  are cached in `albums.json` and re-read only when their summary changes
  (`album_summary`) or they're among the stalest.
- Playlist tags in names or comments: `has_tag`, `playlist_has_tag`, `tag_pattern`,
  `strip_tags`, `player_playlist_name`, `dock_tags`; `find_playlist`; `flow_mark`
  (Aurral Flows); `library_order`.
- `lossless_songs()`: the songs of `#lossless` playlists.

### prepare_names.py: tidy names, genres, singles
- One copy per recording, the album's: `recording_key`, `release_rank`,
  `search_album_copy`, `find_album_copies`, `merge_same_recordings`.
- One name and album artist per album: `unify_album_names`, `unify_album_artists`,
  `separate_album_names` ("Home" vs "HOME").
- `compilation_labels()` (compilations chosen by record label), `plan_genres()` (the
  Genres menu, through `music/dock_genres` and `dock_lookup`), `playlist_songs()`,
  `release_shapes()` (what the singles albums need).
- `album_fields()` / `album_record()`: album records read from the server, shared
  across the run.

### prepare_guards.py: not mistaking a hiccup for a change
- `keep_unreadable_playlists()`: a playlist the server lists but can't return keeps
  its songs.
- `settle_flows()`: an Aurral Flow keeps its planned songs until the server's new list
  has stayed the same for 12 h (8 days if under half the size); `flows.json` remembers
  since when.
- `keep_missing_favorites()`: a favorite the server deleted (getSong code 70) stays on
  the players, in a "Missing from <server>" playlist (`missing_playlist_name`); back on
  the server, it's favorited again.
- `check_shrink()`: raises `HeldBack` when the answer looks like a library mid-rescan
  (`shrink.json` remembers since when).
- `follow_new_ids()`: songs the server gave new IDs keep their cache files and history
  (`match_new_ids`, `match_renamed`, `song_identity`).

### prepare_formats.py: formats and conversion
- Choosing: `format_mode`, `serves_basic_player`, `needs_conversion`, `hires_alac`,
  `song_format`, `encoding`, `alac_rate`, `estimated_size`.
- Files: `safe_name`, `output_name`; downloads checked by `sniff_suffix` /
  `format_family`, corrected next run by `correct_formats` (`formats.json`).
- Converting: `audio_options`, `convert` (ffmpeg, tags and cover kept), `probe_audio`,
  `resolve_workers`, `ConversionSlots` (one at a time above 75 °C), `cpu_temp`.
- Tags: `fill_missing_tags`, `fill_ogg_tags`.

### prepare_loudness.py: no clipping
`decoded_peak` (ffmpeg, once per file), `steps_needed`, `lower` (mp3gain, no
re-encoding), `album_key` (one amount per album), the encoding label with the gain
(`gain_label`, `base_label`, `label_steps`), and `loud_aac` (AAC that would clip
becomes MP3).

### prepare_covers.py: album covers
- Embedded covers: `shrink_cover` (to a 600 px JPEG; one too big to decode is
  removed), `max_cover_pixels`, `add_server_cover`, `normalize_cover`.
- Album covers from the server: `album_art` (fetched once into `cache/covers/`, a
  few re-checked each run; `same_picture` / `cover_thumb` keep the old image when the
  server sends the same picture in another size or crop), `album_cover_id`,
  `cover_file`, `carries_cover`, `embed_cover`.
- Run stages: `check_cached_covers`, `put_album_covers`.

### prepare_cache.py: room and retirement
`cache_room` / `no_room` (under 80% of the card and `max_cache_gb`), `dir_bytes`,
`KeptTracks` (the grace period, `retired.json`), `retire_unwanted`, `batch_size`
(songs per hand-over to a docked iPod), `last_played_at` (for eviction order).

## Still to split

`prepare()` itself is about 600 lines: the fetch-and-convert loop, the loudness
bookkeeping and the plan builder share running tallies through inner functions.
Turning them into one object with a method per stage is the next step.
