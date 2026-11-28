"""
dock_genres.py - a short list of genres for the player's Genres menu.

Navidrome gives each song several genre tags ("dance", "electronic",
"rave"). The iPod showed each combination as its own genre, so nearly
every genre held one album (2026-10-19: 56 combinations across 78 albums).
The dock instead files every song under one group from a short list the
user controls ([genres] in config.toml). Only the player's database
changes; Navidrome and the cached files keep their tags.

How a song's group is chosen:
  * The groups are checked in order; the first group with a keyword that
    matches any of the song's tags wins. The order is the priority, so the
    result never shifts as the library grows (user, 2026-10-19).
  * A keyword matches whole words anywhere in a tag, ignoring case and
    punctuation: "rock" matches "alternative rock", "drum and bass" matches
    "dancefloor drum & bass", but "pop" doesn't match "electropop".
  * "release:<type>" matches the album's release type in Navidrome
    (e.g. "release:live"), for things genre tags don't say. "album:<words>"
    matches words in the album's name (e.g. "album:chillhop" files every
    "Chillhop Essentials" volume under Lofi / Chill, whatever its tags).
  * "artist:<name>" files an artist's songs there whatever their tags, ahead of
    every tag rule (user, 2026-11-10: Snail's House is tagged "downtempo,
    chillout" like the albums that do belong in Lofi / Chill). The whole name,
    as the song's artist or album artist (case and punctuation ignored).
  * "not:<words>" keeps a group from songs with a tag matching the words, so they
    go on to the next group (user, 2026-11-11: Ambient gets Air's "Moon Safari"
    but not "ambient, deep house" tracks: "not:house"). It also stops the group's
    own "artist:" rules (user, 2026-11-11: Electronic's "artist:Snail's House" with
    "not:kawaii future bass", so his kawaii future bass albums reach that group and
    the rest stay in Electronic); another group's "artist:" rule still wins.
  * "playlist:<words>" matches words in the name of a synced playlist holding the
    song (user, 2026-11-28: "Reggae DnB / Jungle" holds jungle remixes still tagged
    as their originals - reggae, afrobeats, soul - so "playlist:dnb" files them
    under DnB). Like "album:", it ranks with the tag rules, in list order.
  * A name may be listed twice: the second entry catches broad tags at a lower
    priority (2026-11-28: "alternative" in a second Indie Pop below Rock, so
    "alternative rock" still goes to Rock). An album's votes count by name.
  * Tags are compared without accents and keep every alphabet: "Électronique",
    "Электронная музыка", an artist in kanji (until 2026-11-28 only a-z and 0-9
    counted, so those matched nothing, and every all-kanji artist was one artist).
    Tags that say nothing about the music ("Music", "Needs Organising": `JUNK_TAGS`)
    are ignored, as if the song had none.
  * No match: the song's tag that the most synced albums carry (ties: the
    song's first tag), but only if at least MIN_TAG_ALBUMS albums carry it
    (user, 2026-11-28: 16 genres on the iPod held one album each, e.g. "2-step",
    "Vocaloid", "Uk Garage"). A rarer tag counts as no tag. The list always
    comes first; counting only names what the list doesn't cover (user,
    2026-10-19). `unmatched = "<name>"` puts all of these under one name.
Then every song of an album gets the group most of its songs got (ties go
to the group listed first; a matched group beats `unmatched`), so an album
never splits across genres. An album with no usable tags (and no "artist:",
"album:" or "playlist:" rule for it) takes the genre most of its artist's tagged
songs got (user, 2026-11-11: 50 albums with no tags sat in "Other"; half were by
artists tagged elsewhere in the library), else genres looked up outside
(dock_lookup), else the genre most songs of a playlist holding it got, when
that playlist is mostly one genre (PLAYLIST_SHARE of at least PLAYLIST_MIN placed
songs; 2026-11-28: "2008-2014 EDM Nostalgia" held 15 untagged songs, while
"Your Top Songs 2016" is a mix and places nothing). Otherwise it stays "Other".
"""

import re
import unicodedata
from collections import Counter

