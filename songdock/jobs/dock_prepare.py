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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import dock_artists  # noqa: E402
import dock_config  # noqa: E402
import dock_genres  # noqa: E402
import dock_lookup  # noqa: E402
import dock_room  # noqa: E402
from subsonic import Client, SubsonicError  # noqa: E402

log = logging.getLogger("dock_prepare")

NATIVE_FORMATS = {"stock_ipod": {"mp3", "m4a", "aac"}}   # play without conversion

# convert_to target -> file extension. MP3 is the default: ffmpeg's built-in
# AAC encoder adds audible high-frequency artifacts (measured; see CLAUDE.md),
# and the Pi has no better AAC encoder. LAME measured clean and is ~4x faster
# on the Pi Zero.
EXTENSIONS = {"mp3": "mp3", "alac": "m4a", "aac": "m4a"}
# Only these become lossless output: a lossy source is never "upgraded"
# (user's rule, 2026-10-26). m4a isn't listed: it may be AAC, and an ALAC one
# plays as it is, unless it's hi-res (hires_alac).
LOSSLESS_SOURCES = {"flac", "wav", "aif", "aiff", "ape", "wv"}
HIRES_MIN_KBPS = 800
# Which players make a #lossless tag count, per cache format: without one,
# nobody gets files a cheap MP3 player may not play (user, 2026-10-30).
LOSSLESS_PLAYERS = {"stock_ipod": {"stock"}, "rockbox_no_flac": {"rockbox"},
                    "rockbox_basic": {"rockbox"}}


def encoding(device_cfg, target=None):
    """Short description of the current conversion settings, e.g. "mp3 v0".

    Stored per track in the manifest, so changing a setting (like
    mp3_quality) re-converts tracks made with the old one. target: the
    song's own format (song_format), else the dock's convert_to.
    """
    target = target or device_cfg["convert_to"]
    if target == "mp3":
        return f"mp3 {device_cfg['mp3_quality'].lower()}"
    if target == "aac":
        return f"aac {device_cfg['aac_bitrate']}"
    return "alac 16"          # "alac" = made before hi-res was brought down


def alac_rate(track):
    """Sample rate for a song's ALAC file: as it is up to 48 kHz, else the
    rate it's a multiple of (96 -> 48, 88.2 -> 44.1). Unknown = 44.1."""
    rate = int(track.get("samplingRate") or 0)
    if not rate:
        return 44100
    if rate <= 48000:
        return rate
    return 44100 if rate % 44100 == 0 else 48000


def probe_audio(path):
    """{"samplingRate", "bitDepth"} of a file's audio, read by ffprobe, for servers
    that don't say (Aurral). {} if it can't tell."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                            "-show_entries", "stream=sample_rate,bits_per_raw_sample,"
                            "bits_per_sample", "-of", "json", path],
                           capture_output=True, text=True, timeout=60)
        stream = json.loads(r.stdout or "{}").get("streams", [{}])[0]
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return {}
    out = {}
    try:
        if int(stream.get("sample_rate") or 0):
            out["samplingRate"] = int(stream["sample_rate"])
        depth = int(stream.get("bits_per_raw_sample") or 0) or int(
            stream.get("bits_per_sample") or 0)
        if depth:
            out["bitDepth"] = depth
    except (TypeError, ValueError):
        pass
    return out


# LAME's published average bitrates for -V0 to -V9.
MP3_VBR_KBPS = (245, 225, 190, 175, 165, 130, 115, 100, 85, 65)


def estimated_size(track, target, device_cfg):
    """About how big a song's prepared file will be, before it's made. ALAC
    is about a FLAC's size at the same quality (a real 24/96 FLAC: 112 MB to
    36.6 MB, this says 37.3)."""
    size = int(track.get("size") or 0)
    if not target:
        return size
    if target == "alac":
        depth = int(track.get("bitDepth") or 0) or 16
        rate = int(track.get("samplingRate") or 0)
        return int(size * min(1, 16 / depth) * (alac_rate(track) / rate if rate else 1))
    quality = device_cfg["mp3_quality"].lower() if target == "mp3" else device_cfg["aac_bitrate"].lower()
    if quality.startswith("v"):
        kbps = MP3_VBR_KBPS[int(quality[1:])]
    else:
        kbps = int(quality.rstrip("k"))
    return int(track.get("duration") or 0) * kbps * 125


def audio_options(device_cfg, target=None, track=None):
    """ffmpeg audio options for a song's format (default: convert_to)."""
    target = target or device_cfg["convert_to"]
    if target == "mp3":
        q = device_cfg["mp3_quality"].lower()
        rate = ["-q:a", q[1:]] if q.startswith("v") else ["-b:a", q]   # VBR or CBR
        return ["-c:a", "libmp3lame", *rate,
                "-id3v2_version", "3"]          # ID3v2.3: what old iPods read
    if target == "alac":
        # Stock iPods are believed not to play ALAC above 16-bit / 48 kHz.
        # Triangular dither applies only when bits are dropped: 16-bit
        # sources stay bit-exact.
        return ["-c:a", "alac", "-af", f"aresample={alac_rate(track or {})}:osf=s16p"
                ":dither_method=triangular"]
    return ["-c:a", "aac", "-b:a", device_cfg["aac_bitrate"]]
# Ogg/Opus keep their tags on the audio stream, not in the file's global
# metadata, so ffmpeg's -map_metadata 0 drops them (2026-10-18: Leashes
# tracks reached the iPod titled by their Navidrome ID, artist unknown).
OGG_SUFFIXES = {"ogg", "oga", "opus"}
# Tags filled in from Navidrome when a prepared file has none:
# (mutagen "easy" key, Navidrome song field).
TAG_FIELDS = (("title", "title"), ("artist", "artist"), ("album", "album"),
              ("tracknumber", "track"), ("discnumber", "discNumber"), ("date", "year"))
MAX_DISK_FRACTION = 0.80     # keep the SD card under 80% full (CLAUDE.md)
MIN_FREE_FOR_KEPT = 0.25     # below 25% free, kept (removed) tracks go first
DAY = 86400
DRAW_OVER = "none,idle,preparing,restoring"   # never over syncing/safe/failed/boot/safehours


class PrepareError(Exception):
    pass


class HeldBack(PrepareError):
    """The server's answer looks like a library being rescanned (check_shrink): the run
    stops with nothing changed. Not a failure: it says so and waits."""


class WrongFormat(PrepareError):
    """A download wasn't the format the server listed (see sniff_suffix)."""


# --------------------------------------------------------------- targets ----
ALBUM_CACHE = "albums.json"     # in the cache folder: starred albums' track lists
ALBUM_CACHE_VERSION = 1
ALBUM_SUMMARY = ("songCount", "duration", "name", "artist", "year", "musicBrainzId")
REFRESH_EACH_CHECK = 20         # cached albums re-read per check anyway, stalest first
REFRESH_SHARE = 40              # ...or 1/40 of them, if more: each about once a day at 30 min


def album_summary(entry):
    """What getStarred2 says of a starred album that changes with its tracks (a
    track added or removed changes the count and length); None if the server
    gives no song count, and the album is read every time."""
    if entry.get("songCount") is None:
        return None
    return [entry.get(k) for k in ALBUM_SUMMARY]


def starred_songs(client, album_info=None, cache=None, clock=time.time):
    """Starred songs plus every track of a starred album. Fills
    `album_info` ({album id: album fields}) from the albums it reads.

    cache: the dock's copy of starred albums (ALBUM_CACHE, user 2026-11-25: on Aurral,
    reading all 763 took ~6 min of every check). An album is read again only when
    getStarred2's summary of it changed, when it's new, or when it's among the
    REFRESH_EACH_CHECK stalest copies (edits the summary can't show, e.g. a retitled
    track, arrive within about a day). Updated in place; albums no longer starred
    leave it."""
    starred = client.call("getStarred2").get("starred2", {})
    songs = list(starred.get("song", []))
    albums = starred.get("album", [])
    copies = {}
    if cache is not None and cache.get("version") == ALBUM_CACHE_VERSION:
        copies = cache.get("albums", {})
    held = sorted((a["id"] for a in albums if a["id"] in copies),
                  key=lambda i: copies[i].get("read", 0))
    refresh = set(held[:max(REFRESH_EACH_CHECK, math.ceil(len(albums) / REFRESH_SHARE))])
    kept, reads = {}, 0
    for album in albums:
        summary = album_summary(album)
        copy = copies.get(album["id"])
        if summary is not None and copy and copy.get("summary") == summary \
                and album["id"] not in refresh:
            info, read_at = copy["album"], copy["read"]
        else:
            info = client.call("getAlbum", id=album["id"]).get("album", {})
            read_at, reads = clock(), reads + 1
        if summary is not None:
            kept[album["id"]] = {"summary": summary, "read": read_at, "album": info}
        if album_info is not None:
            album_info[album["id"]] = album_record(info)
        songs += info.get("song", [])
    if cache is not None:
        cache.clear()
        cache.update(version=ALBUM_CACHE_VERSION, albums=kept)
        if albums:
            log.info("Starred albums: %d read from the server, %d from the dock's copy",
                     reads, len(albums) - reads)
    if starred.get("artist"):
        log.info("Ignoring %d starred artist(s): only songs and albums are synced",
                 len(starred["artist"]))
    return songs


def find_playlist(client, name, known_id=None, listing=None):
    """Return the playlist called `name` (with its songs).

    Looked up by name; if no playlist has that name any more but we know its
    ID from an earlier run, the ID is used (so renaming doesn't break it).
    A playlist that can't be found is an error, never "empty": treating it
    as empty would delete all its tracks from the cache.
    """
    if listing is None:
        listing = client.call("getPlaylists").get("playlists", {}).get("playlist", [])
    matches = [p for p in listing if p["name"] == name]
    if len(matches) > 1:
        raise PrepareError(f"several playlists are named {name!r}; rename one")
    if matches:
        pid = matches[0]["id"]
    elif known_id:
        log.warning("No playlist named %r; using its previous ID %s (renamed?)",
                    name, known_id)
        pid = known_id
    else:
        raise PrepareError(f"playlist {name!r} not found on the server")
    try:
        return client.call("getPlaylist", id=pid)["playlist"]
    except SubsonicError as e:
        if e.network:
            raise
        raise PrepareError(f"playlist {name!r} couldn't be read: {e}") from None


def library_order(song):
    return ((song.get("artist") or "").lower(), (song.get("album") or "").lower(),
            song.get("discNumber") or 0, song.get("track") or 0, song.get("title") or "")


def unique_ids(songs):
    seen, ids = set(), []
    for s in songs:
        if s["id"] not in seen:
            seen.add(s["id"])
            ids.append(s["id"])
    return ids


def tag_pattern(tag):
    return r"(?<![\w#])" + re.escape(tag) + r"(?!\w)"


