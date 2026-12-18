#!/usr/bin/env python3
"""
dock_prepare.py - prepare job: get the next sync's tracks ready.

Runs on a timer (musicdock-prepare.timer) as the login user, at low priority.
Never touches the player. Steps:
  1. Ask Navidrome for the target tracks (config `targets`): "starred"
     (starred songs plus every track of a starred album) and/or
     "playlist:<name>". A song in several targets is stored once.
  2. Retire cached tracks that are no longer targeted (kept
     removal_grace_days in case they're re-added; retired.json).
  3. Download each missing track, convert it if the player needs that (in
     parallel, one worker per spare core), and move it into the cache:
       stock_ipod: MP3/AAC/ALAC kept as-is (no lossy-to-lossy re-encode);
                   FLAC and anything else -> convert_to (default MP3 V0);
                   lossless sources in a #lossless playlist -> 16-bit ALAC
       rockbox:    everything kept as-is; with flac = false, FLAC ->
                   convert_to (for players that can't play it), unless the
                   song is in a #lossless playlist
  4. Write manifest.json: the plan the sync job applies to the player -
     the tracks (with the targets each came from) and each playlist's
     song order, to recreate it on the player. --show-plan prints it.
     With 2+ cores, an interim plan is handed over every sync_batch_size
     tracks so a docked iPod syncs them while the rest convert. When the
     cache is full, files of songs already on the player make room.

Files are built in tmp/ and renamed into tracks/ only when complete, so a
power cut never leaves a half-written track that looks ready.

Cache layout (cache_dir in config.toml):
  tracks/<id>.<ext>   ready for the player
  tmp/                partial downloads/conversions (cleared every run)
  manifest.json       the sync queue
  retired.json        tracks kept for the grace period after leaving the targets
  .lock               one prepare run at a time

Screens: PREPARING while working (PREPARE & SYNC while a batch syncs), then
IDLE ("Next sync: N/M tracks ready").
Only drawn over IDLE/PREPARING: never over SYNCING, SAFE, FAILED, or the boot
screens, which carry information the user still needs.

Usage:
  dock_prepare.py                     # on the Pi (the timer runs this)
  dock_prepare.py --dry-run           # show what would change, touch nothing
  dock_prepare.py --preview-dir DIR   # save screens as PNGs instead
"""

import os  # noqa: E402
import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dock_paths  # noqa: E402

import argparse
import fcntl
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import dock_artists  # noqa: E402
import dock_config  # noqa: E402
import dock_genres  # noqa: E402
import dock_lookup  # noqa: E402
import dock_room  # noqa: E402
from subsonic import Client, SubsonicError  # noqa: E402

log = logging.getLogger("dock_prepare")

# The prepare job's parts (songdock/prepare/, see its README). Imported whole, so
# prepare() below and older callers (tests, dock_resync) keep their names.
from prepare_common import *  # noqa: E402,F401,F403
from prepare_formats import *  # noqa: E402,F401,F403
from prepare_loudness import *  # noqa: E402,F401,F403
from prepare_covers import *  # noqa: E402,F401,F403
import prepare_covers  # noqa: E402  (embed_cover: one place for tests to replace it)
from prepare_names import *  # noqa: E402,F401,F403
from prepare_targets import *  # noqa: E402,F401,F403
from prepare_guards import *  # noqa: E402,F401,F403
from prepare_cache import *  # noqa: E402,F401,F403
DRAW_OVER = "none,idle,preparing,restoring"   # never over syncing/safe/failed/boot/safehours




def identify_server(client, cfg):
    """{"type", "version"} as the server calls itself (its ping answer: Navidrome says
    "navidrome", Aurral "Aurral"), with a warning when server.type doesn't fit it. None
    if it couldn't be asked (the run then meets the same problem and says so)."""
    try:
        answer = client.call("ping")
    except Exception:
        return None
    reported = str(answer.get("type") or "").strip()
    problem = dock_config.type_mismatch((cfg.get("server") or {}).get("type", "navidrome"),
                                        reported)
    if problem:
        log.warning("%s", problem)
    return {"type": reported or "subsonic",
            "version": str(answer.get("serverVersion") or answer.get("version") or "")}


def gather_songs(client, cfg, cache_dir, on_player, plays, player_kinds, clock, dry_run,
                 rename_fn, genre_fetch, lower_fn, on_any_player=None):
    """The run's first stage: what the players should hold, with tidy names.

    Reads the targets from the server (prepare_targets), gives songs one artist and
    their genres and singles albums (prepare_names, music/), follows songs the server
    re-numbered and stops on a rescan's answer (prepare_guards), and works out which
    songs are lossless or too loud as AAC. Returns a SimpleNamespace of what the rest
    of the run needs (on_player and plays come back re-keyed when songs were
    re-numbered)."""
    previous = read_manifest(cache_dir)
    server = identify_server(client, cfg)
    device = serves_basic_player(format_mode(cfg["device"]), player_kinds, previous)
    known = {p["target"]: p["id"] for p in previous.get("playlists", []) if p.get("id")}
    previously_tagged = [p["id"] for p in previous.get("playlists", [])
                         if p.get("via") == "tag"]
    album_info = {}                 # album records read this run, shared
    album_copies = dict(previous.get("album_copies", {}))
    album_cache_path = os.path.join(cache_dir, ALBUM_CACHE)
    try:
        with open(album_cache_path) as f:
            album_cache = json.load(f)
    except (OSError, ValueError):
        album_cache = {}                # none yet, or unreadable: every album is read
    targets, sources, playlists = target_tracks(
        client, cfg["sync"]["targets"], known,
        cfg["sync"].get("favorites_playlist", "Favorites"),
        cfg["sync"].get("playlist_tag", ""), previously_tagged, album_info, album_copies,
        cfg["sync"].get("singles_tag", ""), cfg["sync"].get("playlist_prefixes", ()),
        name_tags=dock_tags(cfg), all_singles=cfg["sync"].get("playlist_singles", False),
        album_cache=album_cache)
    unsplit_artists = set()
    dock_artists.apply_aliases(targets, cfg["sync"].get("artist_aliases", ()))
    album_labels = {}
    if cfg["sync"].get("primary_artist", True):
        by_label, album_labels = compilation_labels(
            client, targets, cfg["sync"].get("compilation_albums", ()), previous, album_info)
        dock_artists.tidy(targets, cfg["sync"].get("artist_names", ()), unsplit_artists,
                          cfg["sync"].get("compilation_albums", ()), by_label)
    genres, album_types, web_genres = plan_genres(client, cfg, targets, previous, album_info,
                                                  genre_fetch, playlists)
    # After the genres, which go by each song's real album.
    singles_min = cfg["sync"].get("singles_album_min", 4)
    singles_max = cfg["sync"].get("singles_max_tracks", 1)
    type_fetch = None
    if cfg["sync"].get("genre_lookup", False):       # the setting for outside lookups
        import dock_lookup
        type_fetch = genre_fetch or dock_lookup.Fetcher()
    shapes = release_shapes(client, targets, previous, album_info, singles_min, playlists,
                            type_fetch)
    dock_artists.group_singles(targets, shapes, singles_min, singles_max)
    loose = dock_artists.playlist_singles(targets, playlists, shapes, singles_max)
    if loose:
        log.info("%d song(s) alone from their album in #singles playlists: listed as "
                 "\"<Playlist> Singles\"", loose)
    separate_album_names(targets)        # after every other name change
    # Songs Navidrome re-numbered are followed, not fetched again (needs the final
    # names, which the plan's entries have).
    # A playlist the server can't read keeps its songs first: they aren't gone.
    unreadable_kept = keep_unreadable_playlists(previous, targets, playlists)
    # A Flow Aurral is rebuilding keeps its songs until the new list settles.
    unreadable_kept += [e for e in settle_flows(previous, targets, playlists, sources,
                                                cache_dir, clock, dry_run)
                        if e["id"] not in {k["id"] for k in unreadable_kept}]
    renamed = follow_new_ids(previous, targets, cache_dir, rename_fn, dry_run, sources,
                             still={e["id"] for e in unreadable_kept})
    if renamed:
        on_player = {renamed.get(k, k): v for k, v in (on_player or {}).items()}
        plays = {renamed.get(k, k): v for k, v in (plays or {}).items()}
        if on_any_player is not None:
            on_any_player = {renamed.get(k, k) for k in on_any_player}
    check_shrink(previous, targets, playlists, cache_dir, clock, dry_run,
                 kept={e["id"] for e in unreadable_kept})
    # After the rescan check: a library half-way through a rescan isn't asked song by song.
    missing_kept, missing_list = keep_missing_favorites(
        client, previous, targets, server or previous.get("server"), on_any_player, dry_run,
        skip={e["id"] for e in unreadable_kept})
    unreadable_kept += missing_kept
    if missing_list:
        playlists.append(missing_list)
    if not dry_run and album_cache:      # after the check: a rescan's empty answer isn't kept
        write_json_atomic(album_cache_path, album_cache)
    correct_formats(targets, cache_dir, dry_run)
    lossless_on = (bool(previous.get("lossless_playlists")) if player_kinds is None else
                   bool(LOSSLESS_PLAYERS.get(device, set()) & set(player_kinds)))
    lossless, lossless_lists = lossless_songs(
        client, cfg["sync"].get("lossless_tag", "") if lossless_on else "", targets,
        playlists, previous.get("lossless_playlists", ()))
    # Measured on an earlier run (AAC files are measured once they're cached).
    loud = loud_aac(previous.get("tracks", []) + previous.get("on_player", [])) \
        if lower_fn else set()
    return SimpleNamespace(previous=previous, server=server, device=device,
                           targets=targets, sources=sources, playlists=playlists,
                           unsplit_artists=unsplit_artists,
                           album_labels=album_labels, genres=genres,
                           album_types=album_types, web_genres=web_genres,
                           shapes=shapes, album_copies=album_copies,
                           unreadable_kept=unreadable_kept, on_player=on_player,
                           plays=plays, lossless=lossless,
                           lossless_lists=lossless_lists, loud=loud)