# The default list (config.example.toml carries the same; a test keeps them
# equal). Order is priority, so specific groups come before broad ones:
# "indie rock" before "rock", "lo-fi hip hop" before "hip hop". The user's
# own groups (Chiptune ... Indie Pop) lead; the general categories after
# them (from Discogs' and iTunes' top-level genres, 2026-10-19) catch music
# this library doesn't have yet, e.g. classical or country.
DEFAULT_GROUPS = [
    # What the record is, whatever its style.
    {"name": "Live Recordings", "match": ["release:live", "live"]},
    {"name": "Soundtracks", "match": ["release:soundtrack", "soundtrack", "score", "ost",
                                      "video game music", "musical", "show tunes",
                                      "vgm", "anime", "anison", "bandes originales",
                                      "broadway", "trailer music"]},
    {"name": "Holiday", "match": ["christmas", "holiday", "xmas",
                                  "noel", "navidad", "weihnachten", "hanukkah",
                                  "seasonal"]},
    {"name": "Children's", "match": ["children", "kids", "nursery", "lullaby"]},
    # Not comedy songs (tagged rock or pop too): those go by their sound (2026-11-28).
    {"name": "Spoken Word", "match": ["spoken word", "comedy", "audiobook", "podcast",
                                      "poetry", "speech", "non music", "not:rock",
                                      "not:pop",
                                      "stand up", "audio drama", "radio play",
                                      "lecture"]},
    # The user's groups.
    {"name": "Chiptune", "match": ["chiptune", "chipstep", "bitpop", "8 bit",
                                   "chip music", "nintendocore", "fakebit", "16 bit"]},
    {"name": "Breakcore", "match": ["breakcore", "dariacore", "digital hardcore",
                                    "speedcore", "mashcore",
                                    "drill and bass", "drill n bass"]},
    {"name": "DnB", "match": ["drum and bass", "drum n bass", "dnb", "jungle",
                              "liquid funk", "neurofunk", "drumstep",
                              "jump up", "darkstep", "techstep", "halftime",
                              "drumfunk", "sambass", "crossbreed"]},
    # Not "lo-fi" alone: it's also a sound (indie rock, future bass), which put San Holo
    # and Message to Bears here (user, 2026-11-10); "lo-fi hip hop" is the genre.
    {"name": "Lofi / Chill", "match": ["album:chillhop", "album:lofi", "album:lo fi",
                                       "lo fi hip hop", "lofi hip hop", "chill", "chillout",
                                       "chillhop", "trip hop", "new age",
                                       "jazz hop", "jazzhop", "lofi beats",
                                       "lo fi beats", "study beats"]},
    {"name": "Hip-Hop", "match": ["hip hop", "hiphop", "boom bap", "rap", "trap", "grime",
                                  "drill",
                                  "phonk", "crunk", "g funk", "horrorcore", "hyphy",
                                  "plugg", "pluggnb", "chopped and screwed"]},
    {"name": "Indie Rock", "match": ["indie rock"]},
    {"name": "Indie Pop", "match": ["indie pop", "dream pop", "bedroom pop",
                                    "indietronica", "art pop", "alternative pop",
                                    "chamber pop", "twee pop", "jangle pop",
                                    "indie electronic", "alt pop"]},
    # General categories.
    {"name": "Metal", "match": ["metal", "metalcore", "deathcore", "grindcore", "djent",
                                "thrash", "sludge", "mathcore", "blackgaze",
                                "goregrind"]},
    # Not EDM tagged "country pop" too (2026-11-28: Avicii's "True").
    {"name": "Country", "match": ["country", "bluegrass", "americana", "honky tonk",
                                  "not:house", "not:edm", "not:electronic",
                                  "red dirt", "western swing", "cowpunk", "cajun",
                                  "zydeco", "nashville"]},
    {"name": "Folk", "match": ["folk", "singer songwriter", "singer and songwriter",
                               "acoustic",
                               "shanty", "neofolk", "chanson", "skiffle"]},
    {"name": "Rock", "match": ["rock", "punk", "grunge", "emo", "post hardcore",
                               "screamo", "shoegaze",
                               "oi", "crust", "d beat", "britpop", "no wave",
                               "krautrock", "psychedelia", "rockabilly",
                               "psychobilly", "glam", "emocore", "surf",
                               "not:lovers rock"]},
    {"name": "Electronic", "match": ["electronic", "electronica", "edm", "house", "techno",
                                     "trance", "dubstep", "brostep", "riddim", "electro",
                                     "complextro", "breaks", "dance", "rave", "eurodance",
                                     "hardcore", "footwork", "synthwave", "future bass",
                                     "idm", "uk garage", "2 step", "bassline",
                                     "speed garage", "darksynth", "electronique",
                                     "elektronische", "электронная",
                                     "deathstep", "tearout", "color bass",
                                     "colour bass", "uk funky", "amapiano", "gqom",
                                     "big room", "jackin", "downtempo", "big beat",
                                     "glitch", "vaporwave", "uk bass", "bass music",
                                     "jersey club", "moombahton", "hardstyle",
                                     "hard dance", "gabber", "j core", "frenchcore",
                                     "psytrance", "goa", "electroclash", "eurobeat",
                                     "hi nrg", "minimal", "leftfield", "glitch hop",
                                     "wonky", "nightcore", "midtempo", "nu disco",
                                     "breakbeat", "juke", "retrowave", "outrun",
                                     "chillsynth", "darkwave", "industrial", "ebm",
                                     "cyberpunk", "future garage"]},
    {"name": "Pop", "match": ["pop", "electropop", "hyperpop", "acapella", "a cappella",
                              "vocaloid",
                              "synthpop", "bubblegum", "europop", "boy band",
                              "girl group", "idol", "mandopop", "cantopop",
                              "schlager", "kayokyoku", "eurovision"]},
    {"name": "R&B / Soul", "match": ["r&b", "rnb", "rhythm and blues", "soul", "funk",
                                     "motown", "disco",
                                     "new jack swing", "quiet storm", "doo wop",
                                     "boogie", "go go"]},
    {"name": "Jazz", "match": ["jazz", "bebop", "swing", "big band", "bossa nova",
                               "bop", "dixieland", "ragtime", "lounge", "exotica"]},
    {"name": "Blues", "match": ["blues"]},
    {"name": "Classical", "match": ["classical", "orchestral", "symphony", "opera",
                                    "baroque", "chamber music", "choral", "neoclassical",
                                    "minimalism", "renaissance", "medieval", "early music",
                                    "impressionism", "string quartet", "concerto",
                                    "requiem", "oratorio", "cantata", "chant"]},
    {"name": "Reggae", "match": ["reggae", "ska", "dub", "dancehall", "rocksteady",
                                 "2 tone", "two tone", "ragga", "mento", "calypso",
                                 "soca", "lovers rock"]},
    {"name": "Latin", "match": ["latin", "reggaeton", "salsa", "bachata", "cumbia",
                                "samba", "tango",
                                "merengue", "bolero", "mariachi", "ranchera",
                                "corridos", "norteno", "banda", "vallenato", "mpb",
                                "dembow", "urbano", "forro", "pagode", "sertanejo",
                                "tejano", "mambo"]},
    {"name": "Gospel & Christian", "match": ["gospel", "christian", "worship",
                                             "ccm", "praise", "hymn", "hymns",
                                             "spiritual"]},
    {"name": "World", "match": ["world", "afrobeat", "afrobeats", "celtic", "flamenco",
                                "afropop", "highlife", "soukous", "bhangra",
                                "bollywood", "qawwali", "fado", "klezmer", "balkan",
                                "rai", "enka", "polka"]},
    # Last, so "alternative rock", "alternative r&b" etc. go to their own group first:
    # a bare "Alternative" (Deezer's broad genre) is mostly indie pop (2026-11-28).
    {"name": "Indie Pop", "match": ["alternative"]},
]
# Songs no group matches take their tag most common across the library (by
# albums); "Other" only if they have no tags. A fixed name can be set instead.
DEFAULT_UNMATCHED = ""
NO_TAGS = "Other"
RELEASE = "release:"
ALBUM = "album:"
ARTIST = "artist:"
NOT = "not:"
PLAYLIST = "playlist:"
MIN_TAG_ALBUMS = 3        # albums a tag no group matches needs to be its own genre
PLAYLIST_MIN = 5          # placed songs a playlist needs to lend its genre
PLAYLIST_SHARE = 0.6      # ... and the share of them in one genre
# Tags that say nothing about the music (normalized): ignored. Seen on the user's
# server 2026-11-28: "Music", "Needs Organising", "Entertainment".
JUNK_TAGS = {"music", "needs organising", "needs organizing", "other", "others",
             "unknown", "genre", "misc", "miscellaneous", "entertainment", "none",
             "various", "uncategorized", "uncategorised", "untagged"}