def strip_tags(name, tags=()):
    """`name` without the dock's tags ("Future Funk #ipod" -> "Future Funk"); the
    whole name if that would leave nothing."""
    out = name
    for tag in tags:
        if tag:
            out = re.sub(tag_pattern(tag), " ", out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip()
    return out or name


def player_playlist_name(name, prefixes=(), tags=()):
    """A playlist's name on the player: without the dock's tags (`tags`, user
    2026-11-25: tags go in names on servers that can't edit comments, e.g. Aurral),
    and without the first of `prefixes` it starts with (any case), e.g. "MixSync:
    Discovery" -> "Discovery" (user, 2026-11-10: a sync tool's prefix; "M:" marks
    who made it and stays). The whole name if that would leave nothing."""
    name = strip_tags(name, tags)
    for prefix in prefixes:
        if name.casefold().startswith(prefix.strip().casefold()):
            return name[len(prefix.strip()):].strip() or name
    return name


def has_tag(comment, tag):
    """True if the text (a playlist comment or name) contains the tag as a whole
    word (any case)."""
    if not tag:
        return False
    return re.search(tag_pattern(tag), comment or "", re.IGNORECASE) is not None


def playlist_has_tag(playlist, tag):
    """A tag in the playlist's comment or in its name (user, 2026-11-25: Aurral's
    web UI can't edit comments, so "Future Funk #ipod" counts too)."""
    return has_tag(playlist.get("comment"), tag) or has_tag(playlist.get("name"), tag)


def flow_mark(playlist):
    """{"flow": True} for an Aurral Flow (a playlist that refills itself; its ID
    starts "flow:"): a song rated from one also gets its album favorited."""
    return {"flow": True} if str(playlist.get("id", "")).startswith("flow:") else {}


def dock_tags(cfg):
    """Every playlist tag the dock reads, for taking them off names."""
    return [t for t in (cfg["sync"].get(k, "") for k in
                        ("playlist_tag", "singles_tag", "lossless_tag")) if t]


def lossless_songs(client, tag, targets, playlists, previous_ids=()):
    """Songs to sync as lossless: those in playlists whose comment or name has `tag`.
    Such a playlist needn't be synced itself; it only flags songs that are.
    Returns ({song id}, [playlist ids]). Any failure raises: carrying on
    without the flags would swap these songs back to MP3."""
    if not tag:
        return set(), []
    listing = client.call("getPlaylists").get("playlists", {}).get("playlist", [])
    if not listing and previous_ids:
        raise PrepareError(
            f"the server listed no playlists, but {len(previous_ids)} were tagged {tag} "
            "last time; stopping without changing any song's format.")
    synced = {p["id"]: p for p in playlists}
    ids, recordings, found = set(), set(), []
    for p in listing:
        if not playlist_has_tag(p, tag):
            continue
        found.append(p["id"])
        if p["id"] in synced:          # song_ids already follow merged recordings
            ids.update(synced[p["id"]]["song_ids"])
            continue
        try:
            songs = client.call("getPlaylist", id=p["id"])["playlist"].get("entry", [])
        except SubsonicError as e:
            if e.network:
                raise
            raise PrepareError(f"playlist {p['name']!r} (tagged {tag}) couldn't be "
                               f"read: {e}") from None
        ids.update(s["id"] for s in songs)
        recordings.update(k for k in map(recording_key, songs) if k)
    # An unsynced list may name the copy of a recording the plan didn't keep.
    ids.update(t["id"] for t in targets if recording_key(t) in recordings)
    return ids, found


def target_tracks(client, targets, known_playlists=None, favorites_name="Favorites",
                  tag="", previously_tagged=(), album_info=None, album_copies=None,
                  singles_tag="", prefixes=(), name_tags=(), all_singles=False,
                  album_cache=None):
    """Resolve the configured targets into one de-duplicated set of tracks.

    targets: e.g. ["starred", "playlist:Mel Test"].
    known_playlists: {target: playlist id} from the last run (for renames).
    favorites_name: the player playlist made from "starred" ("" for none).
    tag: playlists whose Navidrome comment contains this (e.g. "#ipod") are
    added too. previously_tagged: playlist IDs tagged last run, so an empty
    playlist listing (server trouble) stops the run instead of pruning.
    album_info: pass a dict to keep the album records read along the way.
    album_copies: pass a dict to also look through the whole library for the
    album a single is on; last run's answers go in, this run's come out.
    singles_tag: playlists with this in their comment (e.g. "#singles") sync too,
    and are marked "singles" in their record (playlist_singles).
    album_cache: the dock's copy of starred albums (starred_songs), updated in place.
    all_singles: [sync] playlist_singles: every synced playlist is marked "singles",
    tagged or not (user, 2026-11-25); Favorites never is.
    prefixes: [sync] playlist_prefixes, taken off playlist names on the player
    ("target" keeps the server's name, so a player renames rather than adds).
    name_tags: every tag the dock reads (sync, singles, lossless): a tag counts in
    a playlist's name as in its comment, and is taken off the name on the player
    and in "target" (adding "#ipod" to a name neither renames nor re-adds it).
    Returns (tracks in artist/album/track order, {song id: [targets]},
    [playlist records for the manifest, in target order]).
    """
    known_playlists = known_playlists or {}
    tracks, sources, playlists = {}, {}, []
    album_info = {} if album_info is None else album_info
    listing = None
    tags = [t for t in (tag, singles_tag) if t]
    name_tags = [t for t in (*name_tags, *tags) if t]
    if tags:
        listing = client.call("getPlaylists").get("playlists", {}).get("playlist", [])
        if not listing and previously_tagged:
            raise PrepareError(
                f"the server listed no playlists, but {len(previously_tagged)} were "
                f"tagged {' or '.join(tags)} last time; stopping without removing anything. "
                f"(If you really deleted them all, set playlist_tag = \"\" to continue.)")
        tagged = [p for p in listing if any(playlist_has_tag(p, t) for t in tags)]
        targets = list(targets) + [("tagged", p) for p in tagged]

    def singles(*records):
        """The playlist's comment comes with getPlaylists and getPlaylist alike."""
        return {"singles": True} if all_singles or any(playlist_has_tag(r, singles_tag)
                                        for r in records) else {}

    def add(target, songs):
        for song in songs:
            tracks.setdefault(song["id"], song)
            sources.setdefault(song["id"], [])
            if target not in sources[song["id"]]:
                sources[song["id"]].append(target)
        log.info("Target %s: %d songs", target, len(songs))

    def listed(*records):
        """How many songs the server says the playlist has (check_shrink compares it
        with the songs it returned)."""
        count = max((int(r.get("songCount") or 0) for r in records), default=0)
        return {"listed": count} if count else {}

    seen_playlists = set()
    for target in targets:
        if isinstance(target, tuple):                  # found by tag
            pid = target[1]["id"]
            if pid in seen_playlists:
                continue                               # also listed in config
            try:
                pl = client.call("getPlaylist", id=pid)["playlist"]
            except SubsonicError as e:
                if e.network:
                    raise
                raise PrepareError(f"tagged playlist {target[1]['name']!r} couldn't "
                                   f"be read: {e}") from None
            seen_playlists.add(pid)
            songs = pl.get("entry", [])
            key = f"playlist:{strip_tags(pl['name'], name_tags)}"
            if any(p["target"] == key for p in playlists):
                # Two playlists of one name (2026-11-10: two "MixSync: Discovery"): one
                # key made the player keep only one, overwritten by the other each sync.
                key = f"playlist:{pl['name']} [{pid}]"
            playlists.append({"target": key, "id": pl["id"],
                              "name": player_playlist_name(pl["name"], prefixes, name_tags),
                              "via": "tag", **singles(pl, target[1]), **flow_mark(pl),
                              **listed(pl, target[1]),
                              "song_ids": [s["id"] for s in songs]})
            add(key, songs)
            continue
        if target == "starred":
            songs = starred_songs(client, album_info, album_cache)
            if favorites_name:
                playlists.append({"target": target, "id": None, "name": favorites_name,
                                  "via": "starred",
                                  "song_ids": unique_ids(sorted(songs, key=library_order))})
        elif target.startswith("playlist:"):
            if listing is None:
                listing = client.call("getPlaylists").get("playlists", {}).get("playlist", [])
            pl = find_playlist(client, target.split(":", 1)[1],
                               known_playlists.get(target), listing)
            if pl["id"] in seen_playlists:
                continue
            seen_playlists.add(pl["id"])
            songs = pl.get("entry", [])
            playlists.append({"target": target, "id": pl["id"],
                              "name": player_playlist_name(pl["name"], prefixes, name_tags),
                              "via": "config", **singles(pl), **flow_mark(pl),
                              **listed(pl),
                              "song_ids": [s["id"] for s in songs]})
        else:
            raise PrepareError(f"unknown target {target!r} "
                               "(use \"starred\" or \"playlist:<name>\")")
        add(target, songs)
    if album_copies is not None:
        known = dict(album_copies)
        album_copies.clear()
        album_copies.update(find_album_copies(client, tracks, sources, album_info, known))
    merge_same_recordings(client, tracks, sources, playlists, album_info)
    for song_id in [i for i, targets in sources.items() if not targets]:
        del tracks[song_id], sources[song_id]        # a copy that didn't win
    unify_album_names(client, tracks.values(), album_info)
    unify_album_artists(tracks.values())
    taken = Counter()                  # one name per playlist on the player
    for p in playlists:
        name = p["name"]
        taken[name.casefold()] += 1
        if taken[name.casefold()] > 1:
            p["name"] = f"{name} ({taken[name.casefold()]})"
    return sorted(tracks.values(), key=library_order), sources, playlists


# Which copy of a recording found on several releases to keep: lower is
# better ("favor the album listing"; user, 2026-10-19).
RELEASE_RANK = {"album": 0, "": 1, "ep": 2, "single": 3, "live": 4, "compilation": 5,
                "soundtrack": 5, "remix": 6, "demo": 7}
SAME_LENGTH = 2              # seconds: copies of one recording are this close
# Never moved to from a single found alone: the song isn't "from" these.
NOT_ITS_ALBUM = {"compilation", "soundtrack", "live", "remix", "demo", "dj-mix",
                 "mixtape/street"}
ALBUM_COPY_CHECK_DAYS = 7    # how often a single with no album copy is looked up again


def album_record(album):
    """What album_info keeps of a getAlbum answer: everything but the songs, and
    their titles (for dock_artists.shape)."""
    return {**{k: v for k, v in album.items() if k != "song"},
            "_titles": [t.get("title") or "" for t in album.get("song") or []]}


def album_fields(client, album_id, album_info):
    """Navidrome's album record (name, releaseTypes, songCount...), cached in
    `album_info`; {} if the server has no such album. Any other failure is raised,
    stopping the run: a guess here changes which copies, names and genres the plan
    holds (one failed lookup on 2026-11-01 swapped 9 songs to another album and back)."""
    if album_id not in album_info:
        try:
            album = client.call("getAlbum", id=album_id).get("album", {})
            album_info[album_id] = album_record(album)
        except SubsonicError as e:
            if e.code != 70:
                raise
            log.warning("Couldn't look up album %s (%s)", album_id, e)
            album_info[album_id] = {}
    return album_info[album_id]


def recording_key(song):
    """What identifies a recording across releases: its MusicBrainz recording
    ID, else its ISRC. Songs without either are never merged."""
    if song.get("musicBrainzId"):
        return ("mbid", song["musicBrainzId"].lower())
    isrc = song.get("isrc")
    if isinstance(isrc, list):
        isrc = isrc[0] if isrc else None
    return ("isrc", isrc.upper()) if isrc else None


def release_rank(client, song, album_info):
    """Sort key for the copies of one recording, best first. A release with no
    type and one track is a single, whatever it's filed as: femtanyl's "DINNER!"
    has no type and would beat the EP it's on (2026-10-31)."""
    info = album_fields(client, song.get("albumId"), album_info) \
        if song.get("albumId") else {}
    types = dock_genres.release_types(info)
    if not types:
        types = ["single"] if info.get("songCount") == 1 else [""]
    return (min(RELEASE_RANK.get(t, 4) for t in types),
            bool(info.get("isCompilation")), -(info.get("songCount") or 0),
            song.get("year") or 9999, song["id"])


def search_album_copy(client, song, album_info):
    """The best copy of `song`'s recording elsewhere in the library, on a release
    that ranks above it and is its own (no compilations or live albums), or None."""
    key = recording_key(song)
    title = song.get("title") or ""
    found = client.call("search3", query=title, songCount=30, albumCount=0,
                        artistCount=0).get("searchResult3", {}).get("song", [])
    copies = []
    for other in found:
        if (other["id"] == song["id"] or recording_key(other) != key or not other.get("albumId")
                or abs((other.get("duration") or 0) - (song.get("duration") or 0)) > SAME_LENGTH):
            continue
        info = album_fields(client, other["albumId"], album_info)
        if not info or info.get("isCompilation") \
                or NOT_ITS_ALBUM & set(dock_genres.release_types(info)):
            continue
        if release_rank(client, other, album_info) < release_rank(client, song, album_info):
            copies.append(other)
    return min(copies, key=lambda s: release_rank(client, s, album_info)) if copies else None


def find_album_copies(client, tracks, sources, album_info, known, now=None):
    """Add to `tracks` the album copy of each single in the plan, so that
    merge_same_recordings keeps it: starring a single files the song under its
    album even when the album itself isn't selected (user, 2026-10-31).

    Only a song alone from its release can be such a single. `known` is last run's
    {song id: {"copy": id or None, "checked": time}}; returns this run's. A found copy
    is read again every run, and if that fails the run stops, or the song would swap
    back and forth with the server. A song with none is looked up weekly.
    """
    now = time.time() if now is None else now
    in_plan = {}
    for song in tracks.values():
        in_plan[song.get("albumId")] = in_plan.get(song.get("albumId"), 0) + 1
    result = {}
    for song in list(tracks.values()):
        if not recording_key(song) or not song.get("albumId") or in_plan[song["albumId"]] > 1:
            continue
        entry = known.get(song["id"], {})
        copy = None
        if entry.get("copy"):
            try:
                copy = client.call("getSong", id=entry["copy"]).get("song")
            except SubsonicError as e:
                if e.network:
                    raise
                if e.code != 70:
                    raise PrepareError(f"couldn't read {song.get('title')!r}'s album "
                                       f"copy: {e}") from None
            if copy and not (album_fields(client, copy.get("albumId"), album_info)
                             and album_fields(client, song["albumId"], album_info)):
                raise PrepareError(f"couldn't read the albums of {song.get('title')!r}")
        elif "copy" in entry and now - entry.get("checked", 0) < ALBUM_COPY_CHECK_DAYS * 86400:
            result[song["id"]] = entry
            continue
        checked = entry.get("checked", now) if copy else now
        if not copy:
            info = album_fields(client, song["albumId"], album_info)
            if not info:
                continue                             # the album is gone
            if release_rank(client, song, album_info)[0] != RELEASE_RANK["single"]:
                result[song["id"]] = {"copy": None, "checked": now}
                continue
            try:
                copy = search_album_copy(client, song, album_info)
            except SubsonicError as e:
                log.warning("Couldn't look for %r on an album (%s)", song.get("title"), e)
                continue
        result[song["id"]] = {"copy": copy["id"] if copy else None, "checked": checked}
        if copy and copy["id"] not in tracks:
            tracks[copy["id"]] = copy
            sources[copy["id"]] = []
    return result


def merge_same_recordings(client, tracks, sources, playlists, album_info):
    """Keep one copy of a recording that the targets list on several releases
    (e.g. a single and its album), preferring the album.

    Two songs are one recording only if they share a MusicBrainz recording ID
    (or ISRC) and their lengths agree within SAME_LENGTH seconds; verified on
    Kitsune² tracks found on two albums (2026-10-19: spectrograms matched to
    0.999+, a studio and a live version scored 0.2). The kept copy takes over
    the other's targets and playlist places (listed once). Modifies `tracks`
    ({song id: song}), `sources` and the playlists' song_ids in place.
    """
    groups = {}
    for song in tracks.values():
        key = recording_key(song)
        if key:
            groups.setdefault(key, []).append(song)

    def rank(song):
        return release_rank(client, song, album_info)

    replaced = {}
    for songs in groups.values():
        if len(songs) < 2:
            continue
        songs.sort(key=rank)
        keep = songs[0]
        for other in songs[1:]:
            if abs((other.get("duration") or 0) - (keep.get("duration") or 0)) > SAME_LENGTH:
                continue
            replaced[other["id"]] = keep["id"]
            log.info("Same recording on two releases: keeping %s - %s from %r, not %r",
                     keep.get("artist"), keep.get("title"), keep.get("album"),
                     other.get("album"))
    for old, new in replaced.items():
        del tracks[old]
        for target in sources.pop(old, []):
            if target not in sources[new]:
                sources[new].append(target)
    if replaced:
        for pl in playlists:
            pl["song_ids"] = unique_ids([{"id": replaced.get(i, i)} for i in pl["song_ids"]])


def unify_album_names(client, songs, album_info):
    """Give every song of one Navidrome album the album's own name.

    Navidrome groups an album by its ID, but a song's `album` field comes
    from that file's tags and can differ (2026-10-18: one track of "Hold
    Your Colour (2007 re-release)" said "Hold Your Colour"). The iPod groups
    by name, so that song landed in an album of its own. Only albums whose
    songs disagree are looked up; `album_info` holds albums already read.
    """
    names = {}
    for s in songs:
        if s.get("albumId"):
            names.setdefault(s["albumId"], set()).add(s.get("album"))
    for album_id, seen in names.items():
        if len(seen) < 2:
            continue
        name = album_fields(client, album_id, album_info).get("name")
        if not name:
            continue
        for s in songs:
            if s.get("albumId") == album_id and s.get("album") != name:
                log.info("Album name from the server's album: %s - %s: %r -> %r",
                         s.get("artist"), s.get("title"), s.get("album"), name)
                s["album"] = name


def separate_album_names(songs):
    """Albums of different artists whose names differ only in case ("Home" by
    Blackmill, "HOME" by SIAMÉS) get their artist in the name on the player:
    "Home (Blackmill)", "HOME (SIAMÉS)". Picking the second on the iPod played the
    first's songs (user, 2026-11-05): the firmware finds an album's songs by name,
    ignoring case. Names only (no re-copy). Returns how many songs were renamed."""
    by_name = {}
    for s in songs:
        if s.get("album"):
            by_name.setdefault(s["album"].casefold(), []).append(s)
    renamed = 0
    for same in by_name.values():
        artists = {s.get("displayAlbumArtist") or s.get("albumArtist") or s.get("artist")
                   for s in same}
        if len(artists) < 2:
            continue
        for s in same:
            who = s.get("displayAlbumArtist") or s.get("albumArtist") or s.get("artist")
            s["album"] = f"{s['album']} ({who})"
            renamed += 1
    if renamed:
        log.info("%d song(s) on albums sharing a name with another artist's: artist added "
                 "to the album name on the player", renamed)
    return renamed


def unify_album_artists(songs):
    """Give every song of one Navidrome album the same album artist, the one most
    of its songs carry (else its first song's artist): the iPod makes an album of
    each name + album artist, so a song tagged differently would split it off
    (user, 2026-11-03: albums always stay whole). No lookups needed."""
    by_album = {}
    for s in songs:
        if s.get("albumId"):
            by_album.setdefault(s["albumId"], []).append(s)
    for album_songs in by_album.values():
        seen = [s.get("displayAlbumArtist") or s.get("albumArtist") for s in album_songs]
        counts = {}
        for name in seen:
            if name:
                counts[name] = counts.get(name, 0) + 1
        chosen = (max(counts, key=lambda n: (counts[n], -seen.index(n))) if counts
                  else album_songs[0].get("artist"))
        if not chosen:
            continue
        for s in album_songs:
            if (s.get("displayAlbumArtist") or s.get("albumArtist")) != chosen:
                log.info("Album artist from the rest of its album: %s - %s: %r -> %r",
                         s.get("artist"), s.get("title"),
                         s.get("displayAlbumArtist") or s.get("albumArtist"), chosen)
                s["displayAlbumArtist"] = chosen


def compilation_labels(client, songs, entries, previous, album_info):
    """({album id: artist} that compilation_albums' "label:" entries choose, {album id:
    {"labels", "compilation"}} kept in the plan so each album is looked up once). Only
    looks anything up when there's such an entry. An album the server doesn't have is
    skipped (asked again next run); any other failure stops the run, as album_fields."""
    rules = dock_artists.compilations(entries, labels=True)
    if not rules:
        return {}, {}
    known = previous.get("album_labels", {})
    first = {}
    for s in songs:
        if s.get("albumId"):
            first.setdefault(s["albumId"], s)
    facts, chosen = {}, {}
    for album_id in sorted(first):
        fact = known.get(album_id)
        if fact is None:
            info = album_fields(client, album_id, album_info)
            if not info:
                continue
            fact = {"labels": [x["name"] for x in info.get("recordLabels") or [] if x.get("name")],
                    "compilation": bool(info.get("isCompilation"))
                    or "compilation" in dock_genres.release_types(info)}
        facts[album_id] = fact
        song = first[album_id]
        artist = dock_artists.label_artist(
            rules, fact["labels"], song.get("displayAlbumArtist") or song.get("albumArtist"),
            fact["compilation"])
        if artist:
            chosen[album_id] = artist
    if chosen:
        log.info("%d album(s) listed as one artist by their label (compilation_albums)",
                 len(chosen))
    return chosen, facts


def playlist_songs(playlists):
    """{playlist name: [song ids]}, for dock_genres' "playlist:" rules."""
    out = {}
    for p in playlists or ():
        if p.get("name"):
            out.setdefault(p["name"], []).extend(p.get("song_ids") or ())
    return out


def plan_genres(client, cfg, songs, previous, album_info=None, genre_fetch=None,
                playlists=None):
    """({song id: genre for the player} from the [genres] list, the release
    types used ({album id: [types]}, kept in the manifest so each album is
    looked up once, and only if a group uses "release:"), genres looked up
    outside for albums nothing else places ({album id: dock_lookup entry},
    kept the same way)). album_info: album records already read this run
    (target_tracks). genre_fetch: dock_lookup's fetch (tests pass a stand-in).
    playlists: the run's playlist records (target_tracks)."""
    album_info = {} if album_info is None else album_info
    settings = cfg.get("genres", dock_config.DEFAULTS["genres"])
    groups = settings["groups"]
    album_types = {}
    if dock_genres.uses_release_types(groups):
        known = previous.get("album_types", {})
        for album_id in sorted({s["albumId"] for s in songs if s.get("albumId")}):
            if album_id in known and dock_genres.plausible_types(known[album_id]):
                album_types[album_id] = known[album_id]
                continue
            info = album_fields(client, album_id, album_info)
            if info:                         # {} = lookup failed: retry next run
                album_types[album_id] = dock_genres.release_types(info)
    unplaced = set()
    lists = playlist_songs(playlists)
    genres = dock_genres.assign(songs, groups, settings["unmatched"], album_types,
                                unplaced=unplaced, playlists=lists)
    # Off unless the setting says so: dock_config fills in its default (on), so
    # only hand-made configs (tests) go without, and never reach the internet.
    if not cfg["sync"].get("genre_lookup", False):
        return genres, album_types, {}
    albums = {}
    for s in songs:
        if s.get("albumId") in unplaced:
            albums.setdefault(s["albumId"], []).append(s)
    looked_up = dock_lookup.lookup(albums, previous.get("web_genres", {}), genre_fetch)
    if any(e.get("genres") for e in looked_up.values()):
        genres = dock_genres.assign(songs, groups, settings["unmatched"], album_types,
                                    {a: e["genres"] for a, e in looked_up.items()},
                                    playlists=lists)
    return genres, album_types, looked_up


MAX_SINGLE_TRACKS = 12      # releases with more songs in the plan aren't looked at


MAX_TYPE_LOOKUPS = 200     # MusicBrainz release types asked per run (~1 s each)


def release_shapes(client, songs, previous, album_info, minimum, playlists=(),
                   type_fetch=None):
    """{album id: dock_artists.shape()} for releases that could be singles: those with
    up to MAX_SINGLE_TRACKS songs in the plan, by an artist with `minimum` such
    releases ("<Artist> Singles"), or holding a song of a #singles playlist
    ("<Playlist> Singles"; a release with one song in the plan needs no shape there).
    Kept in the manifest so each is looked up once (again when SHAPE_VERSION
    changes); a failed lookup is retried next run.

    type_fetch: dock_lookup's fetch, to ask MusicBrainz for the types of a release the
    server sends none for (Aurral); None = don't. A release asked and answered keeps
    "asked": True. Once MusicBrainz fails, or after MAX_TYPE_LOOKUPS, the rest keep
    last run's shape (or have none this run) and are asked next run."""
    import dock_lookup
    known = previous.get("release_shapes", {})
    asked = 0
    plan = {}
    for s in songs:
        if s.get("albumId"):
            plan.setdefault(s["albumId"], []).append(s)
    wanted = set()
    if minimum:
        by_artist = {}
        for album_id, tracks in plan.items():
            if len(tracks) <= MAX_SINGLE_TRACKS:
                by_artist.setdefault(tracks[0].get("artist"), []).append(album_id)
        for albums in by_artist.values():
            if len(albums) >= minimum:
                wanted.update(albums)
    in_lists = {sid for p in playlists if p.get("singles") for sid in p.get("song_ids", ())}
    for album_id, tracks in plan.items():
        if 1 < len(tracks) <= MAX_SINGLE_TRACKS and any(t["id"] in in_lists for t in tracks):
            wanted.add(album_id)
    shapes = {}
    for album_id in sorted(wanted):
        if (known.get(album_id) or {}).get("v") == dock_artists.SHAPE_VERSION:
            shapes[album_id] = known[album_id]
            continue
        info = album_fields(client, album_id, album_info)
        if info and "_titles" not in info:          # read without its songs: once more
            album_info.pop(album_id)
            info = album_fields(client, album_id, album_info)
        if not info:
            continue
        types = dock_genres.release_types(info)
        looked = False
        if not types and type_fetch and (dock_lookup.RELEASE_GROUP_ID.search(album_id)
                                         or info.get("musicBrainzId")):
            if asked >= MAX_TYPE_LOOKUPS:
                type_fetch = None
            else:
                try:
                    asked += 1
                    types = dock_lookup.release_group_types(album_id,
                                                            info.get("musicBrainzId"),
                                                            type_fetch)
                    looked = True
                except dock_lookup.LookupFailed as e:
                    log.warning("Release types from MusicBrainz stopped (%s); the next "
                                "check carries on", e)
                    type_fetch = None
            if not looked:
                if album_id in known:
                    shapes[album_id] = known[album_id]
                continue
        shapes[album_id] = dock_artists.shape(info, info.get("_titles", []), types)
        if looked:
            shapes[album_id]["asked"] = True
    if asked:
        log.info("Release types: asked MusicBrainz about %d release(s)", asked)
    return shapes


def serves_basic_player(mode, player_kinds, previous):
    """The format mode once the dock's players are known: one cache holds one
    format per song, so a Rockbox-only dock keeps the server's formats (OGG,
    FLAC) only while no basic music player is in the list (user, 2026-10-30).
    A new player counts once its first sync finishes. player_kinds None (the
    record can't be read): as last run, so nothing swaps either way."""
    if mode not in ("rockbox", "rockbox_no_flac"):
        return mode
    basic = (previous.get("device") == "rockbox_basic" if player_kinds is None
             else "generic" in player_kinds)
    return "rockbox_basic" if basic else mode


def format_mode(device):
    """How the cache holds music, from config [device]: "stock_ipod",
    "rockbox" (as on the server) or "rockbox_no_flac" (FLAC converted,
    everything else as-is). `flac` only matters on a Rockbox-only dock:
    stock compatibility converts FLAC anyway."""
    if device["type"] == "rockbox" and not device.get("flac", True):
        return "rockbox_no_flac"
    return device["type"]


def needs_conversion(suffix, device_type):
    suffix = (suffix or "").lower()
    if device_type == "rockbox":
        return False
    if device_type == "rockbox_no_flac":
        return suffix == "flac"
    # A stock iPod, or a basic player sharing a Rockbox dock.
    return suffix not in NATIVE_FORMATS["stock_ipod"]


def hires_alac(track):
    """An .m4a stock iPods are believed not to play: ALAC over 16-bit / 48 kHz.
    Navidrome reports AAC as 16-bit, so over 48 kHz it's the bitrate that
    tells them apart: AAC never gets near HIRES_MIN_KBPS."""
    if (track.get("suffix") or "").lower() != "m4a":
        return False
    return (int(track.get("bitDepth") or 0) > 16
            or (int(track.get("samplingRate") or 0) > 48000
                and int(track.get("bitRate") or 0) >= HIRES_MIN_KBPS))


def song_format(track, device_type, convert_to, lossless=(), loud=()):
    """What a song is converted to, or None to keep the server's file.
    lossless: IDs of the songs in #lossless playlists. loud: IDs of AAC files
    that would clip (loud_aac)."""
    suffix = (track.get("suffix") or "").lower()
    if device_type == "stock_ipod" and hires_alac(track):
        return "alac"
    source_lossless = suffix in LOSSLESS_SOURCES
    if track["id"] in lossless and source_lossless:
        return "alac" if device_type == "stock_ipod" else None    # Rockbox plays FLAC
    if not needs_conversion(suffix, device_type):
        # An AAC that clips becomes an MP3, which mp3gain can lower (nothing
        # lowers an AAC without re-encoding it anyway).
        return "mp3" if suffix in AAC_SUFFIXES and track["id"] in loud else None
    if convert_to == "alac" and (not source_lossless or device_type == "rockbox_basic"):
        return "mp3"
    return convert_to


MAX_NAME = 230        # cache file names: room for the temp names' prefixes and suffixes
                      # within ext4's 255 bytes (Errno 36 on Aurral's longest IDs)


def safe_name(song_id, ext):
    """A cache file name for a song ID: its letters and digits as they are, or, for
    an ID too long for a file name, the start of it plus a hash of the whole (IDs
    that fit keep the names they always had)."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", song_id)
    if len(safe) + 1 + len(ext) > MAX_NAME:
        digest = hashlib.sha1(song_id.encode("utf-8")).hexdigest()[:16]
        safe = f"{safe[:MAX_NAME - 2 - len(ext) - len(digest)]}_{digest}"
    return f"{safe}.{ext}"


def output_name(track, target):
    """The cache file for a song; target from song_format."""
    suffix = (track.get("suffix") or "bin").lower()
    ext = EXTENSIONS[target] if target else suffix
    return safe_name(track["id"], ext)


# What a downloaded file really is: a server may list a song in one format and send
# another (Aurral, 2026-11-26: two songs listed as MP3 came as FLAC, after it got
# better copies, and mp3gain refused them).
FORMATS_FILE = "formats.json"     # cache/: {song id: the format really sent}
_FAMILIES = {"m4a": "mp4", "mp4": "mp4", "m4b": "mp4", "aac": "mp4", "alac": "mp4",
             "ogg": "ogg", "oga": "ogg", "opus": "ogg"}


def format_family(suffix):
    s = (suffix or "").lower()
    return _FAMILIES.get(s, s)


def sniff_suffix(path):
    """The format a file's first bytes say it is (flac, mp3, m4a, ogg, wav), or None."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
    except OSError:
        return None
    if head[:4] == b"fLaC":
        return "flac"
    if head[4:8] == b"ftyp":
        return "m4a"
    if head[:4] == b"OggS":
        return "opus" if b"OpusHead" in head else "ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
                              and head[1] & 0x06):        # an MPEG audio frame, not AAC
        return "mp3"
    return None