def prepare(client, cfg, cache_dir, show=None, convert_fn=convert,
            dry_run=False, disk_usage=shutil.disk_usage, clock=time.time,
            on_player=None, on_batch=None, cpu_count=None, on_progress=None,
            player_kinds=None, plays=None, players_full=False, peak_fn=None,
            lower_fn="auto", rename_fn=None, genre_fetch=None, probe_fn=probe_audio,
            on_any_player=None):
    """Bring the cache in line with the target. Returns a summary dict.

    on_any_player: song IDs on any player the dock syncs (Record.songs_on_any_player):
    favorites the server deleted are kept for those (keep_missing_favorites). None (no
    record) keeps none.

    show(screen, *args) draws a progress screen (optional).
    on_player: {song id: {encodings}} for songs confirmed on every player
    (Record.songs_on_every_player). When the cache is full, those songs'
    files make room for songs the player lacks (largest first) and aren't
    fetched again: the plan lists them under "on_player", so the sync keeps
    them. A player bigger than the cache then fills over several syncs.
    plays: Record.last_played(), {song id: epoch}. Songs not played in
    [sync] recent_play_months are dropped before songs that were.
    players_full: Record.every_player_full(). Then nothing is dropped: the songs
    it would make room for have nowhere to go (2026-11-02: a full Nano lost one
    cached song per check to songs it couldn't take).
    player_kinds: Record.active_player_kinds(), None if the record can't be
    read (then lossless stays as it was last run: no swapping either way).
    on_batch(manifest): called each time a batch of [sync] sync_batch_size
    new tracks is handed over mid-run (only with 2+ CPU cores).
    on_progress(started, total, batches, to_copy): as each track starts;
    to_copy also counts re-added songs reused from the cache.
    peak_fn(path): an MP3's decoded peak in dBFS (decoded_peak), and
    lower_fn(path, steps): lower it (lower; None = mp3gain isn't installed).
    Tests pass stand-ins. rename_fn(mapping): follow songs Navidrome gave new IDs
    in the record (Record.rename_songs). genre_fetch: dock_lookup's fetch (a
    stand-in in tests).
    """
    peak_fn = peak_fn or decoded_peak
    if lower_fn == "auto":
        lower_fn = lower if shutil.which(MP3GAIN) else None
    current = encoding(cfg["device"])
    max_bytes = int(float(cfg["sync"]["max_cache_gb"]) * 1e9)
    tracks_dir = os.path.join(cache_dir, "tracks")
    tmp_dir = os.path.join(cache_dir, "tmp")

    run = gather_songs(client, cfg, cache_dir, on_player, plays, player_kinds, clock,
                       dry_run, rename_fn, genre_fetch, lower_fn, on_any_player)
    (previous, server, device, targets, sources, playlists, unsplit_artists,
     album_labels, genres, album_types, web_genres, shapes, album_copies,
     unreadable_kept, on_player, plays, lossless, lossless_lists, loud) = (
        run.previous, run.server, run.device, run.targets, run.sources,
        run.playlists, run.unsplit_artists, run.album_labels, run.genres,
        run.album_types, run.web_genres, run.shapes, run.album_copies,
        run.unreadable_kept, run.on_player, run.plays, run.lossless,
        run.lossless_lists, run.loud)

    def format_of(t):
        return song_format(t, device, cfg["device"]["convert_to"], lossless, loud)

    def made_as(t):
        target = format_of(t)
        return encoding(cfg["device"], target) if target else "original"
    wanted = {output_name(t, format_of(t)): t for t in targets}
    existing = set(os.listdir(tracks_dir)) if os.path.isdir(tracks_dir) else set()
    # Their cache files stay too (found by song ID: kept entries after the first run
    # come from the plan's skipped list, which names no file).
    kept_stems = {os.path.splitext(safe_name(e["id"], "x"))[0] for e in unreadable_kept}
    held_files = {n for n in existing if os.path.splitext(n)[0] in kept_stems}
    to_remove = sorted(existing - wanted.keys() - held_files)   # incl. tracks kept earlier

    # A dropped file's real size stays in the plan, so the plan's total stays
    # right when the largest (usually lossless) files leave the cache.
    by_id = {t["id"]: t for t in targets}
    known_sizes = {t["id"]: t["size"]
                   for t in previous.get("tracks", []) + previous.get("on_player", [])
                   if t.get("size") and t["id"] in by_id
                   and base_label(t.get("encoding")) == made_as(by_id[t["id"]])}

    # Cached conversions made with different settings get re-done. Entries
    # from before encodings were recorded are assumed current. An MP3's
    # encoding may carry the steps that keep it from clipping ("mp3 v0 -1.5dB").
    kept = KeptTracks(cache_dir, tracks_dir, clock)
    newly_removed = [n for n in to_remove if n not in kept.items]
    earlier = (previous.get("tracks", []) + previous.get("on_player", [])
               + [e for e in kept.items.values() if "id" in e])
    made_with = {e["id"]: e.get("encoding") for e in earlier}
    # MP3s' decoded peaks at full level, dBFS (each measured once; CLIP_CEILING).
    peaks = {e["id"]: e["peak"] for e in earlier if e.get("peak") is not None}
    stale = {name for name, t in wanted.items()
             if name in existing and format_of(t)
             and base_label(made_with.get(t["id"])) not in (None, made_as(t))}

    def current_label(t):
        """The encoding of the song's file now, or the one it will be made with."""
        made = made_with.get(t["id"])
        return made if made and base_label(made) == made_as(t) else made_as(t)

    def is_mp3(name):
        return name.lower().endswith(".mp3")

    def is_aac(name, t):
        """A file kept as the server's AAC (or ALAC): measured, never lowered."""
        return not format_of(t) and (t.get("suffix") or "").lower() in AAC_SUFFIXES

    def checked_for_clipping(name, t):
        return is_mp3(name) or is_aac(name, t)

    def log_loud_aac(measured):
        for t in measured:
            if peaks.get(t["id"], -99) > CLIP_CEILING:
                log.info("AAC would clip (%+.2f dBFS): made into an MP3 and lowered on the "
                         "next check: %s", peaks[t["id"]], label(t))
    if lower_fn is None and any(is_mp3(n) for n in wanted):
        log.warning("%s isn't installed (run the installer again): MP3s aren't checked "
                    "for clipping", MP3GAIN)
    album_steps = {}                 # {album: mp3gain steps for all its MP3s}
    lowered = {"n": 0}               # MP3s lowered this run (they change players' files)

    def settle_albums():
        """Each album's steps: what its loudest MP3 needs, and never fewer than
        its files (here or on players) already have, so an album stays even."""
        for name, t in wanted.items():
            if is_mp3(name):
                need = steps_needed(peaks[t["id"]]) if t["id"] in peaks else 0
                key = album_key(t)
                album_steps[key] = max(album_steps.get(key, 0), need,
                                       label_steps(current_label(t)))

    def align():
        """Lower cached MP3s to their album's steps (seconds each, no re-encoding)."""
        changed = 0
        for name, t in wanted.items():
            path = os.path.join(tracks_dir, name)
            if not is_mp3(name) or name in stale or t["id"] not in peaks \
                    or not os.path.exists(path):
                continue
            have, want = label_steps(current_label(t)), album_steps.get(album_key(t), 0)
            if want <= have:
                continue
            tmp = os.path.join(tmp_dir, f"gain-{name}")
            try:
                shutil.copy2(path, tmp)
                lower_fn(tmp, want - have)
                fsync_file(tmp)
                os.replace(tmp, path)
                made_with[t["id"]] = gain_label(made_as(t), want)
                changed += 1
            except Exception:
                log.exception("Couldn't lower %s (next run tries again)", label(t))
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
        if changed:
            lowered["n"] += changed
            log.info("Lowered %d MP3(s) so they don't clip (whole albums by the same "
                     "amount; no re-encoding)", changed)

    # MP3s cached before the clipping check: measured once (about 3 s each).
    unmeasured = [(name, t) for name, t in wanted.items()
                  if lower_fn and name in existing and name not in stale
                  and checked_for_clipping(name, t) and t["id"] not in peaks]
    if unmeasured and dry_run:
        log.info("  would check %d cached tracks for clipping", len(unmeasured))
    elif unmeasured:
        log.info("Checking %d cached tracks for clipping", len(unmeasured))
        measured, measuring = {"n": 0}, threading.Lock()

        def measure(item):
            name, t = item
            try:
                peak = peak_fn(os.path.join(tracks_dir, name))
            except Exception as e:
                log.warning("Couldn't check %s for clipping (%s); next run tries again",
                            label(t), e)
                return
            with measuring:      # at full level: undo any steps the file already has
                peaks[t["id"]] = round(peak + label_steps(current_label(t)) * GAIN_STEP, 2)
                measured["n"] += 1
                if show and measured["n"] % 10 == 0:
                    show("preparing", "--done", str(measured["n"]), "--total",
                         str(len(unmeasured)), "--detail", f"Checking for clipping: {label(t)}")
        with ThreadPoolExecutor(resolve_workers(cfg["sync"].get("workers", "auto"))) as pool:
            list(pool.map(measure, unmeasured))
        log.info("Clipping check: %d of %d cached tracks would clip",
                 sum(peaks.get(t["id"], -99) > CLIP_CEILING for _, t in unmeasured),
                 len(unmeasured))
        log_loud_aac([t for name, t in unmeasured if is_aac(name, t)])
    if lower_fn:
        settle_albums()
    missing = [(name, t) for name, t in wanted.items()
               if name not in existing or name in stale]

    # Songs already on every player in their current encoding ("held") can
    # do without a cache file. Fetch songs the player lacks first (playlist
    # songs before the rest), then mirror held ones while there's room. An MP3
    # or AAC never checked for clipping isn't held: it's fetched to be checked.
    on_player = on_player or {}
    held = {name for name, t in wanted.items()
            if on_player.get(t["id"]) and on_player[t["id"]] <= {None, current_label(t)}
            and (not lower_fn or not checked_for_clipping(name, t) or t["id"] in peaks)}
    # A held song the last plan already had without a cache file (dropped to make
    # room for a song a player lacked) stays uncached: fetching it back whenever
    # room freed up, only for the next new song to drop it again, rewrote the same
    # files on the SD card over and over (2026-12-18: a 50 MB FLAC made into an ALAC
    # 6 times in a week; 138 such downloads, 5.6 GB). It returns if a player lacks it.
    was_uncached = {e.get("id") for e in previous.get("on_player", [])}
    refetch = [n for n, t in missing
               if n in held and n not in existing and t["id"] in was_uncached]
    if refetch:
        log.info("%d tracks dropped from the cache earlier stay uncached (on the players)",
                 len(refetch))
        missing = [(n, t) for n, t in missing if n not in set(refetch)]
    missing.sort(key=lambda nt: (nt[0] in held, not any(
        s.startswith("playlist:") for s in sources.get(nt[1]["id"], []))))

    log.info("Target: %d tracks (%d as %s, %d lossless); %d cached, %d to get (%d to "
             "re-convert), %d to remove", len(wanted),
             sum(made_as(t) == current for t in wanted.values()), current,
             sum(format_of(t) == "alac" for t in wanted.values()),
             len(wanted) - len(missing), len(missing), len(stale), len(newly_removed))
    if dry_run:
        for name, t in missing:
            how = f"convert to {made_as(t)}" if format_of(t) else "copy"
            log.info("  would get (%s, %s): %s", t.get("suffix"), how, label(t))
        for name in newly_removed:
            log.info("  would remove: %s", name)
        return {"total": len(wanted), "ready": len(wanted) - len(missing),
                "added": 0, "removed": 0, "skipped": []}

    os.makedirs(tracks_dir, exist_ok=True)
    dates = dock_room.new_dates(dock_room.read_dates(cache_dir), targets, playlists,
                                lambda t: last_played_at(t, {}), int(clock()))
    if dates != dock_room.read_dates(cache_dir):
        write_json_atomic(os.path.join(cache_dir, dock_room.DATES_FILE), dates)
    shutil.rmtree(tmp_dir, ignore_errors=True)    # leftovers from a cut-off run
    os.makedirs(tmp_dir)
    if lower_fn:
        align()                  # cached MP3s to their album's steps

    # Tracks that left every target: kept for the grace period (re-adding
    # one reuses the file), then deleted; sooner if space is short.
    reused = retire_unwanted(kept, to_remove, wanted, previous, tracks_dir, cache_dir,
                             int(cfg["sync"].get("removal_grace_days", 7)), disk_usage)

    missing_names = {n for n, _ in missing}
    covers, cover_cache, server_images = check_cached_covers(
        client, wanted, existing, missing_names, previous, kept, tracks_dir, tmp_dir, show)

    art_of, carried, no_art = put_album_covers(
        client, targets, wanted, existing, missing, missing_names, previous, cache_dir,
        tracks_dir, tmp_dir, clock, dry_run, show)

    fill_ogg_tags(wanted, existing, missing_names, tracks_dir, tmp_dir)

    # Download/convert in parallel: `workers` conversions at once, plus one
    # more thread so the next download overlaps the current conversion (helps
    # even on a single core). Space is reserved per track before it starts.
    workers = resolve_workers(cfg["sync"].get("workers", "auto"))
    slots = ConversionSlots(workers)
    lock, show_lock = threading.Lock(), threading.Lock()
    # The screens count songs a player lacks; songs already on every player are
    # fetched only while room lasts and join the count as they start (2026-11-11:
    # "Converting 3/1,026" with 657 of them on the iPod and never fetched).
    progress = {"added": 0, "started": 0, "reserved": 0, "offline": False,
                "total": sum(1 for name, _ in missing if name not in held)}
    skipped = []
    # A song too big for this cache even when it's empty (a tiny SD card, a
    # long DJ mix as FLAC) would stop every run at it - "no room" ends the
    # run - and nothing after it would ever arrive. Skip such songs instead.
    room = cache_room(cache_dir, max_bytes, disk_usage)
    too_big = [(n, t) for n, t in missing if int(t.get("size") or 0) > room * MAX_FILE_SHARE]
    if too_big:
        names = {n for n, _ in too_big}
        missing = [(n, t) for n, t in missing if n not in names]
        for _, t in too_big:                  # every run, so not a warning
            log.info("Skipping %s: %.0f MB is too big for this dock's cache (%.0f MB "
                     "of room; a song may use half)", label(t),
                     int(t.get("size") or 0) / 1e6, room / 1e6)
            skipped.append({"id": t["id"], "title": label(t), "error": False,
                            "reason": "too big for this dock's cache (more than half of it)"})
    progress["total"] = sum(1 for name, _ in missing if name not in held)
    if missing:
        log.info("Getting %d tracks with %d conversion worker(s)%s", progress["total"], workers,
                 f" (+{len(missing) - progress['total']} already on the players, while the "
                 "cache has room)" if len(missing) > progress["total"] else "")

    def prepare_one(name, t, need):
        conv = format_of(t)
        if progress["offline"]:
            # The server dropped out earlier in this run: don't try every
            # remaining track; the next check carries on.
            with lock:
                skipped.append({"id": t["id"], "title": label(t),
                                "reason": "server unreachable", "error": False})
                progress["reserved"] -= need
            return
        try:
            with lock:
                n = progress["started"]
                progress["started"] += 1
            if show:
                with show_lock:
                    show("preparing", "--done", str(n), "--total", str(progress["total"]),
                         "--detail", f"{'Converting' if conv else 'Downloading'}: {label(t)}")
            if on_progress:
                on_progress(n, progress["total"], handed["batches"], progress["total"] + reused)
            src = os.path.join(tmp_dir, f"src-{name}.{(t.get('suffix') or 'bin').lower()}")
            log.info("Downloading %s (%s, %.1f MB)", label(t), t.get("suffix"),
                     int(t.get("size") or 0) / 1e6)
            client.download(t["id"], src)
            real = sniff_suffix(src)
            if real and format_family(real) != format_family(t.get("suffix")):
                with lock:
                    formats_path = os.path.join(cache_dir, FORMATS_FILE)
                    try:
                        with open(formats_path) as f:
                            known = json.load(f)
                    except (OSError, ValueError):
                        known = {}
                    known[t["id"]] = real
                    write_json_atomic(formats_path, known)
                os.remove(src)
                raise WrongFormat(f"the server lists it as {t.get('suffix')} but sent "
                                  f"{real}: prepared as {real} next check")
            if conv == "alac" and not t.get("samplingRate"):
                t = {**t, **probe_fn(src)}      # the rate to keep (alac_rate)
            if conv:
                out = os.path.join(tmp_dir, name)
                with slots:
                    log.info("Converting %s (%s)", label(t), made_as(t))
                    began = time.monotonic()
                    convert_fn(src, out, audio_options(cfg["device"], conv, t),
                               t.get("duration"))
                    log.info("Conversion: %.1f s for %.1f min of audio (%s)",
                             time.monotonic() - began, (t.get("duration") or 0) / 60, made_as(t))
                os.remove(src)
            else:
                out = src
            if lower_fn and is_mp3(name):
                # Measured at full level; lowered to its album's steps, which grow if
                # this song needs more (album-mates made earlier follow at the end).
                peak = peak_fn(out)
                with lock:
                    peaks[t["id"]] = round(peak, 2)
                    key = album_key(t)
                    album_steps[key] = max(album_steps.get(key, 0), steps_needed(peak))
                    steps = album_steps[key]
                if steps:
                    lower_fn(out, steps)
                    log.info("Lowered %.1f dB so it doesn't clip (%+.2f dBFS at full level)%s: %s",
                             1.5 * steps, peak, "" if steps == steps_needed(peak)
                             else ", as its album", label(t))
                with lock:
                    made_with[t["id"]] = gain_label(made_as(t), steps)
            elif lower_fn and is_aac(name, t):
                peak = peak_fn(out)
                with lock:
                    peaks[t["id"]] = round(peak, 2)
                    made_with[t["id"]] = made_as(t)
                log_loud_aac([t])
            else:
                with lock:
                    made_with[t["id"]] = made_as(t)
            try:
                covers[t["id"]] = shrink_cover(out, cover_cache)
                if covers[t["id"]] == "none":
                    covers[t["id"]] = add_server_cover(out, t, client, server_images,
                                                       cover_cache)
            except SubsonicError as e:
                log.warning("Couldn't get the server's cover for %s (%s); next run "
                            "tries again", label(t), e)
            except Exception:
                log.exception("Couldn't shrink the cover of %s (kept as is)", label(t))
            if art_of.get(t["id"]):
                try:
                    if prepare_covers.embed_cover(out, cover_file(cache_dir, art_of[t["id"]])):
                        with lock:
                            carried[t["id"]] = art_of[t["id"]]
                    else:
                        with lock:
                            no_art[t["id"]] = art_of[t["id"]]
                except Exception:
                    with lock:
                        no_art[t["id"]] = art_of[t["id"]]
                    log.exception("Couldn't put the album cover in %s (kept its own)",
                                  label(t))
            try:
                if fill_missing_tags(out, t):
                    log.info("Filled in missing tags from the server: %s", label(t))
            except Exception:
                log.exception("Couldn't check the tags of %s (kept as is)", label(t))
            fsync_file(out)
            os.replace(out, os.path.join(tracks_dir, name))
            with lock:
                progress["added"] += 1
        except SubsonicError as e:
            with lock:
                if e.network:
                    if not progress["offline"]:
                        log.warning("Server unreachable (%s); stopping this batch, "
                                    "the next check will carry on", e)
                    progress["offline"] = True
                else:
                    log.warning("Couldn't download %s: %s", label(t), e)
                skipped.append({"id": t["id"], "title": label(t), "reason": str(e),
                                "error": not e.network})
        except WrongFormat as e:
            log.warning("%s: %s", label(t), e)
            with lock:
                skipped.append({"id": t["id"], "title": label(t), "reason": str(e),
                                "error": False})
        except Exception as e:      # one bad track shouldn't block the rest
            log.exception("Couldn't prepare %s", label(t))
            with lock:
                skipped.append({"id": t["id"], "title": label(t), "reason": str(e),
                                "error": True})
        finally:
            with lock:
                progress["reserved"] -= need

    # Only tracks actually in progress hold reserved space: hand the pool a new
    # track when a thread frees up, rather than queueing (and reserving for)
    # the whole batch at once - 432 queued FLACs reserved ~47 GB and tripped
    # the cache limit with the cache at 4.7 GB (2026-10-17).
    in_flight = threading.BoundedSemaphore(workers + 1)

    def entry(t):
        return {
            "id": t["id"],
            "title": t.get("title"), "artist": t.get("artist"),
            "album_artist": t.get("displayAlbumArtist") or t.get("albumArtist"),
            "album": t.get("album"), "track": t.get("track"),
            "disc": t.get("discNumber"), "year": t.get("year"),
            "duration": t.get("duration"), "genre": genres.get(t["id"]),
            **({"folder_album": t["folder_album"]} if t.get("folder_album") else {}),
            "source_suffix": t.get("suffix"),
            **({"mbid": t["musicBrainzId"]} if t.get("musicBrainzId") else {}),
            "converted": bool(format_of(t)),
            "encoding": current_label(t),
            **({"peak": peaks[t["id"]]} if t["id"] in peaks else {}),
            "sources": sources.get(t["id"], []),
            **({"cover": covers[t["id"]], "cover_max": COVER_MAX}
               if covers.get(t["id"], "unchecked") != "unchecked" else {}),
        }

    def size_of_uncached(t):
        if t["id"] in known_sizes:
            return {"size": known_sizes[t["id"]]}
        return {"estimate": estimated_size(t, format_of(t), cfg["device"])}

    def build_manifest(waiting=False):
        """The plan from what's cached now. waiting=True (a batch handed over
        mid-run): songs not prepared yet are listed as skipped ("waiting to
        be prepared"), so the sync keeps them on the player, and the plan is
        marked "interim": a sync holding it stays on to take the next one."""
        ready, uncached = [], []
        for name, t in wanted.items():
            path = os.path.join(tracks_dir, name)
            if os.path.exists(path):
                ready.append({"file": f"tracks/{name}", "size": os.path.getsize(path),
                              **entry(t),
                              **({"art": carried[t["id"]]} if carried.get(t["id"]) else
                                 {"art_skipped": no_art[t["id"]]} if no_art.get(t["id"])
                                 else {})})
            elif name in held:                                      # no file needed
                uncached.append({**entry(t), **size_of_uncached(t),
                                 **({"art": art_of[t["id"]]} if art_of.get(t["id"]) else {})})
        held_ids = {t["id"] for t in uncached}
        not_ready = [s for s in skipped if s["id"] not in held_ids]
        if waiting:
            listed = held_ids | {t["id"] for t in ready} | {s["id"] for s in not_ready}
            not_ready += [{"id": t["id"], "title": label(t), "reason": "waiting to be prepared",
                           "error": False} for t in wanted.values() if t["id"] not in listed]
        not_ready = [{**s, "encoding": made_as(by_id[s["id"]]),
                      "source_suffix": by_id[s["id"]].get("suffix"),
                      **size_of_uncached(by_id[s["id"]])} for s in not_ready]
        # Songs of a playlist the server can't read right now: kept on the players as
        # they were (their last plan entries), never removed for it.
        not_ready += [{**{k: v for k, v in e.items() if k != "file"},
                       "reason": e.get("reason") or
                       "its playlist can't be read on the server right now",
                       "error": False} for e in unreadable_kept]
        return {
            "targets": cfg["sync"]["targets"], "device": device,
            "playlist_tag": cfg["sync"].get("playlist_tag", ""),
            **({"make_room_months": months} if cfg["sync"].get("make_room", False) else {}),
            **({"make_room_albums": True} if cfg["sync"].get("make_room", False)
               and cfg["sync"].get("make_room_albums", True) else {}),
            **({"favorite_rating": cfg["sync"].get("favorite_rating", 4)}
               if cfg["sync"].get("favorite_rating", 4) else {}),
            **({"favorite_flow_albums": True}
               if cfg["sync"].get("favorite_flow_albums", False) else {}),
            **({"favorite_on_the_go": True}
               if cfg["sync"].get("favorite_on_the_go", False) else {}),
            **({"server": server} if server else {}),
            **({"lossless_playlists": lossless_lists} if lossless_lists else {}),
            **({"unsplit_artists": sorted(unsplit_artists)} if unsplit_artists else {}),
            "tracks": ready, "on_player": uncached, "playlists": playlists,
            "skipped": not_ready, "kept_after_removal": len(kept.items),
            **({"album_types": album_types} if album_types else {}),
            **({"web_genres": web_genres} if web_genres else {}),
            **({"album_labels": album_labels} if album_labels else {}),
            **({"release_shapes": shapes} if shapes else {}),
            **({"album_copies": album_copies} if album_copies else {}),
            **({"interim": True} if waiting else {}),
        }

    # Concurrent batches (Pi with 2+ cores): every `batch` newly prepared
    # tracks, hand the plan so far to the sync (on_batch asks for a sync of a
    # docked iPod), while the remaining conversions carry on.
    batch = batch_size(cfg["sync"].get("sync_batch_size", "auto"), len(missing),
                       cpu_count or os.cpu_count() or 1)
    if batch and len(missing) > batch:
        log.info("Handing new music to a docked iPod every %d tracks", batch)
    handed = {"added": 0, "batches": 0}

    def hand_over():
        with lock:
            manifest = build_manifest(waiting=True)
            done = progress["added"]
        manifest["generated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_json_atomic(os.path.join(cache_dir, "manifest.json"), manifest)
        handed["added"], handed["batches"] = done, handed["batches"] + 1
        log.info("Batch %d ready (%d new tracks so far): a docked iPod can sync it "
                 "while the rest are prepared", handed["batches"], done)
        if on_batch:
            on_batch(manifest)

    # Cache files of held songs: dropped only to make room for a song the
    # player lacks, never for another held one (no churn). Songs not played
    # lately go first, largest first within each group.
    months = cfg["sync"].get("recent_play_months", 3)       # 0.25 = about a week
    recent_since = clock() - months * 30 * DAY

    def played_lately(t):
        return bool(months) and last_played_at(t, plays or {}) >= recent_since
    evictable = [] if players_full else sorted(
        (n for n in held if n in existing and n not in missing_names),
                       key=lambda n: (played_lately(wanted[n]),
                                      -os.path.getsize(os.path.join(tracks_dir, n))))
    evicted = 0

    def run_one(name, t, need):
        try:
            prepare_one(name, t, need)
        finally:
            in_flight.release()

    with ThreadPoolExecutor(max_workers=workers + 1) as pool:
        futures = []
        for i, (name, t) in enumerate(missing):
            conv = format_of(t)
            need = int(t.get("size") or 0) * (2 if conv else 1)
            in_flight.acquire()
            if batch and progress["added"] - handed["added"] >= batch:
                hand_over()
            if progress["offline"]:
                in_flight.release()
                with lock:
                    skipped += [{"id": t2["id"], "title": label(t2),
                                 "reason": "server unreachable", "error": False}
                                for _, t2 in missing[i:]]
                break
            with lock:
                reason = no_room(cache_dir, need + progress["reserved"], max_bytes, disk_usage)
                while reason and kept.items:        # kept tracks never block new music
                    kept.drop(kept.oldest(), "making room for new music")
                    reason = no_room(cache_dir, need + progress["reserved"], max_bytes,
                                     disk_usage)
                while reason and evictable and name not in held:
                    gone = evictable.pop(0)
                    known_sizes[wanted[gone]["id"]] = os.path.getsize(os.path.join(tracks_dir, gone))
                    os.remove(os.path.join(tracks_dir, gone))
                    evicted += 1
                    log.info("Cache full: dropped %s from the cache (it's on the player)",
                             label(wanted[gone]))
                    reason = no_room(cache_dir, need + progress["reserved"], max_bytes,
                                     disk_usage)
                if not reason:
                    progress["reserved"] += need
                    if name in held:
                        progress["total"] += 1      # a held song that fits after all
            if reason:
                in_flight.release()
                rest = [t2 for n2, t2 in missing[i:] if n2 not in held]
                if rest and players_full:
                    log.info("Cache full and every player is full: %d tracks wait for "
                             "a player with room", len(rest))
                elif rest:
                    log.warning("Stopping early: %s (%d tracks wait for the next run)",
                                reason, len(rest))
                else:
                    log.info("Cache full: %d tracks already on the player stay uncached",
                             len(missing) - i)
                with lock:
                    skipped += [{"id": t2["id"], "title": label(t2), "reason": reason,
                                 "error": False} for t2 in rest]
                break
            futures.append(pool.submit(run_one, name, t, need))
        for f in futures:
            f.result()
    kept.save()
    added = progress["added"]
    if lower_fn and added:
        settle_albums()          # a song made this run may have needed more steps
        align()                  # than album-mates made before it

    shutil.rmtree(tmp_dir, ignore_errors=True)

    manifest = build_manifest()
    skipped = manifest["skipped"]
    # Runs every few minutes: only write the plan when it changed (spares the
    # SD card; "generated" then says when the plan last changed). After a
    # batch hand-over the file on disk is an interim plan: always replace it.
    if handed["batches"] or \
            {k: v for k, v in previous.items() if k != "generated"} != manifest:
        manifest["generated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_json_atomic(os.path.join(cache_dir, "manifest.json"), manifest)
    if evicted:
        log.info("Dropped %d cached tracks that are on the player, to make room", evicted)
    return {"total": len(wanted), "ready": len(manifest["tracks"]) + len(manifest["on_player"]),
            "added": added, "removed": len(newly_removed), "skipped": skipped,
            "evicted": evicted, "batches": handed["batches"], "lowered": lowered["n"]}


def show_plan(manifest):
    """Describe what the next sync would put on the player (from the manifest)."""
    if not manifest:
        return "No manifest yet: the prepare job hasn't run."
    tracks = {t["id"]: t for t in manifest.get("tracks", [])}
    sources = ", ".join(manifest.get("targets", []))
    if manifest.get("playlist_tag"):
        sources += f" + playlists tagged {manifest['playlist_tag']}"
    lines = [f"Staged {manifest.get('generated')} for {manifest.get('device')} "
             f"from {sources}:",
             f"  {len(tracks)} tracks ready, "
             f"{sum(t['size'] for t in tracks.values()) / 1e6:.0f} MB "
             f"(each stored once, however many lists it's in)"]
    combos = {}
    for t in tracks.values():
        key = " + ".join(t.get("sources") or ["?"])
        combos[key] = combos.get(key, 0) + 1
    for key, n in sorted(combos.items()):
        lines.append(f"    {n:4d} from {key}")
    if manifest.get("on_player"):
        lines.append(f"  {len(manifest['on_player'])} on the player but not cached "
                     f"(cache full; the sync keeps them)")
    if manifest.get("skipped"):
        lines.append(f"  {len(manifest['skipped'])} not ready (see manifest 'skipped')")
    if manifest.get("kept_after_removal"):
        lines.append(f"  {manifest['kept_after_removal']} removed track(s) still cached "
                     f"for the grace period")
    listed = {**{t["id"]: t for t in manifest.get("on_player", [])}, **tracks}
    for pl in manifest.get("playlists", []):
        ids = pl["song_ids"]
        albums = []
        for i in ids:
            a = listed.get(i, {}).get("album") or "?"
            if a not in albums:
                albums.append(a)
        missing = sum(1 for i in ids if i not in listed)
        via = {"tag": " [tagged]", "config": " [config]"}.get(pl.get("via"), "")
        lines.append(f"  iPod playlist {pl['name']!r}{via}: {len(ids)} songs from "
                     f"{len(albums)} album(s): {', '.join(albums)}"
                     + (f" ({missing} not ready)" if missing else ""))
    return "\n".join(lines)


def show_genres(config_path=None):
    """The --genres preview: the current targets with the [genres] list
    applied, from the server (nothing is written)."""
    try:
        cfg = dock_config.load(config_path)
    except dock_config.ConfigError as e:
        log.error("%s", e)
        return 1
    client = Client(cfg["server"]["url"], cfg["server"]["username"],
                    cfg["server"]["password"])
    previous = read_manifest(os.path.expanduser(cfg["sync"]["cache_dir"]))
    known = {p["target"]: p["id"] for p in previous.get("playlists", []) if p.get("id")}
    album_info = {}
    try:
        songs, _, playlists = target_tracks(client, cfg["sync"]["targets"], known,
                                    cfg["sync"].get("favorites_playlist", "Favorites"),
                                    cfg["sync"].get("playlist_tag", ""),
                                    album_info=album_info,
                                    singles_tag=cfg["sync"].get("singles_tag", ""),
                                    name_tags=dock_tags(cfg),
                                    all_singles=cfg["sync"].get("playlist_singles", False))
        genres, _, _ = plan_genres(client, cfg, songs, previous, album_info,
                                   playlists=playlists)
    except (SubsonicError, PrepareError) as e:
        log.error("Couldn't read the targets: %s", e)
        return 1
    print("\n".join(dock_genres.summary(songs, genres)))
    return 0


def update_args():
    """DOCK READY's line about a new version (dock_update.py)."""
    import dock_update
    line = dock_update.note(dock_update.load_state())
    return ["--update-note", line] if line else []


COMING_BACK = "coming_back.json"   # in the cache: songs last found coming back


def pending_args(manifest, cache_dir=None):
    """DOCK READY arguments saying what the next sync will do to the most
    recently synced player (+adds, -removes), or [] if none synced yet. With
    `cache_dir`, songs taken off to make room that have been played lately
    count as adds: the sync brings them back (dock_room.coming_back)."""
    try:
        import ipod_handler
        from dock_record import Record
        record = Record()
        try:
            player = record.last_synced_player()
            if not player:
                return update_args()
            records = record.tracks(player["guid"])
            counted = ipod_handler.counted_ids(record, player["guid"], records)
            back = (dock_room.coming_back(manifest, cache_dir, record, player["guid"],
                                          time.time()) if cache_dir else set())
        finally:
            record.close()
        add, remove = ipod_handler.pending_changes(manifest, counted)
        add += len(back)
        lossless, other, held = ipod_handler.conversions_ready(
            manifest, records, player.get("swaps_no_room"))
        return ["--pending-add", str(add), "--pending-remove", str(remove),
                "--pending-lossless", str(lossless), "--pending-format", str(other),
                "--swaps-no-room", str(held),
                "--player-full", str(int(bool(player.get("full")))), *update_args(),
                "--last-sync", str(int(player["last_sync"]))]
    except Exception:
        log.exception("Couldn't work out the next sync's changes")
        return []


def safe_hours_args(window, connected, screen, now=None):
    """What a finished run should draw for safe hours, or None for nothing
    special. A docked player shows SAFE HOURS while the window is open (user,
    2026-10-31: DOCK READY left people guessing); once it's closed or the player
    is gone, DOCK READY comes back. A SAFE HOURS already up stays, since a sync
    may have left its own detail there."""
    import dock_safehours
    if not (connected and dock_safehours.active(window, now)):
        return ["idle"] if screen == "safehours" else None
    if screen not in (None, "idle", "preparing", "restoring"):
        return None
    end = dock_safehours.clock_text(dock_safehours.window_end(window, now))
    return ["safehours", "--detail", f"Syncs resume at {end}"]


def rename_in_record(mapping):
    """prepare's rename_fn: songs Navidrome gave new IDs, followed in the record."""
    from dock_record import Record
    record = Record()
    try:
        return record.rename_songs(mapping)
    finally:
        record.close()


def played_again(cache_dir):
    """True if songs taken off the last-synced player to make room have just been
    played again (in Navidrome's web or desktop app, user 2026-11-04), so its next
    sync brings them back. Only new ones count, so a docked player isn't asked to
    sync again every check. Remembered in COMING_BACK."""
    try:
        from dock_record import Record
        record = Record()
        try:
            player = record.last_synced_player()
            back = sorted(dock_room.coming_back(read_manifest(cache_dir), cache_dir, record,
                                                player["guid"], time.time())) if player else []
        finally:
            record.close()
    except Exception:
        log.exception("Couldn't check for songs played again (continuing)")
        return False
    path = os.path.join(cache_dir, COMING_BACK)
    try:
        with open(path) as f:
            before = set(json.load(f))
    except (OSError, ValueError):
        before = set()
    if set(back) != before:
        write_json_atomic(path, back)
    new = set(back) - before
    if new:
        log.info("%d song(s) taken off to make room were played again: the next sync "
                 "brings them back", len(new))
    return bool(new)


def has_pending(idle_args):
    """True if DOCK READY's arguments say the next sync changes something. Songs
    waiting for a full player don't: a sync would only show PLAYER FULL again, so
    a docked one isn't re-plugged for them. Removals and swaps still count."""
    a = dict(zip(idle_args[1::2], idle_args[2::2]))
    keys = ["--pending-remove", "--pending-lossless", "--pending-format"]
    if not int(a.get("--player-full", 0)):
        keys.append("--pending-add")
    return any(int(a.get(k, 0)) for k in keys)


def resync_coming():
    """True if a sync of a docked iPod has been asked for and not started
    yet (a request waiting, or musicdock-resync re-plugging the iPod)."""
    import dock_resync
    if os.path.exists(dock_resync.REQUEST):
        return True
    r = subprocess.run(["systemctl", "is-active", "musicdock-resync.service"],
                       capture_output=True, text=True)
    return r.stdout.strip() in ("active", "activating")


def sync_running():
    """True while a sync (musicdock-sync@*) is running: the iPod comes first."""
    r = subprocess.run(["systemctl", "list-units", "--type=service", "--no-legend",
                        "--state=active,activating", "musicdock-sync@*"],
                       capture_output=True, text=True)
    return bool(r.stdout.strip())


def wait_for_syncs(check=sync_running, sleep=time.sleep, poll=15):
    """Wait until no sync is running (a docked iPod gets the dock first).
    Returns the seconds waited."""
    waited = 0
    while check():
        if waited == 0:
            log.info("A sync is running; checking for new music once it's done")
        sleep(poll)
        waited += poll
    return waited


# ------------------------------------------------------------------ main ----
def limit_malloc_arenas(n=2):
    """Cap glibc's per-thread malloc arenas (call before starting threads).

    Each worker thread otherwise gets its own arena (up to 64 MB on 64-bit),
    which keeps freed memory: on a Zero 2 W (415 MB) a run grew to ~230 MB
    over 116 tracks and was OOM-killed (2026-10-23). Same as setting
    MALLOC_ARENA_MAX. Returns False where there's no glibc (e.g. macOS).
    """
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        return bool(libc.mallopt(-8, n))       # M_ARENA_MAX
    except (OSError, AttributeError):
        return False


def main(argv=None):
    limit_malloc_arenas()
    p = argparse.ArgumentParser(description="SongDock prepare job")
    p.add_argument("--config", help="config.toml path (default: %s)" % dock_config.DEFAULT_PATH)
    p.add_argument("--cache-dir", help="override cache_dir from the config")
    p.add_argument("--dry-run", action="store_true", help="show the plan only")
    p.add_argument("--show-plan", action="store_true",
                   help="print what the next sync would put on the player, from "
                        "the last run's manifest (no network)")
    p.add_argument("--genres", action="store_true",
                   help="show which genre each synced album gets on the player "
                        "([genres] in the config); reads the server, changes nothing")
    p.add_argument("--preview-dir", metavar="DIR",
                   help="save screens as PNGs instead of drawing on the panel")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.show_plan:
        try:
            cfg = dock_config.load(args.config)
        except dock_config.ConfigError as e:
            log.error("%s", e)
            return 1
        print(show_plan(read_manifest(os.path.expanduser(
            args.cache_dir or cfg["sync"]["cache_dir"]))))
        return 0

    if args.genres:
        return show_genres(args.config)

    try:
        os.nice(19)          # conversion must never slow a sync down
    except OSError:
        pass

    if not args.dry_run and shutil.which("systemctl"):
        wait_for_syncs()

    try:
        cfg = dock_config.load(args.config)
    except dock_config.ConfigError as e:
        log.error("%s", e)
        return 1
    cache_dir = os.path.expanduser(args.cache_dir or cfg["sync"]["cache_dir"])
    os.makedirs(cache_dir, exist_ok=True)

    lock = open(os.path.join(cache_dir, ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.info("Another prepare run is in progress; exiting")
        return 0

    from dock_sync import Screen
    screen = Screen(args.preview_dir)
    previous = read_manifest(cache_dir)
    # Restoring a new or wiped iPod (dock_restore): PREPARE & SYNC counts songs on the
    # iPod out of all of them, and RESTORING (if dock_restore.SCREEN) replaces PREPARING.
    import dock_restore
    restore = None if args.dry_run else dock_restore.for_last_player(previous)

    def show(name, *screen_args):
        if args.dry_run:
            return
        if restore and dock_restore.SCREEN and name == "preparing":
            a = dict(zip(screen_args[::2], screen_args[1::2]))
            name, *screen_args = dock_restore.screen_args(
                restore, f"Preparing {int(a.get('--done', 0)):,}/{int(a.get('--total', 0)):,}")
        try:
            # dock_status checks --only-over under the panel lock.
            screen.show(name, *screen_args, "--only-over", DRAW_OVER)
        except Exception:
            log.exception("Screen update failed (continuing)")

    client = Client(cfg["server"]["url"], cfg["server"]["username"],
                    cfg["server"]["password"])
    if not args.dry_run:
        # Plays queued by a sync while the server was down go out from here
        # too, so they don't wait for the next dock.
        try:
            import dock_plays
            from dock_record import Record
            record = Record()
            if record.unsent_count()[0]:
                dock_plays.upload_plays(client, record)
            dock_plays.upload_favorites(client, record)
            record.close()
        except Exception:
            log.exception("Couldn't send queued plays (they stay queued)")

    # What every player already holds (its cache files can go when space is
    # short). Unreadable record = nothing held: the cache just stops filling.
    try:
        from dock_record import Record
        record = Record()
        try:
            on_player = record.songs_on_every_player()
            on_any_player = record.songs_on_any_player()
            players_full = record.every_player_full()
            player_kinds = record.active_player_kinds()
            plays = record.last_played()
        finally:
            record.close()
    except Exception:
        log.exception("Couldn't read what's on the players (keeping every cached track)")
        on_player, player_kinds, plays = {}, None, {}
        players_full = False
        on_any_player = None

    def ask_for_sync(manifest, batch=False):
        """A docked (ejected) iPod gets new music without being re-plugged by
        hand: musicdock-resync (root) re-plugs it if one is there. Only when
        the plan changes something for the last-synced player. While a sync
        is still running, a mid-run batch skips it (the next batch asks
        again); the end of the run waits for that sync, then asks."""
        if args.dry_run or args.preview_dir or not cfg["device"].get("auto_resync", True):
            return
        if not has_pending(["idle"] + pending_args(manifest, cache_dir)):
            return
        if shutil.which("systemctl") and sync_running():
            if batch:
                log.info("A sync is still running: this batch goes with the next one")
                return
            # End of the run: no later batch would ask again, so wait for the
            # running sync, then ask if the full plan still has changes -
            # unless that sync already asked for the next one (its follow-up).
            wait_for_syncs()
            if resync_coming():
                log.info("The next sync is already on its way")
                return True
            if not has_pending(["idle"] + pending_args(manifest, cache_dir)):
                return False
        try:
            import dock_resync
            dock_resync.request()
            log.info("New changes for the iPod: a docked iPod will sync now")
            return True
        except OSError as e:
            log.warning("Couldn't ask for a sync of a docked iPod: %s", e)
        return False

    # PREPARE & SYNC: while a batch sync runs, the sync draws the combined
    # screen; this keeps its "Converting n/total" current between the
    # sync's own redraws (dock_status rate-limits both).
    import dock_progress
    run_id = int(time.time())

    def on_progress(done, total, batches, to_copy=None):
        if args.dry_run or args.preview_dir:
            return
        dock_progress.write_prepare(run_id, done, total, batches, to_copy)
        try:
            import dock_status
            state = dock_status.load_state()
            if state.get("screen") != "prepsync" or \
                    time.time() - state.get("last_draw", 0) < dock_status.MIN_PROGRESS_INTERVAL:
                return
            synced, syncs = dock_progress.copied(run_id)
            extra = (["--restored", str(restore["have"] + synced),
                      "--restore-total", str(restore["total"])] if restore else [])
            screen.show(*dock_progress.screen_args(dock_progress.running_prepare() or
                                                   {"done": done, "total": total},
                                                   synced, syncs),
                        *extra, "--only-over", "prepsync")
        except Exception:
            log.exception("PREPARE & SYNC redraw failed (continuing)")

    idle_now = None

    def release_run_screen():
        """The run is over without a last sync to end it: put DOCK READY over
        a PREPARE & SYNC left on screen (never over a running sync's)."""
        if args.dry_run or args.preview_dir or not shutil.which("systemctl"):
            return
        try:
            import dock_status
            if dock_status.load_state().get("screen") == "prepsync" and not sync_running():
                screen.show(*(idle_now or ["idle"]), "--only-over", "prepsync", "--force")
        except Exception:
            log.exception("Couldn't take PREPARE & SYNC down (continuing)")

    # A PREPARE & SYNC from a run that ended without its last sync (e.g. the
    # iPod was unplugged): nothing else will end it, so this run does.
    if not dock_progress.running_prepare():
        dock_progress.clear_run()
        release_run_screen()

    summary = None
    try:
        summary = prepare(client, cfg, cache_dir, show=show, dry_run=args.dry_run,
                          on_player=on_player, on_progress=on_progress, player_kinds=player_kinds, plays=plays,
                          on_any_player=on_any_player,
                          players_full=players_full, rename_fn=rename_in_record,
                          on_batch=lambda m: ask_for_sync(m, batch=True))
    except SubsonicError as e:
        if e.network:
            # Wi-Fi or server down: expected now and then, not a failure.
            log.warning("Server unreachable (%s); trying again at the next check", e)
            return 0
        log.error("Prepare failed: %s", e)
        return 1
    except HeldBack as e:
        log.warning("Held back, %s", e)
        return 0
    except PrepareError as e:
        log.error("Prepare failed: %s", e)
        return 1
    finally:
        if summary is None:                 # failed or stopped: no run to show
            dock_progress.clear_run()
            release_run_screen()

    idle = ["idle", "--ready", str(summary["ready"]), "--total", str(summary["total"])]
    if not args.dry_run:
        idle += pending_args(read_manifest(cache_dir), cache_dir)
    pending = list(idle)                    # DOCK READY's arguments: what's left to sync
    if not args.dry_run and dock_restore.SCREEN:
        info = dock_restore.for_last_player(read_manifest(cache_dir))
        if info:
            a = dict(zip(idle[1::2], idle[2::2]))
            adds = int(a.get("--pending-add", 0))
            idle = dock_restore.screen_args(
                info, f"Next sync: +{adds:,}" if adds else "Preparing the next part")
    prev_ready = len(previous.get("tracks", [])) + len(previous.get("on_player", []))
    # Lowered MP3s count too: a docked iPod needs the new files (2026-11-04: 3,646
    # songs lowered, 0 added, and the docked Classic wasn't asked to sync).
    changed = (summary["added"] or summary["removed"] or summary.get("lowered")
               or prev_ready != summary["ready"])
    if not args.dry_run and not args.preview_dir and played_again(cache_dir):
        changed = True           # a docked iPod gets them back now, not at its next dock
    if args.preview_dir:
        if changed:
            show(*idle)
    elif not args.dry_run:
        # Redraw only when what DOCK READY would say differs from what's up
        # (dock_status checks --only-over under the panel lock).
        import dock_safehours
        import dock_status
        import dock_update
        state = dock_status.load_state()
        rest = None
        try:
            rest = safe_hours_args(dock_safehours.from_config(cfg), dock_update.player_connected(),
                                   state.get("screen"))
        except Exception:
            log.exception("Couldn't check safe hours (continuing)")
        if rest and rest[0] == "safehours":
            screen.show(*rest, "--only-over", DRAW_OVER)
        elif rest:
            screen.show(*idle, "--only-over", "safehours")
        elif state.get("screen") in (None, "idle", "preparing", "restoring") and \
                state.get("argv") != idle:
            show(*idle)
    log.info("Done: %d/%d ready (%d added, %d removed, %d skipped)",
             summary["ready"], summary["total"], summary["added"],
             summary["removed"], len(summary["skipped"]))
    # A run with concurrent batches stays one job on screen until its last
    # sync ends: mark it final before asking for that sync (the sync then
    # shows PREPARE & SYNC and finishes with SAFE TO REMOVE). Otherwise the
    # run ends here.
    idle_now = idle
    batched = bool(summary.get("batches")) and dock_progress.running_prepare() is not None
    asked = False
    if changed and not args.dry_run and not args.preview_dir and has_pending(pending):
        if batched:
            dock_progress.mark_final()
        asked = ask_for_sync(read_manifest(cache_dir))
    if not (asked and batched):
        dock_progress.clear_run()
        release_run_screen()
    # Exit non-zero on real errors so `systemctl --failed` shows them; running
    # out of room is a limit, not an error.
    return 1 if any(s["error"] for s in summary["skipped"]) else 0


if __name__ == "__main__":
    sys.exit(main())