SMALL_WORDS = {"and", "n", "of", "the", "a"}


def normalize(text):
    """Lower case, "&" as "and", accents off, punctuation as spaces: "Drum & Bass"
    -> " drum and bass ", "Électronique" -> " electronique " (padded, so whole
    words can be found with `in`). Letters of every alphabet are kept."""
    text = unicodedata.normalize("NFKD", (text or "").casefold().replace("&", " and "))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " " + " ".join(re.findall(r"[^\W_]+", text)) + " "


def song_tags(song):
    """A song's genre tags, in Navidrome's order (OpenSubsonic `genres`,
    else the single `genre` field, which may hold "a;b")."""
    names = [g.get("name") for g in song.get("genres") or [] if isinstance(g, dict)]
    if not names and song.get("genre"):
        names = song["genre"].split(";")
    return [n.strip() for n in names
            if n and n.strip() and normalize(n).strip() not in JUNK_TAGS]


def release_types(album):
    """An album's release types, lower case. Navidrome sends a list, or for
    some albums one string such as "album;compilation", or a list holding those.
    Some albums come from Navidrome spelled out letter by letter (seen 2026-11-06:
    "a;l;b;u;m;;; ;c;o;m;p;i;l;a;t;i;o;n" beside stray letters): those words are
    put back together, and single letters dropped."""
    types = album.get("releaseTypes") or []
    if isinstance(types, str):
        types = [types]
    found = []
    for joined in types:
        parts = (joined or "").split(";")
        if len(parts) > 2 and all(len(p) <= 1 for p in parts):
            parts = "".join(p or ";" for p in parts).split(";")   # one letter per part
        for t in parts:
            t = t.strip().lower()
            if len(t) > 1 and t not in found:
                found.append(t)
    return found