SHRINK_SHARE = 0.5         # more than this share of the last plan gone at once...
SHRINK_MIN = 100           # ...from a plan at least this big, looks like a rescan
SHRINK_HOLD = 24 * 3600    # still so after this long: taken as a real change
SHRINK_FILE = "shrink.json"   # cache/: since when, and why (musicdock-status shows it)


def keep_unreadable_playlists(previous, targets, playlists):
    """A playlist that says it has songs but returns none can't be read on the server
    right now, rather than being empty (2026-11-27: Aurral after a permissions change:
    New to You listed 30 songs and returned none, while the library could be browsed
    but not played). It keeps its last known songs (`song_ids`, marked "unreadable"),
    and those not otherwise targeted stay in the plan as skipped, so no player loses
    them and their cached files stay. Everything else in the run carries on. Returns
    the last plan's entries for the songs kept this way."""
    unreadable = [p for p in playlists if p.get("listed") and not p.get("song_ids")]
    if not unreadable:
        return []
    by_id = {p.get("id"): p for p in previous.get("playlists", []) if p.get("id")}
    by_target = {p["target"]: p for p in previous.get("playlists", [])}
    entries = {e["id"]: e for key in ("tracks", "on_player", "skipped")
               for e in previous.get(key, [])}
    targeted = {t["id"] for t in targets}
    held, seen = [], set()
    for p in unreadable:
        p["unreadable"] = True
        before = by_id.get(p.get("id")) or by_target.get(p["target"]) or {}
        p["song_ids"] = list(before.get("song_ids") or [])
        for song_id in p["song_ids"]:
            if song_id not in targeted and song_id not in seen and song_id in entries:
                seen.add(song_id)
                held.append(entries[song_id])
    log.warning("%d playlist(s) say they have songs but the server returns none (%s): "
                "kept as they were (%d song(s)) until it can be read again", len(unreadable),
                ", ".join(p["name"] for p in unreadable[:3]) + (", ..." if len(unreadable) > 3
                                                                else ""), len(held))
    return held


