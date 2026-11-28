# songdock/music/: what the player shows

The prepare job (`jobs/dock_prepare.py`) runs these over the plan before writing it.
They change only the names and genres the **player** shows: the server and the
cached files keep their own tags. On a stock iPod the changes are made in its
database, with no re-copy; Rockbox players get re-tagged files. Standard library
only (no venv needed).

## dock_artists.py: one listing per artist

The server's artist field holds the whole credit, so the iPod listed every
collaboration as its own artist. `tidy()` files each song under one artist and
moves the others to the title:

1. Compilations listed in `sync.compilation_albums` (or chosen by record label,
   `label:` entries, `label_artist`) get one artist of their own.
2. Otherwise the album's artist (its first name if it has several, without any
   "feat." part).
3. On a "Various Artists" album, the first name in the song's credit.

Guests go into the title ("Song (feat. X)", `title_with_guests`). "feat.", "ft.",
"featuring" and "w/" always separate names; a comma, "&" or "/" only with evidence
that the parts are separate artists (`split_credit`; otherwise the credit stays
whole and is reported). Spellings differing only in case, punctuation or a leading
"The" are one artist (`same_artist`); `sync.artist_aliases` joins others
(`apply_aliases`, runs first); `sync.artist_names` keeps names whole.
`primary_artist = false` turns this off.

**Singles:** `is_single()` decides what a single is (its release type; untagged:
one song in several versions; else up to `singles_max_tracks` tracks).
`group_singles()` gathers an artist's singles into "<Artist> Singles" once there are
`singles_album_min` of them; `playlist_singles()` gathers a playlist's lone songs
into "<Playlist> Singles". `base_title()` strips version parts ("(radio edit)",
"- X Remix") for those checks.

## dock_genres.py: a short Genres menu

Songs carry several genre tags; the iPod showed every combination as a genre.
`assign()` gives each song one group from an ordered list (`[genres]` in the
config, else `DEFAULT_GROUPS`; the same list is in `genres.example.toml`):

- Groups are checked in order; the first with a keyword matching any of the song's
  tags wins. Keywords match whole words, ignoring case, punctuation and accents, in
  any alphabet (`normalize`).
- Rule types: plain tag words; `release:<type>` (the album's release type);
  `album:<words>`; `playlist:<words>` (a synced playlist's name); `artist:<name>`
  (beats every tag rule); `not:<words>` (keeps songs with that tag out of the
  group). A group name may be listed twice to catch a broad tag at lower priority.
- Every song of an album then gets the album's majority group.
- **No match:** the song's own tag becomes a genre only if at least 3 albums carry
  it (`MIN_TAG_ALBUMS`); junk tags ("Music", `JUNK_TAGS`) count as none. Otherwise
  the album takes its artist's genre (`borrow_artist_genres`), then genres looked
  up online (`dock_lookup`), then the genre of a playlist that's mostly one style
  (`borrow_playlist_genres`: 60% of at least 5 placed songs), else "Other".

`summary()` builds the `dock_prepare.py --genres` preview.

## dock_lookup.py: genres from outside the library

For albums nothing else places (`sync.genre_lookup`, on by default): MusicBrainz by
the song's recording ID (the recording's genres, else its release group's, else its
artist's; `musicbrainz`), then Deezer by ISRC (the album's genres; `deezer`). Only
IDs are sent. `Fetcher` keeps to MusicBrainz's one request a second and names the
program (`user_agent`). Answers are kept in the plan (`web_genres`), so each album is
asked once; empty answers are asked again after 30 days, 50 albums a run. A network
failure keeps nothing (`LookupFailed`).

`release_group_types()` also asks MusicBrainz for a release's type when the server
sends none (Aurral), for the singles check.