def plausible_types(types):
    """False for a release-type list saved before release_types() handled one
    joined string, which was read letter by letter: ["a", "l", "b", "u", "m"].
    Such an entry is read again from Navidrome."""
    return isinstance(types, list) and all(
        isinstance(t, str) and len(t) > 1 and ";" not in t for t in types)


def tidy(tag):
    """'drum and bass' -> 'Drum and Bass' (Navidrome's tags are often lower case)."""
    words = tag.split()
    return " ".join(w if w != w.lower() or (i and w in SMALL_WORDS) else w[:1].upper() + w[1:]
                    for i, w in enumerate(words))


def compile_groups(groups):
    """[(name, [normalized tag keywords], {release types}, [normalized
    album-name keywords], {normalized artist names}, [normalized excluded tag
    keywords], [normalized playlist-name keywords])], in order."""
    out = []
    for g in groups:
        words, types, album_words, artists, nots, lists = [], set(), [], set(), [], []
        for kw in g["match"]:
            if kw.lower().startswith(PLAYLIST):
                lists.append(normalize(kw[len(PLAYLIST):]))
            elif kw.lower().startswith(NOT):
                nots.append(normalize(kw[len(NOT):]))
            elif kw.lower().startswith(ARTIST):
                artists.add(normalize(kw[len(ARTIST):]))
            elif kw.lower().startswith(RELEASE):
                types.add(kw[len(RELEASE):].strip().lower())
            elif kw.lower().startswith(ALBUM):
                album_words.append(normalize(kw[len(ALBUM):]))
            else:
                words.append(normalize(kw))
        out.append((g["name"], words, types, album_words, artists, nots, lists))
    return out


def uses_release_types(groups):
    return any(kw.lower().startswith(RELEASE) for g in groups for kw in g["match"])


