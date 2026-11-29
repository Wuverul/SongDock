"""
prepare_targets.py - what the players should hold, read from the server.

target_tracks turns the configured targets into one set of songs: favorites
(starred_songs: starred songs plus every song of a starred album, with album
answers cached in albums.json) and playlists, by name or by a tag (#ipod,
#lossless, #singles) in their name or comment (playlist_has_tag, strip_tags,
player_playlist_name). lossless_songs reads the #lossless playlists; flow_mark
marks Aurral Flows.

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import logging
import math
import re
import time
from collections import Counter

from subsonic import SubsonicError  # noqa: E402
from prepare_common import PrepareError, unique_ids  # noqa: E402
from prepare_names import album_record, find_album_copies, merge_same_recordings, recording_key, unify_album_artists, unify_album_names  # noqa: E402

log = logging.getLogger("dock_prepare")   # one logger for the whole prepare job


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