def check_shrink(previous, targets, playlists, cache_dir, clock=time.time, dry_run=False,
                 kept=()):
    """Stop (HeldBack) when the server's answer looks like a library half-way through a
    rescan rather than a change of mind (2026-11-26: Navidrome rescanning after its music
    folders changed listed every playlist with its song count but returned no songs, and
    no favorites; the plan would have taken everything off a docked iPod): more than
    SHRINK_SHARE of the songs planned last time are gone at once. `kept`: songs kept for
    playlists that can't be read (keep_unreadable_playlists), which count as there.
    Nothing changes while it holds. A rescan ends within hours; the same answer still
    there after SHRINK_HOLD is taken as meant, and the run carries on. Called after new
    IDs are followed, so a move to another server, which keeps the songs, passes."""
    reasons = []
    before = {t["id"] for key in ("tracks", "on_player", "skipped")
              for t in previous.get(key, [])}
    gone = len(before - {t["id"] for t in targets} - set(kept))
    if len(before) >= SHRINK_MIN and gone > SHRINK_SHARE * len(before):
        reasons.append(f"{gone} of the {len(before)} songs planned last time are gone")
    path = os.path.join(cache_dir, SHRINK_FILE)
    if not reasons:
        if os.path.exists(path) and not dry_run:
            os.remove(path)
        return
    try:
        with open(path) as f:
            since = float(json.load(f)["since"])
    except (OSError, ValueError, KeyError, TypeError):
        since = clock()
    if not dry_run:
        write_json_atomic(path, {"since": since, "until": since + SHRINK_HOLD,
                                 "why": reasons})
    if clock() - since >= SHRINK_HOLD:
        log.warning("Still so after %d hours (%s): taken as a real change, carrying on",
                    SHRINK_HOLD // 3600, "; ".join(reasons))
        return
    until = time.strftime("%a %H:%M", time.localtime(since + SHRINK_HOLD))
    raise HeldBack(f"nothing changed: {'; '.join(reasons)}. A server rescanning its "
                   f"library looks like this; if it's still so at {until}, the dock takes "
                   f"it as a real change and carries on")


def correct_formats(targets, cache_dir, dry_run=False):
    """Songs a download showed to be another format than listed (FORMATS_FILE) get
    their real one, so they're converted as they should be. A song the server now
    lists right, or that left the targets, is forgotten."""
    path = os.path.join(cache_dir, FORMATS_FILE)
    try:
        with open(path) as f:
            known = json.load(f)
    except (OSError, ValueError):
        return
    kept = {}
    for t in targets:
        real = known.get(t["id"])
        if real and format_family(real) != format_family(t.get("suffix")):
            t["suffix"] = real
            kept[t["id"]] = real
    if kept != known and not dry_run:
        write_json_atomic(path, kept)


def song_identity(e):
    """What still says "the same song" when Navidrome hands out new IDs: (by its
    MusicBrainz recording, by its names, by artist and title alone), each with the
    length. The last also follows a song whose kept copy moved to another edition
    of its album (2026-11-04: 32 songs on two-edition albums, whose recording IDs
    can differ too). Plan entries and Navidrome songs both work (their disc fields
    differ)."""
    def norm(x):
        return re.sub(r"\s+", " ", str(x or "")).strip().casefold()
    length = int(e.get("duration") or 0)
    mbid = e.get("mbid") or e.get("musicBrainzId")
    disc = e.get("disc") if "disc" in e else e.get("discNumber")
    return (("mbid", mbid.lower(), length) if mbid else None,
            ("name", norm(e.get("artist")), norm(e.get("title")),
             norm(e.get("folder_album") or e.get("album")), int(e.get("track") or 0),
             int(disc or 0), length),
            ("loose", norm(e.get("artist")), norm(e.get("title")), length))


def match_new_ids(earlier, targets, sources=None):
    """{old id: new id} for songs the plan had that Navidrome now lists under
    another ID (a re-index, e.g. after an update: 2026-11-04, 3,572 songs). By
    recording first, then by names; only one-to-one matches, so two songs that
    look alike are never confused (by any of the three), except copies alike in
    every named field, which are paired up."""
    now = {t["id"] for t in targets}
    before = {e["id"] for e in earlier}
    gone = {e["id"]: e for e in earlier if e["id"] not in now}
    new = {t["id"]: t for t in targets if t["id"] not in before}
    mapping = {}

    def close(old_id, new_id):
        return abs(int(gone[old_id].get("duration") or 0)
                   - int(new[new_id].get("duration") or 0)) <= SAME_LENGTH

    # Exact lengths first; then the same keys without the length, lengths within
    # SAME_LENGTH: another server rounds them its own way (Aurral, 2026-11-25: 140
    # of 299 songs a second longer than Navidrome said, so half the library looked new).
    for exact in (True, False):
        for which in (0, 1, 2):
            olds, news = {}, {}
            for i, e in gone.items():
                key = song_identity(e)[which]
                if i not in mapping and key:
                    olds.setdefault(key if exact else key[:-1], []).append(i)
            taken = set(mapping.values())
            for i, t in new.items():
                key = song_identity(t)[which]
                if i not in taken and key:
                    news.setdefault(key if exact else key[:-1], []).append(i)
            for key, ids in olds.items():
                found = news.get(key, ())
                if len(ids) == 1 and len(found) == 1:
                    if exact or close(ids[0], found[0]):
                        mapping[ids[0]] = found[0]
                elif which == 1 and len(ids) == len(found):
                    # Copies alike in every field (two editions of one album, both
                    # selected: Nightwish's Dark Passion Play, 2026-11-04): any pairing
                    # is the same.
                    pairs = list(zip(sorted(ids), sorted(found)))
                    if exact or all(close(a, b) for a, b in pairs):
                        mapping.update(pairs)
    mapping.update(match_renamed(gone, new, mapping, sources))
    return mapping


NOT_TITLE_WORDS = {"feat", "ft", "featuring"}


def _words(text):
    """A name's words, case and punctuation aside ("You’ve" = "You've", "J‐Man" = "J-Man")."""
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", str(text or "")).casefold())


def match_renamed(gone, new, mapping, sources=None):
    """The last pass of match_new_ids: songs a server renamed when it gave them new
    IDs (Aurral, 2026-11-26, matching songs to MusicBrainz: "Sam Binga - Proud feat.
    Tiffanie Malvo - Enei Remix" came back as "Sam Binga & Rider Shafique - Proud (Enei
    remix) (feat. Tiffanie Malvo)"; 20 of 21 such songs were removed and copied again).
    The same title words in any order, one artist's words all in the other's, lengths
    within SAME_LENGTH, a target in common (when both name theirs: `sources`, {new
    id: targets}, or the song's own "sources"), and one-to-one."""
    taken = set(mapping.values())
    by_title = {}
    for i, t in new.items():
        if i not in taken:
            key = frozenset(_words(t.get("title"))) - NOT_TITLE_WORDS
            if key:
                by_title.setdefault(key, []).append(i)

    def same_names(e, t):
        a, b = set(_words(e.get("artist"))), set(_words(t.get("artist")))
        return bool(a and b and (a <= b or b <= a))

    def confirmed(e, t):
        if abs(int(e.get("duration") or 0) - int(t.get("duration") or 0)) > SAME_LENGTH:
            return False
        sources_e = set(e.get("sources") or ())
        sources_t = set((sources or {}).get(t["id"]) or t.get("sources") or ())
        return not (sources_e and sources_t) or bool(sources_e & sources_t)

    # The names must pick out one song on each side by themselves; the length and the
    # list only confirm it. Two songs of one name (a studio and a live take) are never
    # told apart by their lengths here.
    found = {}
    for i, e in gone.items():
        if i in mapping:
            continue
        key = frozenset(_words(e.get("title"))) - NOT_TITLE_WORDS
        found[i] = [j for j in by_title.get(key, ()) if same_names(e, new[j])]
    wanted = Counter(j for js in found.values() for j in js)
    return {i: js[0] for i, js in found.items()
            if len(js) == 1 and wanted[js[0]] == 1 and confirmed(gone[i], new[js[0]])}


def follow_new_ids(previous, targets, cache_dir, rename_fn=None, dry_run=False,
                   sources=None, still=()):
    """Songs Navidrome re-numbered keep their cache files (converted, lowered)
    and, through rename_fn(mapping) (Record.rename_songs), everything
    the record knows, so nothing is fetched or copied to a player again and no
    play count is lost. Changes `previous` (the last plan) to the new IDs too.
    `still`: songs kept as they were (a playlist the server can't read): not gone,
    so never matched to another song. Returns the mapping."""
    still = set(still)
    retired_path = os.path.join(cache_dir, "retired.json")
    try:
        with open(retired_path) as f:
            retired = json.load(f)
    except (OSError, ValueError):
        retired = {}
    files = {}                                    # song id -> its cache file name
    earlier = {}
    for name, e in retired.items():
        if e.get("id"):
            files[e["id"]], earlier[e["id"]] = name, e
    for e in previous.get("tracks", []) + previous.get("on_player", []):
        earlier[e["id"]] = e
        if e.get("file"):
            files[e["id"]] = e["file"].split("/", 1)[-1]
    mapping = match_new_ids([e for i, e in earlier.items() if i not in still], targets,
                            sources)
    now = {t["id"] for t in targets}
    lost = [e for i, e in earlier.items()
            if i not in now and i not in mapping and i not in still]
    if mapping and lost:
        # Gone without a match: really left the library, or changed beyond recognition.
        log.info("%d song(s) gone from the server without a match under a new ID, e.g. %s",
                 len(lost), "; ".join(f"{e.get('artist')} - {e.get('title')} "
                                      f"({e.get('album')}, {e.get('duration')} s)" for e in lost[:8]))
    if not mapping:
        return {}
    if dry_run:
        log.info("  would follow %d songs the server gave new IDs (no fetching or copying)",
                 len(mapping))
        return {}
    tracks_dir = os.path.join(cache_dir, "tracks")
    moved = 0
    for old, new in mapping.items():
        name = files.get(old)
        if not name:
            continue
        path = os.path.join(tracks_dir, name)
        new_name = safe_name(new, os.path.splitext(name)[1].lstrip("."))
        if os.path.exists(path):
            os.replace(path, os.path.join(tracks_dir, new_name))   # over a fresh download too
            moved += 1
        retired.pop(name, None)
        e = earlier[old]
        if e not in previous.get("tracks", []) + previous.get("on_player", []):
            previous.setdefault("tracks", []).append(e)    # set aside earlier: in use again
        e["file"] = f"tracks/{new_name}"
    for e in previous.get("tracks", []) + previous.get("on_player", []) + previous.get("skipped", []):
        e["id"] = mapping.get(e["id"], e["id"])
    for pl in previous.get("playlists", []):
        pl["song_ids"] = [mapping.get(n, n) for n in pl.get("song_ids", [])]
    write_json_atomic(retired_path, retired)
    try:                                          # songs found coming back (played_again)
        with open(os.path.join(cache_dir, "coming_back.json")) as f:
            back = json.load(f)
        write_json_atomic(os.path.join(cache_dir, "coming_back.json"),
                          [mapping.get(k, k) for k in back])
    except (OSError, ValueError):
        pass
    changed = rename_fn(mapping) if rename_fn else 0
    # The plan on disk follows at once (2026-11-25, the move to Aurral): the record now
    # has the new IDs, and a sync before this run wrote its next plan compared them with
    # the old plan's - 6,967 songs would have looked gone and been removed from the iPod.
    # After the record: a crash between the two leaves the old plan, and the next run
    # follows again (the record's rename is then a no-op).
    if rename_fn and previous.get("tracks") is not None:
        write_json_atomic(os.path.join(cache_dir, "manifest.json"), previous)
    log.warning("The server gave %d songs new IDs (a re-index after an update, or another "
                "server): followed them; %d cache files kept, %d record rows updated, "
                "nothing fetched or copied again", len(mapping), moved, changed or 0)
    return mapping


def label(track):
    return f"{track.get('artist') or 'Unknown'} - {track.get('title') or track['id']}"


# ----------------------------------------------------------------- files ----
COVER_MAX = 600            # px. The Nano's largest thumbnail is 240px; keep margin
COVER_MAX_BYTES = 300_000  # for other players (e.g. Rockbox's cover.jpg).
# Decoding a cover takes ~10 bytes per pixel (a 4000x4000 cover peaked at
# 153 MB on a Pi Zero, 2026-10-16). One too big to decode safely - a huge
# PNG; JPEGs are decoded at reduced scale - is removed instead, and the
# file gets Navidrome's 600 px cover, which looks the same on the iPod. A
# quarter of the RAM: up to three conversions may decode covers at once.
COVER_DECODE_SHARE = 0.25
COVER_BYTES_PER_PIXEL = 10


def max_cover_pixels():
    try:
        ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        ram = 512e6
    return int(ram * COVER_DECODE_SHARE / COVER_BYTES_PER_PIXEL)
_warned_no_cover_tools = False


def shrink_cover(path, cache=None):
    """Replace an oversized embedded cover with a <=COVER_MAX JPEG.

    Only the tag block changes (mutagen rewrites tags in place); the audio
    data is untouched. Big covers made every track take 30-90 s to add to
    the iPod on a Pi Zero (pygpod resizes the art per track) and wasted
    megabytes per track. `cache` maps a cover's hash to its replacement, so
    an album's shared cover is decoded once.

    Returns "none" (no cover, or one too big to decode safely, now
    removed: the caller then adds Navidrome's), "kept" (already small),
    "shrunk", or "unchecked" (mutagen/Pillow not available - run under the
    venv).
    """
    global _warned_no_cover_tools
    try:
        import hashlib
        import io
        from mutagen.flac import FLAC, Picture
        from mutagen.id3 import APIC, ID3, ID3NoHeaderError
        from mutagen.mp4 import MP4, MP4Cover
        from PIL import Image
    except ImportError:
        if not _warned_no_cover_tools:
            log.warning("mutagen/Pillow missing: covers not shrunk (run with the venv, /opt/songdock/venv)")
            _warned_no_cover_tools = True
        return "unchecked"

    def smaller(data):
        """Replacement JPEG bytes, None if the cover is already fine, or
        False if it's too big to decode here (remove it)."""
        key = hashlib.sha1(data).hexdigest()
        if cache is not None and key in cache:
            return cache[key]
        im = Image.open(io.BytesIO(data))          # reads the header only
        if (max(im.size) <= COVER_MAX and len(data) <= COVER_MAX_BYTES
                and im.format == "JPEG"):
            new = None
        else:
            im.draft("RGB", (COVER_MAX, COVER_MAX))   # JPEG: decode at reduced scale
            width, height = im.size
            if width * height > max_cover_pixels():
                log.info("Cover too big to decode here (%dx%d): using the server's instead",
                         width, height)
                new = False
                if cache is not None:
                    cache[key] = new
                return new
            im = im.convert("RGB")
            im.thumbnail((COVER_MAX, COVER_MAX), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90, optimize=True, progressive=False)
            new = buf.getvalue()
        if cache is not None:
            cache[key] = new
        return new

    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            return "none"
        pics = tags.getall("APIC")
        if not pics:
            return "none"
        front = next((p for p in pics if p.type == 3), pics[0])
        new = smaller(front.data)
        if new is False:
            tags.delall("APIC")
            tags.save(path, v2_version=3)
            return "none"
        if new is None and len(pics) == 1:
            return "kept"
        tags.delall("APIC")                         # keep one cover, not several
        tags.add(APIC(encoding=3, mime="image/jpeg" if new else front.mime,
                      type=3, desc="", data=new or front.data))
        tags.save(path, v2_version=3)
        return "shrunk" if new else "kept"
    if ext in (".m4a", ".mp4"):
        f = MP4(path)
        covers = (f.tags or {}).get("covr")
        if not covers:
            return "none"
        new = smaller(bytes(covers[0]))
        if new is False:
            del f.tags["covr"]
            f.save()
            return "none"
        if new is None and len(covers) == 1:
            return "kept"
        f.tags["covr"] = [MP4Cover(new, imageformat=MP4Cover.FORMAT_JPEG)] if new else covers[:1]
        f.save()
        return "shrunk" if new else "kept"
    if ext == ".flac":
        f = FLAC(path)
        if not f.pictures:
            return "none"
        front = next((p for p in f.pictures if p.type == 3), f.pictures[0])
        new = smaller(front.data)
        if new is False:
            f.clear_pictures()
            f.save()
            return "none"
        if new is None and len(f.pictures) == 1:
            return "kept"
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/jpeg" if new else front.mime, new or front.data
        f.clear_pictures()
        f.add_picture(pic)
        f.save()
        return "shrunk" if new else "kept"
    return "none"


def add_server_cover(path, t, client, images, cache=None):
    """Embed Navidrome's cover in a file that has none, then shrink it like
    any other cover.

    Navidrome also shows covers kept beside the music (e.g. a folder's
    cover.jpg), which never reach a converted file; the iPod only uses
    embedded art. `images` maps a coverArt ID to the server's image (None:
    it has none), so an album's cover is fetched once. Returns "navidrome"
    (added), "missing" (the server has no cover either) or "none" (couldn't
    tell: no mutagen, or not a format we tag). A network error is raised,
    so the track is tried again next run.
    """
    try:
        from mutagen.flac import FLAC, Picture
        from mutagen.id3 import APIC, ID3, ID3NoHeaderError
        from mutagen.mp4 import MP4, MP4Cover
    except ImportError:
        return "none"
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".mp3", ".m4a", ".mp4", ".flac"):
        return "none"
    cover_id = t.get("coverArt") or t.get("albumId")
    if not cover_id:
        return "missing"
    if cover_id not in images:
        try:
            images[cover_id] = client.cover_art(cover_id, size=COVER_MAX)
        except SubsonicError as e:
            if e.network:
                raise
            images[cover_id] = None
    data = images[cover_id]
    if not data:
        return "missing"
    # Whatever the server sends (Aurral: WebP) goes in as the JPEG the iPod reads.
    data = normalize_cover(data) or data
    png = data.startswith(b"\x89PNG")
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(APIC(encoding=3, mime="image/png" if png else "image/jpeg",
                      type=3, desc="", data=data))
        tags.save(path, v2_version=3)
    elif ext == ".flac":
        f = FLAC(path)
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/png" if png else "image/jpeg", data
        f.add_picture(pic)
        f.save()
    else:
        f = MP4(path)
        if f.tags is None:
            f.add_tags()
        f.tags["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if png
                                   else MP4Cover.FORMAT_JPEG)]
        f.save()
    shrink_cover(path, cache)       # PNG or oversized -> 600px baseline JPEG
    return "navidrome"