def song_group(tags, types, compiled, album="", artists=(), playlists=()):
    """(rank, group name) for one song; rank = len(compiled) if no match.
    artists: the song's artist names (artist, album artist). playlists: names of
    the synced playlists holding it."""
    names = {normalize(a) for a in artists if a and normalize(a).strip()}
    norm = [normalize(t) for t in tags]
    for rank, group in enumerate(compiled):
        if group[4] & names and not any(w in t for w in group[5] for t in norm):
            return rank, group[0]
    album = normalize(album)
    lists = [normalize(p) for p in playlists]
    for rank, (name, words, rtypes, album_words, _, nots, list_words) in enumerate(compiled):
        if any(w in t for w in nots for t in norm):
            continue                                 # "not:" rules this group out
        if rtypes & set(types) or any(w in album for w in album_words) \
                or any(w in p for w in list_words for p in lists) \
                or any(w in t for w in words for t in norm):
            return rank, name
    return len(compiled), None


def tag_album_counts(songs):
    """{lower-case tag: how many albums carry it} across the synced songs."""
    albums = {}
    for s in songs:
        for t in song_tags(s):
            albums.setdefault(t.lower(), set()).add(album_key(s))
    return {t: len(a) for t, a in albums.items()}


def most_common_tag(tags, albums_with, minimum=1):
    """The tag the most albums carry (ties: the earlier tag), tidied; None
    for no tags, or if it's on fewer than `minimum` albums."""
    if not tags:
        return None
    best = max(enumerate(tags), key=lambda it: (albums_with.get(it[1].lower(), 0), -it[0]))
    if albums_with.get(best[1].lower(), 0) < minimum:
        return None
    return tidy(best[1])


def song_artists(song):
    """The names an "artist:" keyword can match: the song's artist and album artist
    (each name of a joined one, "A \u2022 B")."""
    names = [song.get("artist"), song.get("displayAlbumArtist"), song.get("albumArtist")]
    names += [a.get("name") for a in (song.get("artists") or []) + (song.get("albumArtists") or [])
              if isinstance(a, dict)]
    return {p.strip() for n in names if n for p in re.split(r"\s+\u2022\s+", n)}


def album_key(song):
    return song.get("albumId") or (song.get("album"), song.get("albumArtist") or song.get("artist"))


def assign(songs, groups, unmatched=DEFAULT_UNMATCHED, album_types=None, web_genres=None,
           unplaced=None, playlists=None):
    """{song id: genre} for the player. album_types: {album id: [release
    types]} (only needed if a group uses "release:"). web_genres: {album key:
    [genre names]} from dock_lookup, used only for albums nothing else places;
    unplaced (a set, filled in): the keys of those albums, to look up.
    playlists: {playlist name: [song ids]} of the synced playlists, for
    "playlist:" rules and for albums still unplaced at the end."""
    compiled = compile_groups(groups)
    album_types = album_types or {}
    albums_with = tag_album_counts(songs)
    in_lists = {}
    for name, ids in (playlists or {}).items():
        for i in ids:
            in_lists.setdefault(i, []).append(name)
    picks = {}                     # song id -> (rank, genre)
    untagged = set()               # no usable tags, no rule: placed by the fallbacks
    for s in songs:
        tags = song_tags(s)
        rank, name = song_group(tags, album_types.get(s.get("albumId"), []), compiled,
                                s.get("album"), song_artists(s), in_lists.get(s["id"], ()))
        if name is None:
            name = most_common_tag(tags, albums_with, MIN_TAG_ALBUMS)
            if name is None:
                untagged.add(s["id"])
            name = unmatched or name or NO_TAGS
        picks[s["id"]] = (rank, name)
    by_album = {}
    for s in songs:
        by_album.setdefault(album_key(s), []).append(picks[s["id"]])
    winner = {}
    for key, votes in by_album.items():
        counts, best = Counter(), {}
        for rank, name in votes:                 # by name: a name may be listed twice
            counts[name] += 1
            best[name] = min(rank, best.get(name, rank))
        # A matched group beats `unmatched`; then most songs; then list order.
        winner[key] = min(counts, key=lambda n: (best[n] == len(compiled), -counts[n],
                                                 best[n], n))
    borrowed = borrow_artist_genres(songs, winner, untagged)
    # Albums no tag, rule or artist places: genres from MusicBrainz / Deezer, through
    # the same list ("Electro" -> Electronic), else the most common of them.
    for key in {album_key(s) for s in songs if s["id"] in untagged} - borrowed:
        album = [s for s in songs if album_key(s) == key]
        if not all(s["id"] in untagged for s in album):
            continue
        if unplaced is not None:
            unplaced.add(key)
        tags = (web_genres or {}).get(key)
        if tags:
            s = album[0]
            name = song_group(tags, album_types.get(s.get("albumId"), []), compiled,
                              s.get("album"), song_artists(s))[1]
            name = name or unmatched or most_common_tag(tags, albums_with, MIN_TAG_ALBUMS)
            if name:
                winner[key] = name
    borrow_playlist_genres(songs, winner, untagged, borrowed, in_lists,
                           {unmatched or NO_TAGS, NO_TAGS})
    return {s["id"]: winner[album_key(s)] for s in songs}


