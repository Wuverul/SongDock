"""
prepare_names.py - one tidy name for every song, album and genre in the plan.

One copy per recording, preferring the album over a single (find_album_copies,
merge_same_recordings); one name and one album artist per album
(unify_album_names, unify_album_artists, separate_album_names); compilations by
label (compilation_labels); genres (plan_genres, through music/dock_genres) and
the release shapes the singles albums need (release_shapes). Album records read
from the server are shared through album_fields.

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import logging
import time

import dock_artists  # noqa: E402
import dock_config  # noqa: E402
import dock_genres  # noqa: E402
import dock_lookup  # noqa: E402
from subsonic import SubsonicError  # noqa: E402
from prepare_common import PrepareError, SAME_LENGTH, unique_ids  # noqa: E402

log = logging.getLogger("dock_prepare")   # one logger for the whole prepare job


# Which copy of a recording found on several releases to keep: lower is
# better ("favor the album listing"; user, 2026-10-19).
RELEASE_RANK = {"album": 0, "": 1, "ep": 2, "single": 3, "live": 4, "compilation": 5,
                "soundtrack": 5, "remix": 6, "demo": 7}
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
    changed = 0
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
                log.debug("Album artist from the rest of its album: %s - %s: %r -> %r",
                          s.get("artist"), s.get("title"),
                          s.get("displayAlbumArtist") or s.get("albumArtist"), chosen)
                s["displayAlbumArtist"] = chosen
                changed += 1
    if changed:
        # One line, not one per song: Aurral sends no album artist, so ~1,900 lines a
        # check filled the 50 MB journal in ~3 days (2026-12-14)
        log.info("Album artist taken from the rest of the album for %d song(s)", changed)
    return changed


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