# ---------------------------------------------------------- album art ----
# An album's songs show the album's cover (user, 2026-11-25). Aurral gives every song
# its album's coverArt, but the files it serves keep the cover of whatever release they
# came from: RAVEPOP's songs carried five covers, most of them another single's, and the
# iPod showed one of those. The server's album cover is also the one a person picks
# (Aurral lets them choose a variant). A song whose coverArt is its own (Navidrome:
# "mf-<song id>_...", the file's own art) keeps its file's cover, as before.
COVERS_DIR = "covers"          # cache/covers/<art>.jpg, the server's album covers
COVER_REFRESH_EACH_CHECK = 20  # album covers fetched again per check, stalest first,
COVER_REFRESH_SHARE = 40       # or this share of them: a changed cover shows in ~a day
COVER_NEW_PER_CHECK = 400      # covers not seen before, fetched per check


def album_cover_id(t):
    """The server's coverArt ID for a song when it's its album's cover, else None."""
    cover = t.get("coverArt")
    if not cover or not t.get("albumId") or t["id"] in cover:
        return None
    return cover


def normalize_cover(data):
    """The server's image as the dock embeds covers: a JPEG of at most COVER_MAX px
    and COVER_MAX_BYTES, kept byte for byte when it already is one, so the same image
    gives the same bytes every time. None if it can't be read (or is too big to
    decode here)."""
    import io
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if max(im.size) <= COVER_MAX and len(data) <= COVER_MAX_BYTES and im.format == "JPEG":
            return data
        im.draft("RGB", (COVER_MAX, COVER_MAX))
        if im.size[0] * im.size[1] > max_cover_pixels():
            return None
        im = im.convert("RGB")
        im.thumbnail((COVER_MAX, COVER_MAX), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=90, optimize=True, progressive=False)
        return buf.getvalue()
    except Exception:
        return None