def borrow_playlist_genres(songs, winner, untagged, borrowed, in_lists, unplaced_names):
    """Albums still unplaced (every song in `untagged`, not `borrowed`, genre in
    `unplaced_names`) take the genre of a playlist holding their songs, if most of
    that playlist's placed songs share one (PLAYLIST_SHARE of at least PLAYLIST_MIN).
    `winner` is changed in place."""
    lean = {}
    tally = {}
    for s in songs:
        g = winner[album_key(s)]
        if g in unplaced_names:
            continue
        for p in in_lists.get(s["id"], ()):
            tally.setdefault(p, Counter())[g] += 1
    for p, counts in tally.items():
        top, n = counts.most_common(1)[0]
        total = sum(counts.values())
        if total >= PLAYLIST_MIN and n >= PLAYLIST_SHARE * total:
            lean[p] = top
    albums = {}
    for s in songs:
        albums.setdefault(album_key(s), []).append(s)
    for key, album in albums.items():
        if key in borrowed or winner[key] not in unplaced_names \
                or not all(s["id"] in untagged for s in album):
            continue
        votes = Counter(lean[p] for s in album for p in in_lists.get(s["id"], ()) if p in lean)
        if votes:
            winner[key] = votes.most_common(1)[0][0]


def borrow_artist_genres(songs, winner, untagged):
    """Albums whose every song is in `untagged` take the genre most of their
    artist's other songs got ({album key: genre} `winner`, changed in place).
    Returns the keys of the albums that did."""
    by_artist, albums, done = {}, {}, set()
    for s in songs:
        artist = normalize(s.get("artist"))
        albums.setdefault(album_key(s), []).append(s)
        if s["id"] not in untagged:
            by_artist.setdefault(artist, Counter())[winner[album_key(s)]] += 1
    for key, album in albums.items():
        if not all(s["id"] in untagged for s in album):
            continue
        artist = Counter(normalize(s.get("artist")) for s in album).most_common(1)[0][0]
        if by_artist.get(artist):
            winner[key] = by_artist[artist].most_common(1)[0][0]
            done.add(key)
    return done


def summary(songs, genres):
    """Lines for the --genres preview: each genre with its albums, and the
    tags that fed it."""
    albums, tags = {}, {}
    for s in songs:
        g = genres[s["id"]]
        albums.setdefault(g, {})[album_key(s)] = f"{s.get('artist')} - {s.get('album')}"
        for t in song_tags(s) or ["(no tags)"]:
            tags.setdefault(g, Counter())[t.lower()] += 1
    lines = [f"{len(albums)} genres for {len({album_key(s) for s in songs})} albums "
             f"({len(songs)} songs):"]
    for g in sorted(albums, key=lambda g: (-len(albums[g]), g.lower())):
        lines.append(f"\n{g}: {len(albums[g])} album(s)")
        lines.append("  tags: " + ", ".join(t for t, _ in tags[g].most_common()))
        lines += [f"  - {a}" for a in sorted(albums[g].values(), key=str.lower)]
    return lines