COVERS_FILE = "covers.json"    # cache/covers.json: what album_art knows (not in the plan,
                               # whose times would change and rewrite it every check)


def album_art(client, songs, known, cache_dir, clock=time.time, dry_run=False):
    """({song id: art}, covers): which album cover each song shows. `art` names
    cache/covers/<art>.jpg (a hash of the image). known / covers: {coverArt ID: {"art":
    art or None (the server has none), "checked": epoch}}, kept in cache/covers.json. New IDs
    are fetched (up to COVER_NEW_PER_CHECK), and the stalest few again each check, since
    a server can't say when a cover changed. A network failure ends the fetching for
    this check; what's known stays."""
    import hashlib
    covers_dir = os.path.join(cache_dir, COVERS_DIR)
    ids = {c for c in map(album_cover_id, songs) if c}

    def on_disk(e):
        return not e.get("art") or os.path.exists(os.path.join(covers_dir, e["art"] + ".jpg"))
    kept = {c: dict(known[c]) for c in ids if c in known and on_disk(known[c])}
    stale = sorted(kept, key=lambda c: (kept[c].get("checked", 0), c))
    stale = stale[:max(COVER_REFRESH_EACH_CHECK, math.ceil(len(kept) / COVER_REFRESH_SHARE))]
    new = sorted(ids - kept.keys())
    changed = 0
    for cid in new[:COVER_NEW_PER_CHECK] + stale:
        try:
            data = client.cover_art(cid, size=COVER_MAX)
        except SubsonicError as e:
            if e.network:
                log.warning("Couldn't fetch album covers (%s); the next check carries on", e)
                break
            data = None
        jpeg = normalize_cover(data) if data else None
        art = hashlib.sha1(jpeg).hexdigest()[:20] if jpeg else None
        if art and not dry_run:
            path = os.path.join(covers_dir, art + ".jpg")
            if not os.path.exists(path):
                os.makedirs(covers_dir, exist_ok=True)
                write_bytes_atomic(path, jpeg)
        if cid in kept and kept[cid].get("art") != art:
            changed += 1
        kept[cid] = {"art": art, "checked": int(clock())}
    if changed:
        log.info("%d album cover(s) changed on the server", changed)
    if not dry_run and os.path.isdir(covers_dir):
        used = {e["art"] + ".jpg" for e in kept.values() if e.get("art")}
        for name in os.listdir(covers_dir):
            if name not in used:
                os.remove(os.path.join(covers_dir, name))
    art = {}
    for t in songs:
        e = kept.get(album_cover_id(t))
        if e and e.get("art"):
            art[t["id"]] = e["art"]
    return art, kept


def write_bytes_atomic(path, data):
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


COVER_EXTENSIONS = (".mp3", ".m4a", ".mp4", ".flac")    # what embed_cover can tag


def carries_cover(path, art):
    """Whether the file's only cover is already the image named `art` (album_art names
    a cover by the start of its SHA-1). Reads the tags only. A check stopped half-way
    records nothing, so the next one would otherwise rewrite the files it had done."""
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext == ".mp3":
            from mutagen.id3 import ID3
            images = [p.data for p in ID3(path).getall("APIC")]
        elif ext in (".m4a", ".mp4"):
            from mutagen.mp4 import MP4
            images = [bytes(c) for c in (MP4(path).tags or {}).get("covr", [])]
        elif ext == ".flac":
            from mutagen.flac import FLAC
            images = [p.data for p in FLAC(path).pictures]
        else:
            return False
    except Exception:
        return False
    return len(images) == 1 and hashlib.sha1(images[0]).hexdigest()[:20] == art


def embed_cover(path, jpeg):
    """Make `jpeg` the file's only cover (tags only; the audio is untouched).
    False for a format it can't tag (COVER_EXTENSIONS)."""
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC, ID3, ID3NoHeaderError
    from mutagen.mp4 import MP4, MP4Cover
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=jpeg))
        tags.save(path, v2_version=3)
    elif ext in (".m4a", ".mp4"):
        f = MP4(path)
        if f.tags is None:
            f.add_tags()
        f.tags["covr"] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
        f.save()
    elif ext == ".flac":
        f = FLAC(path)
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/jpeg", jpeg
        f.clear_pictures()
        f.add_picture(pic)
        f.save()
    else:
        return False
    return True


# --------------------------------------------------------------- workers ----
HOT_C = 75.0               # above this, convert one track at a time until it cools


def resolve_workers(setting="auto", cpu_count=None):
    """How many conversions to run at once.

    "auto" = cores - 1 (at least 1): 1 on a Pi Zero W, 3 on a Pi Zero 2 W.
    Worked out every run, so moving the SD card to another board just works.
    The spare core's worth is for the sync, the screen, and the system;
    nice 19 means a sync still wins the CPU whenever it needs it.
    """
    if setting in (None, "auto"):
        return max(1, (cpu_count or os.cpu_count() or 1) - 1)
    return max(1, int(setting))


def cpu_temp():
    """SoC temperature in degrees C, or None if unknown (e.g. not a Pi)."""
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000
    except (OSError, ValueError):
        return None


class ConversionSlots:
    """Lets at most `limit` conversions run at once; only one while the Pi is
    hot (multi-core boards in an enclosure can reach thermal throttling)."""

    def __init__(self, limit, temp=cpu_temp, recheck=10):
        self.limit, self.temp, self.recheck = limit, temp, recheck
        self.active = 0
        self.cond = threading.Condition()
        self.warned_hot = False

    def __enter__(self):
        with self.cond:
            while True:
                t = self.temp()
                hot = t is not None and t >= HOT_C
                if hot and not self.warned_hot:
                    log.warning("Pi is at %.0f C: converting one track at a time", t)
                    self.warned_hot = True
                if self.active < (1 if hot else self.limit):
                    self.active += 1
                    return self
                self.cond.wait(timeout=self.recheck)   # re-check the temperature

    def __exit__(self, *exc):
        with self.cond:
            self.active -= 1
            self.cond.notify_all()


def fsync_file(path):
    """Make sure a file's data is on the SD card before we rename it."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def convert(src, dst, options, duration=None):
    """FLAC (or other) -> another format (ffmpeg audio `options`), keeping
    tags and cover art.

    If the cover art can't be carried over, retries without it rather than
    failing the track.
    """
    from_stream = os.path.splitext(src)[1].lstrip(".").lower() in OGG_SUFFIXES
    base = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", src, *options, "-map_metadata", "0:s:a:0" if from_stream else "0"]
    attempts = [(["-c:v", "copy", "-disposition:v", "attached_pic"], "with cover art"),
                (["-vn"], "without cover art")]
    timeout = max(600, int(duration or 0) * 10)    # the Pi Zero is slow
    for extra, how in attempts:
        try:
            r = subprocess.run(base + extra + [dst], capture_output=True,
                               text=True, errors="replace", timeout=timeout)
        except FileNotFoundError:
            raise PrepareError("ffmpeg isn't installed (sudo apt install ffmpeg)") from None
        if r.returncode == 0:
            return
        log.warning("ffmpeg failed %s: %s", how, r.stderr.strip()[-400:])
    raise PrepareError("conversion failed")


# No clipping (user, 2026-11-04: "We should absolutely be encoding in ways that
# don't clip"). A loud master made into an MP3 decodes above full scale, and the
# player clips it: 33 of 40 sampled songs did, up to +3 dB (Venjent - Chipshop
# Chewsday). Every MP3 in the cache is measured once at full level, and lowered
# without re-encoding (mp3gain: the gain field of each frame, 1.5 dB steps,
# exact and lossless) just enough not to clip. A whole album gets the same
# steps, those of its loudest song (user: albums with deliberately quiet parts
# must keep them), and an album's steps only ever grow, so it stays even. A
# lowered song's encoding says so ("mp3 v0 -1.5dB"), so players swap it.
MP3GAIN = "mp3gain"
GAIN_STEP = 1.50515      # dB per mp3gain step: 2 ** (1/4) in amplitude
CLIP_CEILING = -0.2      # dBFS: a decoded peak above this would clip on a player


#
# AAC files kept as they are clip too (2026-11-12: Vulpey - Sever, a 256 kbps
# AAC made by ffmpeg, decodes to +4.2 dBFS and crackled on the iPod from its
# first second). AAC has no mp3gain: aacgain isn't in Debian. So each is
# measured once too, and one that would clip is converted to MP3 (from the
# decoded floats, which keep the peaks) and lowered like any other. A lossy to
# lossy conversion, but a small loss next to clipping. ALAC in .m4a never goes
# above full scale, so it stays as it is.
AAC_SUFFIXES = {"m4a", "aac"}


def loud_aac(entries):
    """IDs of AAC sources to make into MP3s, from plan entries: those measured
    above CLIP_CEILING, and those already made into MP3s (their MP3's peak may
    measure a little lower; this keeps them from flipping back)."""
    return {e["id"] for e in entries
            if (e.get("source_suffix") or "").lower() in AAC_SUFFIXES
            and ((e.get("peak") is not None and e["peak"] > CLIP_CEILING)
                 or (e.get("encoding") or "").startswith("mp3 "))}


def decoded_peak(path):
    """The highest sample of `path` decoded to floating point, in dBFS (above
    0 = clipping on a player). Streams: about 3 s for a song on a Pi Zero 2 W.
    ffmpeg prints the file's tags here, as they are: errors="replace", or a tag
    that isn't UTF-8 fails the song (Virtual Riot - We're Not Alone, 2026-11-25)."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", path,
                        "-map", "0:a", "-af", "aformat=sample_fmts=flt,astats="
                        "measure_perchannel=none:measure_overall=Peak_level",
                        "-f", "null", "-"], capture_output=True, text=True,
                       errors="replace", timeout=600)
    found = re.findall(r"Peak level dB: (-?[\d.]+|-?inf)", r.stderr)
    if r.returncode or not found:
        raise PrepareError(f"couldn't measure the peak: {r.stderr.strip()[-200:]}")
    return float(found[-1])


def steps_needed(peak):
    """mp3gain steps that bring a song peaking at `peak` dBFS (at full level)
    under CLIP_CEILING."""
    return 0 if peak <= CLIP_CEILING else math.ceil((peak - CLIP_CEILING) / GAIN_STEP)


def lower(path, steps):
    """Lower an MP3 by `steps` mp3gain steps, in place (no re-encoding; no
    tags added)."""
    r = subprocess.run([MP3GAIN, "-g", str(-steps), "-c", "-s", "s", path],
                       capture_output=True, text=True, errors="replace", timeout=300)
    if r.returncode:
        raise PrepareError(f"mp3gain failed: {(r.stderr or r.stdout).strip()[-200:]}")


def gain_label(base, steps):
    """A file's encoding: "mp3 v0", or "mp3 v0 -1.5dB" when lowered."""
    return f"{base} -{1.5 * steps:.1f}dB" if steps else base


def base_label(label):
    """The settings part of an encoding: "mp3 v0 -1.5dB" -> "mp3 v0"."""
    return re.sub(r" -\d+(\.\d+)?dB$", "", label) if label else label


def label_steps(label):
    """mp3gain steps in an encoding: "mp3 v0 -3.0dB" -> 2."""
    found = re.search(r" -(\d+(\.\d+)?)dB$", label or "")
    return round(float(found.group(1)) / 1.5) if found else 0


def album_key(t):
    """Which album a song's gain goes with: Navidrome's album, else its name."""
    return t.get("albumId") or ((t.get("displayAlbumArtist") or t.get("artist") or ""),
                                t.get("album") or "")


def fill_missing_tags(path, t):
    """Give a prepared file Navidrome's title/artist/album/track/disc/year
    where it has none, so the player never falls back to the file name (the
    Navidrome ID). Tags the file already has are left alone. Returns True if
    the file was changed. Needs mutagen (the venv); without it, does nothing."""
    try:
        import mutagen
        from mutagen.easyid3 import EasyID3
    except ImportError:
        return False
    audio = mutagen.File(path, easy=True)
    if audio is None:
        return False
    if audio.tags is None:
        audio.add_tags()
    changed = False
    for key, field in TAG_FIELDS:
        value = t.get(field)
        if value and not audio.tags.get(key):
            audio.tags[key] = str(value)
            changed = True
    if changed:
        if isinstance(audio.tags, EasyID3):
            audio.save(v2_version=3)       # ID3v2.3: what old iPods read
        else:
            audio.save()
    return changed


def dir_bytes(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


MAX_FILE_SHARE = 0.5         # a song may use at most half the room the cache can have


def cache_room(cache_dir, max_bytes, disk_usage=shutil.disk_usage):
    """The most the cache can ever hold: max_cache_gb, or what keeping the
    SD card under 80% full leaves once everything else on it is counted,
    whichever is less. A song being converted reserves twice its size, so
    one of up to half this always fits in an emptied cache."""
    usage = disk_usage(cache_dir)
    others = usage.used - dir_bytes(cache_dir)
    return max(0, min(max_bytes, MAX_DISK_FRACTION * usage.total - others))


def no_room(cache_dir, need, max_bytes, disk_usage=shutil.disk_usage):
    """Return why `need` more bytes won't fit, or None if they will."""
    if dir_bytes(cache_dir) + need > max_bytes:
        return "cache limit (max_cache_gb) reached"
    usage = disk_usage(cache_dir)
    if (usage.used + need) / usage.total > MAX_DISK_FRACTION:
        return "SD card would be over 80% full"
    return None


def write_json_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_manifest(cache_dir):
    try:
        with open(os.path.join(cache_dir, "manifest.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# --------------------------------------------------------------- prepare ----
class KeptTracks:
    """Tracks that left every target but stay cached for the grace period
    (removal_grace_days), in case they're re-added. Stored in retired.json:
    {cache file name: {"since": epoch, **its last manifest entry}}.
    They're not in the plan, so the next sync still removes them from the
    player; re-adding one within the grace period reuses the file."""

    def __init__(self, cache_dir, tracks_dir, clock=time.time):
        self.path = os.path.join(cache_dir, "retired.json")
        self.tracks_dir = tracks_dir
        self.clock = clock
        try:
            with open(self.path) as f:
                self.items = json.load(f)
        except (OSError, ValueError):
            self.items = {}
        self.dirty = False

    def keep(self, name, entry):
        if name not in self.items:
            self.items[name] = {**(entry or {}), "since": self.clock()}
            self.dirty = True
            return True
        return False

    def reuse(self, name):
        if self.items.pop(name, None) is not None:
            self.dirty = True
            return True
        return False

    def drop(self, name, why):
        info = self.items.pop(name, {})
        self.dirty = True
        path = os.path.join(self.tracks_dir, name)
        if os.path.exists(path):
            os.remove(path)
        log.info("Deleting kept track (%s): %s - %s", why, info.get("artist"),
                 info.get("title") or name)

    def oldest(self):
        return min(self.items, key=lambda n: self.items[n]["since"]) if self.items else None

    def expire(self, grace_days):
        for name in sorted(self.items, key=lambda n: self.items[n]["since"]):
            if self.clock() - self.items[name]["since"] >= grace_days * DAY:
                self.drop(name, f"grace period of {grace_days} days over"
                          if grace_days else "no grace period")

    def save(self):
        if self.dirty:
            write_json_atomic(self.path, self.items)
            self.dirty = False


# sync_batch_size = "auto": about BATCH_GROUPS hand-overs per run, each at
# least BATCH_MIN and at most BATCH_MAX tracks (user's rule, 2026-10-26).
# Every hand-over rewrites the whole plan (~21 MB at 40,000 tracks) and the
# sync re-reads it: a few hundred per run at most. Smaller batches start
# copying sooner and leave less to copy once conversion ends.
BATCH_GROUPS, BATCH_MIN, BATCH_MAX = 20, 25, 500


def batch_size(setting, count, cores):
    """Tracks per hand-over for a run preparing `count` tracks (0 = none:
    one core, where a sync would only slow conversion, or turned off)."""
    if cores < 2:
        return 0
    if setting == "auto":
        return min(BATCH_MAX, max(BATCH_MIN, -(-count // BATCH_GROUPS)))
    return int(setting or 0)


def last_played_at(track, plays):
    """When a song was last played (epoch; 0 = never): Navidrome's date or
    the dock's own record of plays, whichever is later."""
    played = plays.get(track["id"]) or 0
    try:
        when = datetime.fromisoformat((track.get("played") or "").replace("Z", "+00:00"))
        return max(played, when.timestamp())
    except ValueError:
        return played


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


def prepare(client, cfg, cache_dir, show=None, convert_fn=convert,
            dry_run=False, disk_usage=shutil.disk_usage, clock=time.time,
            on_player=None, on_batch=None, cpu_count=None, on_progress=None,
            player_kinds=None, plays=None, players_full=False, peak_fn=None,
            lower_fn="auto", rename_fn=None, genre_fetch=None, probe_fn=probe_audio):
    """Bring the cache in line with the target. Returns a summary dict.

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
    renamed = follow_new_ids(previous, targets, cache_dir, rename_fn, dry_run, sources,
                             still={e["id"] for e in unreadable_kept})
    if renamed:
        on_player = {renamed.get(k, k): v for k, v in (on_player or {}).items()}
        plays = {renamed.get(k, k): v for k, v in (plays or {}).items()}
    check_shrink(previous, targets, playlists, cache_dir, clock, dry_run,
                 kept={e["id"] for e in unreadable_kept})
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
    grace = int(cfg["sync"].get("removal_grace_days", 7))
    prev_entries = {t["file"].split("/", 1)[-1]: t for t in previous.get("tracks", [])}
    wanted_stems = {os.path.splitext(n)[0] for n in wanted}
    for name in to_remove:
        if os.path.splitext(name)[0] in wanted_stems and name not in kept.items:
            # Same song, old format (e.g. .m4a after switching to MP3): it'll
            # never be reused, so no grace period.
            os.remove(os.path.join(tracks_dir, name))
            log.info("Deleted old format of a still-wanted track: %s", name)
            continue
        entry = prev_entries.get(name)
        if kept.keep(name, entry) and grace:
            log.info("No longer targeted, kept %d days in case it's re-added: %s - %s",
                     grace, (entry or {}).get("artist"), (entry or {}).get("title") or name)
    reused = 0             # re-added songs whose cached file is reused: no conversion,
    for name in wanted:    # but they still have to reach the iPod (PREPARE & SYNC total)
        if kept.reuse(name):
            reused += 1
            log.info("Re-added within the grace period, reusing: %s", label(wanted[name]))
    kept.expire(grace)
    while kept.items:
        usage = disk_usage(cache_dir)
        if usage.free / usage.total >= MIN_FREE_FOR_KEPT:
            break
        kept.drop(kept.oldest(), "SD card below 25% free")
    kept.save()

    # Shrink covers on tracks cached before covers were checked, and give
    # coverless ones Navidrome's cover (one-time pass per track; "none" =
    # not yet asked the server; each file is edited in tmp/ and swapped in
    # whole).
    cover_cache, covers, server_images = {}, {}, {}
    checked = {t["id"]: t.get("cover")
               for t in list(previous.get("tracks", [])) + previous.get("on_player", [])
               + list(kept.items.values())
               if t.get("cover_max") == COVER_MAX and "id" in t}
    missing_names = {n for n, _ in missing}
    unchecked = [(n, t) for n, t in wanted.items()
                 if n in existing and n not in missing_names
                 and checked.get(t["id"], "none") == "none"]
    if unchecked:
        log.info("Checking covers on %d cached tracks", len(unchecked))
    offline = False
    for i, (name, t) in enumerate(unchecked):
        if show and i % 10 == 0:
            show("preparing", "--done", str(i), "--total", str(len(unchecked)),
                 "--detail", f"Checking covers: {label(t)}")
        tmp = os.path.join(tmp_dir, f"cover-{name}")
        try:
            shutil.copy2(os.path.join(tracks_dir, name), tmp)
            result = shrink_cover(tmp, cover_cache)
            if result == "none" and not offline:
                try:
                    result = add_server_cover(tmp, t, client, server_images, cover_cache)
                except SubsonicError as e:
                    log.warning("Can't get covers from the server (%s); next run tries again", e)
                    offline = True
                if result == "navidrome":
                    log.info("Added the server's cover: %s", label(t))
            if result in ("shrunk", "navidrome"):
                fsync_file(tmp)
                os.replace(tmp, os.path.join(tracks_dir, name))
            covers[t["id"]] = result
        except Exception:
            log.exception("Couldn't check the cover of %s (left as is)", label(t))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    covers.update({k: v for k, v in checked.items() if k not in covers})

    # Every song of an album shows the album's cover from the server (album_art): put
    # it in cached files that don't carry it yet; new conversions get it as they're
    # made. `carried`: the cover each cached file holds, from the last plan.
    covers_path = os.path.join(cache_dir, COVERS_FILE)
    try:
        with open(covers_path) as f:
            known_covers = json.load(f)
    except (OSError, ValueError):
        known_covers = {}
    try:
        art_of, known_covers = album_art(client, targets, known_covers, cache_dir, clock,
                                         dry_run)
    except Exception:
        log.exception("Couldn't check album covers (files keep their covers)")
        art_of = {}
    if not dry_run and known_covers:
        write_json_atomic(covers_path, known_covers)
    carried = {t["id"]: t["art"] for t in previous.get("tracks", []) if t.get("art")}
    # Files that couldn't take a cover, by the cover tried: not tried again (each try
    # copies the whole file) until that album's cover changes (user, 2026-11-26).
    no_art = {t["id"]: t["art_skipped"] for t in previous.get("tracks", [])
              if t.get("art_skipped")}
    for _, t in missing:                       # made again this run: carries what it's given
        carried.pop(t["id"], None)
        no_art.pop(t["id"], None)

    def cover_file(art):
        with open(os.path.join(cache_dir, COVERS_DIR, art + ".jpg"), "rb") as f:
            return f.read()
    restyle = [(n, t) for n, t in wanted.items()
               if n in existing and n not in missing_names and art_of.get(t["id"])
               and carried.get(t["id"]) != art_of[t["id"]]
               and no_art.get(t["id"]) != art_of[t["id"]]]
    for name, t in [r for r in restyle if not r[0].lower().endswith(COVER_EXTENSIONS)]:
        no_art[t["id"]] = art_of[t["id"]]        # a format with no cover tag: never copied
    restyle = [r for r in restyle if r[0].lower().endswith(COVER_EXTENSIONS)]
    if restyle and not dry_run:
        log.info("Putting album covers in %d cached file(s)", len(restyle))
        done = 0
        for i, (name, t) in enumerate(restyle):
            if show and i % 25 == 0:
                show("preparing", "--done", str(i), "--total", str(len(restyle)),
                     "--detail", f"Album covers: {label(t)}")
            if carries_cover(os.path.join(tracks_dir, name), art_of[t["id"]]):
                carried[t["id"]] = art_of[t["id"]]       # done by a check that was cut off
                done += 1
                continue
            tmp = os.path.join(tmp_dir, f"art-{name}")
            try:
                shutil.copy2(os.path.join(tracks_dir, name), tmp)
                if embed_cover(tmp, cover_file(art_of[t["id"]])):
                    fsync_file(tmp)
                    os.replace(tmp, os.path.join(tracks_dir, name))
                    carried[t["id"]] = art_of[t["id"]]
                    done += 1
                else:
                    no_art[t["id"]] = art_of[t["id"]]
            except Exception:
                no_art[t["id"]] = art_of[t["id"]]
                log.exception("Couldn't put the album cover in %s (left as is; tried again "
                              "only if the album's cover changes)", label(t))
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
        log.info("Album covers: %d of %d cached file(s) now carry their album's cover",
                 done, len(restyle))

    # Ogg/Opus-sourced tracks converted before tags were read from the audio
    # stream have no title/artist: fill them in from Navidrome (cheap; only
    # these few files are checked, and each is written only if incomplete).
    for name, t in wanted.items():
        if (name in existing and name not in missing_names
                and (t.get("suffix") or "").lower() in OGG_SUFFIXES):
            tmp = os.path.join(tmp_dir, f"tags-{name}")
            try:
                shutil.copy2(os.path.join(tracks_dir, name), tmp)
                if fill_missing_tags(tmp, t):
                    fsync_file(tmp)
                    os.replace(tmp, os.path.join(tracks_dir, name))
                    log.info("Filled in missing tags from the server: %s", label(t))
            except Exception:
                log.exception("Couldn't check the tags of %s (left as is)", label(t))
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)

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
                    if embed_cover(out, cover_file(art_of[t["id"]])):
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
                       "reason": "its playlist can't be read on the server right now",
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
            players_full = record.every_player_full()
            player_kinds = record.active_player_kinds()
            plays = record.last_played()
        finally:
            record.close()
    except Exception:
        log.exception("Couldn't read what's on the players (keeping every cached track)")
        on_player, player_kinds, plays = {}, None, {}
        players_full = False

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
