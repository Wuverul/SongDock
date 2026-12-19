# Changelog

## Unreleased

- **Fewer one-song genres on the iPod.** A tag none of your genre groups matches becomes its own genre only if at least 3 albums carry it; otherwise the song takes its artist's genre, then a genre looked up online, then the genre of a playlist that's mostly one style, and only then "Other". Tags that say nothing ("Music", "Needs Organising") are ignored.
- **`playlist:` genre rules**, like `album:`: `"playlist:dnb"` files the songs of any synced playlist with "dnb" in its name under that group, for playlists of remixes still tagged as the originals. A group name can also be listed twice, to catch a broad tag (e.g. "alternative") at a lower priority.
- **Tags in other alphabets or with accents match.** "Électronique", "Электронная музыка" and artists written in kanji were ignored by every rule.
- **The built-in list files more tags:** UK garage, 2-step, bassline and darksynth under Electronic, drumstep under DnB, a cappella and Vocaloid under Pop, "Singer & Songwriter" under Folk, a bare "Alternative" under Indie Pop. EDM tagged "country pop" (Avicii) no longer lands in Country, and comedy songs tagged rock or pop no longer land in Spoken Word.
- **A shorter README** (what the dock does, what to know first, the screens, known limitations as a list); the details live in INSTALL.md, which now has the full table of which iPods work.
- **A README in every folder** describing what each file does and how it works (start with `songdock/README.md`). README and INSTALL brought up to date: the Genres menu, automatic updates (now tried for real), and the Wi-Fi power-saving file in the uninstall steps.
- **About 190 more styles in the built-in list**, each under the category it belongs to (following MusicBrainz's genre families), for tags that don't contain their category's name: phonk and crunk (Hip-Hop), jump up and halftime (DnB), hardstyle, psytrance, vaporwave and amapiano (Electronic), britpop and krautrock (Rock), mariachi and sertanejo (Latin), highlife and klezmer (World), and so on. No new categories.

- **Fix: a big sync of new songs failed with "Out of space"** on an iPod with plenty of room. Each new cover waits in a temporary file until the iPod's database is saved, and that file was in the Pi's `/tmp`, which is only about 200 MB of memory: hundreds of singles, each with its own cover, filled it. Those files now go on the SD card.
- **Fix: a full cache wore the SD card for nothing.** When the cache was full, the dock dropped its copy of a song already on the iPod to make room for a new one, then downloaded and converted that song again as soon as a little room freed up, and dropped it again for the next new song. On the developer's dock the same large lossless songs went round up to 6 times a week (about 5.6 GB of extra writes). A song dropped from the cache now stays out until a player is missing it.
- **mutagen 1.48.1** (was 1.47.0), the library that writes tags and covers into music files: bug fixes only for what the dock uses. Installed by the next update.

## 0.8.1

A server that can't return some of its music no longer freezes the dock or takes songs off the iPod.

**To update:** docks on 0.7.2 or later install this by themselves; from an older version, install it by hand as in the README ("Updating"). Your settings, cache and the record of what's on your players are kept.

- **A playlist the server can't read is kept as it was, not emptied.** Seen on Aurral after a permissions change: the library could be browsed but no music played or downloaded, and one playlist listed 30 songs while returning none. The dock held back every change for a day because of it and would then have taken the playlist's songs off the iPod. Now such a playlist keeps its last known songs, on the iPod and in the dock's cache, until it can be read again, and every other change goes ahead. `musicdock-status` names it. A whole library that seems to vanish (a server rescanning) is still held back as before.

## 0.8.0

Aurral and other Subsonic servers alongside Navidrome, On-The-Go favorites, album covers from your server, a dock that looks after its own SD card, and a lot of tidying of names, singles and genres on the iPod.

**To update:** docks on 0.7.2 or later install this by themselves; from an older version, install it by hand as in the README ("Updating"). Your settings, cache and the record of what's on your players are kept.
- **On a server other than Navidrome** (Aurral and others), add `server.type = "subsonic"` to the settings (or `ServerType=subsonic` in a DockSetup.txt). Without the line the dock assumes Navidrome, as before, and warns that the server says otherwise.
- **The first checks after updating take longer, once:** each cached song gets its album's cover from the server (a few hundred songs a check until all are done), and the dock looks up release types on MusicBrainz for singles. The next syncs swap covers and rename songs on the iPod in place; nothing is copied again for this.

**Navidrome, Aurral or another Subsonic server**
- **Say which kind in one line.** `server.type = "navidrome"` (the default, so existing settings files mean Navidrome as before) or `"subsonic"` for Aurral and other Subsonic servers; `ServerType=` in DockSetup.txt changes it. Each check compares it with what the server says it is and warns in the log and `musicdock-status` if they differ; the iPod's guide explains playlist tags to suit the server. Logs, screens and guides now say "the server" rather than "Navidrome".
- **Moving to another server keeps your iPod's songs.** Every song gets a new ID on another server; the dock follows them (by MusicBrainz recording, else names and length, allowing for a server that rounds lengths differently) instead of removing and copying everything again, and the plan follows at once, so a sync in between can't remove them.
- **Playlist tags work in a playlist's name.** `#ipod`, `#lossless` and `#singles` count in the name as in the comment (Aurral's web page can't edit comments). The tag comes off the name on the iPod, so moving it from comment to name changes nothing there.
- **Album covers from your server.** Every song shows its album's cover as chosen on the server, even when its file carries another release's art (on Aurral, one album's songs carried five different covers). A cover changed on the server reaches the iPod within about a day, swapped in place. Each cached song gets the cover once; a file that can't take one isn't retried until that album's cover changes.
- **Favorite albums are kept between checks**, and only albums that changed are read again: 765 albums took 9 minutes a check on Aurral, now 13 seconds.
- **Aurral fixes:** songs whose server ID was too long for a file name were never prepared; a song the server lists as MP3 but sends as FLAC (or the other way round) is noticed and prepared right on the next check; songs Aurral renames when it matches them to MusicBrainz keep their place on the iPod, and its play counts, instead of being copied again; WebP covers go in as JPEG; a lossless song's sample rate is read from the file when the server doesn't give it; songs with no album ID no longer stop a check.
- **A server rescanning its library can't empty the iPod.** Seen with Navidrome after its music folders changed: for a while it listed every playlist with its song count but returned no songs, and no favorites, and the dock would have taken everything off a docked iPod. Now, when a playlist says it has songs but returns none, or more than half of the planned songs vanish at once, the dock changes nothing and says so in its log and in `musicdock-status`. A rescan ends within hours; if the same answer is still there a day later, the dock takes it as a real change and carries on by itself.
- **Plays and favorites check their song exists first.** A server answers "ok" for a song it doesn't have and drops the play. Now a song that's gone is looked for by its names (a moved file); if it can't be found, its plays wait and `musicdock-status` lists them, rather than being lost.

**Favorites from the iPod**
- **On-The-Go favorites songs.** Adding a song to On-The-Go on a stock iPod (or to a playlist saved from it on the iPod) favorites it at the next sync, like rating it 4 or 5 stars: once, never removing a favorite. Turn it off with `favorite_on_the_go = false`, or `FavoriteOnTheGo=no` in DockSetup.txt.
- **On-The-Go lists keep their songs across syncs.** The iPod stores them by position in its database, so after a sync that added or removed songs they could point at other songs. The dock now moves them along with the database; a song leaves a list only when it leaves the iPod.
- **A song you rate from an Aurral Flow brings its whole album:** its album is favorited too, so the album comes to the iPod (`favorite_flow_albums`, `FavoriteFlowAlbums=`).

**Names, singles and genres on the iPod**
- **Singles are recognized properly.** A release tagged as a single (its release type, from MusicBrainz when the server sends none), or one song in several versions (a single with its remixes or instrumental), counts as a single at any length: it joins "<Artist> Singles", all its songs together. EPs, albums and remix albums stay albums. `singles_max_tracks` (`SinglesTracks=`) can also count untagged short releases of different songs.
- **"<Playlist> Singles".** A synced playlist's songs that are alone from their album gather in one album named after the playlist, instead of filling the Albums menu one song each. On for every synced playlist (`playlist_singles`, `PlaylistSingles=`), or only playlists tagged `#singles`. "<Artist> Singles" wins when both apply. `playlist_prefixes` trims a sync tool's prefix (e.g. "MixSync:") off playlist names on the iPod.
- **Two playlists with the same name** both reach the iPod; one used to overwrite the other at every sync.
- **"Prodigy" and "The Prodigy" are one artist:** a leading "The" is ignored, like case and punctuation.
- **An album credited "X feat. Y"** lists under X, with the guests in its songs' titles.
- **Compilations by record label:** `"label:Chillhop = Chillhop Releases"` in `compilation_albums` lists a label's compilations as one artist, while its single-artist albums keep theirs.
- **Albums with no genre get one from MusicBrainz or Deezer.** An album whose files carry no genre, and whose artist has no other songs to go by, used to show under "Other". Only song IDs are sent (MusicBrainz IDs and ISRCs). In the developer's library this placed about two thirds of the "Other" albums. Turn it off with `genre_lookup = false`, or `GenreLookup=no` in DockSetup.txt.
- **More genre rules:** `artist:<name>` puts an artist in a group whatever their tags say, and `not:<words>` keeps songs with such a tag out of one. Albums with no tags at all take the genre most of their artist's songs got, and a bare "lo-fi" (a sound on many records) no longer files an album under Lofi / Chill.
- Only names change on the iPod for all of these; nothing is copied again.

**Sound**
- **Loud AAC files no longer clip.** The clipping fix in 0.7.5 only lowered MP3s, so a loud AAC (.m4a) copied as is still crackled on the iPod. Each AAC is now measured once; one that would clip is converted to MP3 and lowered like the others, a small loss next to clipping. Play counts are kept when the iPod's copy is replaced.
- Songs whose tags aren't in UTF-8 no longer fail the loudness check at every run.

**The iPod**
- **Song limits by model.** The dock knows how many songs each iPod handles (about 50,000 for every classic and the bigger iPod videos, about 20,000 for the 30 GB videos), warns near the limit and stops adding just short of it. `MediaDock.txt` shows the model and says when it's only a guess; `Model=` in a DockSetup.txt corrects it.
- **6th-generation iPod classics fill only to 128 GB,** the most their firmware can use, even flash-modded with more, and say so.
- **SYNCING counts the whole iPod while it's being rebuilt** ("On iPod 1,234/7,900"); the separate RESTORING screen is gone.
- **PREPARING with a single song** shows its name, without "0/1" and an empty bar.

**A dock that looks after itself**
- **A warning when the dock's SD card shows signs of failing.** Read/write errors, filesystem errors or the card switching to read-only put "SD card failing: replace" on DOCK READY (in place of the IP address), and `musicdock-status` lists what was seen. Many cards die without warning, but this catches the ones that don't. A new card clears it by itself.
- **Backups of the dock's settings and records** to your computer: `scripts/backup_dock.sh` (one now, or `--install` for every day at noon on a Mac). A few MB each, no music; see "Backups" in INSTALL.md for restoring.
- **Wi-Fi that locks up gets a restart.** Wi-Fi power saving is now off (a known cause on the Pi's chip), and if the Wi-Fi chip stops answering for three minutes the dock restarts itself, at most once an hour and never during a sync. Seen once: the dock sat offline for half an hour until its power was cut.
- `recent_play_months` takes fractions (0.25 is about a week).
- Units that log only warnings show them again in the journal; an update about to install says "installing soon".

**Changed**
- **Making room on a full player (`make_room`) is marked experimental:** it's off by default and hasn't been tried on a real full iPod.
- Rockbox and other music players are provided as is: kept working, but not tested on real players.

**Tested**
- On an iPod classic 7th generation (flash-modded, about 460 GB) with Aurral: the move from Navidrome (6,967 songs followed, no re-copy), syncs adding and removing songs, plays reaching Aurral, On-The-Go read across syncs, album covers swapped in place, Singles albums and genres, the server type check.
- Not yet tried on hardware: unplugging an iPod mid-write (mid-copy, mid-swap) or cutting the dock's power mid-sync; a favorite sent to Aurral; a saved On-The-Go list; the SD card warning on a failing card; the rescan guard on a real rescan; `make_room`.

## 0.7.6

Survives a Navidrome update, and uses a current pygpod.

**To update:** docks on 0.7.2 or later install this by themselves; from an older version, install it by hand as in the README ("Updating"). Your settings, cache and the record of what's on your players are kept.

- **A Navidrome update no longer makes the dock start over.** An update can re-index the library and give every song a new ID. The dock then saw all your songs leave and arrive again: it re-downloaded and converted everything, and its next sync would have removed every song from a docked iPod and copied it back, losing the iPod's play counts. Now it recognizes each song under its new ID (by MusicBrainz recording, otherwise by artist, title, album, track and length) and keeps its converted file, its place on your iPods, their play counts and any plays waiting to be sent. Nothing is downloaded or copied again; the next sync only updates the ID stored on each iPod track.
- **pygpod 0.2.3** (was 0.0.6), the library the dock uses for new tracks and album art on stock iPods. New songs get gapless playback data, "date added" on the iPod is right (it was hours off), and album-art saves can't be left half-written. The installer updates it.
- **Two albums whose names differ only in case** ("Home" by Blackmill, "HOME" by SIAMÉS) played as one album on the iPod, whatever their album artists. They now show with their artist added: "Home (Blackmill)", "HOME (SIAMÉS)". Other albums keep their names.
- Tried on an iPod classic; pygpod 0.2.3 hasn't been on an iPod nano yet.

## 0.7.5

Loud songs no longer clip.

**To update:** docks on 0.7.2 or later install this by themselves; from an older version, install it by hand as in the README ("Updating"). Your settings, cache and the record of what's on your players are kept.

- **Loud songs played with crackle and distortion.** Converting a loud master to MP3 pushes its peaks past the highest level a player can output, and the iPod clips them. In the developer's library 84% of converted songs did. Now every MP3 the dock holds is measured once and lowered just enough that it doesn't clip. A whole album is lowered by the same amount, its loudest song's, so its quiet and loud parts keep their balance. Albums that don't clip are left as they are.
- **No quality is lost.** Lowering uses mp3gain, which changes each MP3's stored gain instead of re-encoding it, in exact steps of 1.5 dB. Lowered songs play a little quieter, usually 1.5 to 4.5 dB.
- **What to expect after updating:** the first check measures every MP3 in the dock's cache (about 3 seconds a song on a Pi Zero 2 W, several hours for a big library on a Pi Zero W), then lowers the albums that need it. Your iPod then receives the lowered files once, at its next syncs: probably most of its music, at the usual copying speed. Play counts and ratings are kept. DOCK READY shows them as format changes until then.
- The installer adds the `mp3gain` package (from Debian, for every Pi).
- Not affected: ALAC songs (they can't clip) and AAC files.

## 0.7.4

Albums that stay whole, a dock that recovers from an unplugged iPod, and code that only root can change.

**To update:** docks on 0.7.2 or later install this by themselves; from an older version, install it by hand as in the README ("Updating"). Your settings, cache and the record of what's on your players are kept.
- **The dock's code moves to `/opt/songdock`, owned by root.** The installer does this by itself. Afterwards you can delete `~/musicdock/venv`; keep `~/musicdock/cache`. A dock updating itself from 0.7.3 makes the same move, which hasn't been tried on hardware yet: if an update leaves the dock not working, install by hand as in the README.
- **Your Albums menu changes at the next sync:** albums are grouped by album artist, so albums that showed as several now show once. Nothing is copied again.
- **A single you selected that your library also has on an album or EP moves under that album.** That song is copied again, and its play count on the iPod starts over; plays already sent stay in Navidrome.

**Whole albums**
- An album always shows as one album on the iPod, however its songs are credited: the dock now sets each song's album artist and groups albums by it. Albums with guests on some tracks, compilations ("Various Artists") and "<Artist> Singles" stay whole, and two albums with the same name by different artists ("Home" and "HOME") no longer show as many copies. The Artists menu still lists each song under its own artist.
- A song selected as a single that your library also has on an album or EP goes on the player under that album, even if the album isn't selected. It never moves to a compilation, soundtrack or live album.

**Unplugged iPods and server hiccups**
- A player unplugged mid-sync is repaired by the dock the next time it's docked, after its plays are read. It used to fail every sync until repaired on a computer (verified on an iPod nano pulled mid-copy: repaired in seconds, the songs already copied kept). Basic players formatted exFAT aren't repaired yet.
- A brief server or network failure can no longer change your music. Looking up an album used to carry on after a failure, which could swap songs to another album's copy and back at the next check. Now the check stops with nothing changed and tries again later.
- Brief outages are retried a few times before a check gives up. Plays and favorites are never sent twice this way.

**Full players**
- Adding a lot of music no longer makes a well-filled iPod show RESTORING. That screen is now only for a new or wiped iPod, and a full one ends it.
- A full player shows "Player full: n waiting" on DOCK READY. The dock no longer re-plugs a docked one for songs it can't take, or swaps cached songs for ones no player has room for.

**Security**
- The dock's services run as root, and their code used to sit in your home folder, so anyone who got your login could edit it and become root without your sudo password. The code and its Python environment now live in `/opt/songdock`, owned by root, and the installer copies itself there.

**Tested**
- Verified on an iPod classic 7th generation (flash-modded, about 460 GB): a first fill of about 4,000 songs over several syncs with a cache smaller than the music, plays reaching Navidrome, lossless songs, album art, menus and Singles albums.
- Verified on an iPod nano 4th generation: a full rebuild of a wiped iPod, PLAYER FULL, and recovery from being unplugged mid-copy. Not yet tried on hardware: a dock updating itself across the move to `/opt`, plays waiting while Navidrome is down, safe hours stopping a running sync, and `make_room`.

## 0.7.3

Singles in one place, ratings that become favorites, and a tidier project.

**To update:** docks on 0.7.2 install this by themselves. From an older version, install it by hand as in the README ("Updating"). Your settings, cache and the record of what's on your players are kept.
- **Your Albums menu may change at the next sync:** an artist with 4 or more one-track albums now gets them as one album. To keep them separate, set `singles_album_min = 0`, or `SinglesAlbum=0` in `DockSetup.txt`.
- **Songs rated 4 or 5 stars on a stock iPod get favorited in Navidrome,** including ones rated before this update. To turn this off, set `favorite_rating = 0`, or `FavoriteRating=0` in `DockSetup.txt`.

**Singles in one place**
- An artist with 4 or more one-track albums gets them as "<Artist> Singles", with each song keeping its own album art. A song kept from a longer album doesn't count.
- Only the names on the player change, with nothing copied again and nothing changed in Navidrome. `singles_album_min` sets how many it takes. Rockbox players keep each song in its own folder, so its cover still matches.

**Ratings become favorites**
- A song newly rated 4 or 5 stars on a stock iPod gets favorited in Navidrome at the next sync, once. `favorite_rating` sets the stars.
- It only ever adds a favorite. A low rating can't remove one, and a favorite you remove in Navidrome stays removed unless the rating drops below that level and rises again.
- Songs already favorited, directly or through their album, get nothing sent. If the server is down, favorites wait in a queue on the dock.
- On Rockbox, add songs to the `Keep` playlist the dock makes in `Playlists`; the same rules apply.

**Safe hours**
- SAFE HOURS now shows whenever a player is connected during the window, within a few minutes of it opening or closing. Before, it only appeared if a sync tried to start.
- Rockbox and basic players now stop copying when the window opens, and a swap no longer leaves a song missing if it stops early. The dock can only reconnect iPods, so other players show "replug after 10:00 AM" and need plugging in again to get the rest.

**Other**
- `ArtistNames=` in `DockSetup.txt` keeps a name with a comma, `&` or `/` from being split, with no SSH needed.
- Each sync logs which songs are rated on the iPod.
- The code moved into folders, described in the README. Tools are now in `scripts/`, e.g. `scripts/deploy.sh`.

**Known limits**
- Verified on an iPod nano 4G: ratings reaching the dock, favoriting, and SAFE HOURS with a docked iPod. Not yet tried on hardware: "<Artist> Singles" on the player, `Keep.m3u8` on a real Rockbox player, Rockbox and basic players stopping for safe hours, and any real automatic update, this one included.

## 0.7.2

Full players can make room for new songs if you choose, SongDock updates itself, and lossless swaps are safer.

**To update:** install this one by hand, as in the README ("Updating"); after that, updates install themselves. Your settings, cache and the record of what's on your players are kept.
- **Updates now install by themselves.** To only be told about them, set `auto_update = false`, or `AutoUpdate=no` in `DockSetup.txt`.
- **A new PLAYER FULL screen** appears when new songs don't fit. Nothing is removed unless you turn on `make_room`.

**Making room on a full player (off unless you turn it on)**
- Set `make_room = true` in `[sync]`, or `MakeRoom=yes` in `DockSetup.txt`. When new songs don't fit, the oldest songs go, and only as many as it takes. A song's date is the newest of its last play, when it reached the player, and when a playlist holding it changed. Favorites go by plays like everything else.
- `recent_play_months` (default 3, `RecentPlayMonths=`) sets how far back songs are safe. If that doesn't free enough room, the screen shows PLAYER FULL.
- A removed song stays in your playlists on the server. It returns when there's free room, or as a new song if its date becomes recent, with the iPod's counts restored.

**The dock's cache**
- When the cache is full, songs not played within `recent_play_months` lose their cached copy first. Only that copy goes; they stay on the player. This is on for everyone.
- A full player no longer stops the cache making room for another player's songs.

**Automatic updates**
- The dock checks GitHub once a day. A newer release shows on DOCK READY for 4 hours with its install time, then installs once no player is connected and no sync or prepare run is going. A player left docked holds it back and is never written to.
- Only releases signed with the project's key install. If an install fails, the old version goes back and `musicdock-status` reports it.

**Lossless**
- A format swap can't lose the iPod's counts if a sync is interrupted or safe hours begin. The old song stays until a single save replaces it with the new one and its counts.
- A swap that doesn't fit keeps the old format instead of losing the song, and DOCK READY shows "No room to convert 7". Swaps never push other songs off.
- Hi-res ALAC files on the server become 16-bit on a stock iPod dock, tagged or not.
- Size notes count lossless songs at their real size, and warn when the plan is more than the player holds.

**Other**
- `musicdock-status --share` prints a report for bug reports and for friends helping out, without your server, sign-in, Wi-Fi, player, playlist or song names. It sends nothing.
- A basic music player on a Rockbox-only dock now gets MP3 instead of Ogg, Opus or FLAC, and so does every other player on that dock.
- The README has an Updating section.

**Known limits**
- A basic player's first sync on a Rockbox-only dock can still get Ogg or FLAC; the next sync replaces them.
- On Rockbox and basic players, an interrupted swap can leave a song missing until the next sync.
- Verified on an iPod nano 4G: playback and counts after lossless swaps, the artist rules and Chillhop-style compilations. Not yet tried on hardware: automatic updates, `make_room` and PLAYER FULL, a swap interrupted by unplugging or safe hours, a real full cache, and a basic player sharing a dock with a Rockbox player.

## 0.7.1

Lossless songs by playlist, and one artist listing per artist.

**To update:** copy the new package over and run the installer again, as in INSTALL.md ("Updating"). Your settings, cache and the record of what's on your players are kept.
- **Your Artists menu will change at the next sync.** This is on by default and only changes names on the player, with nothing re-copied. To keep the old names, set `primary_artist = false` in `[sync]`.
- **Lossless does nothing until you tag a playlist** with `#lossless`.

**Lossless for chosen songs**
- Add `#lossless` to a playlist's comment in Navidrome and its songs sync as ALAC (FLAC on a Rockbox-only dock), if the server's copy is lossless. The new file replaces the MP3, so a song is never on the player twice. Remove the tag and the MP3 comes back. Set `lossless_tag`, or `LosslessTag=` in `DockSetup.txt`, to change the tag or turn it off.
- Lossy sources are never "upgraded": MP3 and AAC stay as they are, and Ogg/Opus becomes MP3, including on a dock set to `convert_to = "alac"`.
- ALAC is always 16-bit, 48 kHz at most, because stock iPods are believed not to play more. 16-bit sources stay bit-exact. Existing ALAC files are converted again once.
- Plays are read and queued before a file is swapped, and the iPod keeps the song's play count, skips, rating and last played.
- The tag needs an iPod in the dock's list (a Rockbox player on a Rockbox-only dock with `flac = false`), so a dock serving only basic MP3 players gets plain MP3.
- DOCK READY shows "Lossless pending: 109 songs" or "Format changes: 4 songs", and a docked iPod re-syncs for them.

**One listing per artist**
- A song lists under its album's artist, or on a Various Artists album under the first name in its credit. Anyone else moves to the title: "Doin' It Right (feat. Panda Bear)". On a real library of 1,455 songs, 557 listings became 217.
- A comma, `&` or `/` separates names only with evidence, so "Above & Beyond" stays whole: Navidrome lists the names separately, or one appears alone in your library. Credits left whole are listed in `MediaDock.txt` and `musicdock-status`, and `artist_names` protects a name.
- Spellings differing only in case or punctuation merge ("leavv" and "Leavv").
- **`compilation_albums`** lists chosen compilations as one artist, e.g. `"Now That's What I Call Music"`, or `"Monthly Mix = My Mixes"` to name it. Also `CompilationAlbums=` in `DockSetup.txt`.

**Known limits**
- A dock serving both an iPod and a basic MP3 player has one cache, so the basic player gets the ALAC files too and may not play them.
- A hi-res ALAC file on the server is copied as it is, so it could reach an iPod that can't play it.
- Songs in a listed compilation can't be browsed by their real artists on the player.
- Verified on an iPod nano 4G: ALAC playback including a 24-bit/96 kHz source, album art, playlists, and 187 plays sent during a swap. Not yet tried on hardware: ALAC on an iPod Classic, `CompilationAlbums=` in `DockSetup.txt`, and a docked iPod re-syncing by itself for format swaps.

## 0.7.0

Getting ready for big iPods (e.g. a 512 GB Classic with 40,000 songs), plus
safe hours and a few new screens.

**If you're updating** (INSTALL.md, "Updating"): run the installer again; it
adds the Wi-Fi check. Safe hours are on from 7 to 10 AM unless you set
`safe_hours` (e.g. `"off"`). A config from 0.6.0 says `sync_batch_size = 25`;
change it to `"auto"` for the new batch sizes. Not yet tried on hardware:
plays read through the new database code, safe hours on a real dock, the
RESTORING screen (needs a new or wiped iPod) and an actual Wi-Fi switch-back.

- **The iPod's database is no longer loaded whole.** The dock keeps an index
  of it and saves by streaming the old file into a new one, so memory stays
  low however many songs the iPod has (40,000 songs: under 120 MB, where
  the old way needed about 1.3 GB). Saves go to a temporary file on the
  iPod and are then swapped in, so a cut-off save can't leave a broken
  database.
- **One save per sync** (or one an hour during a long one), instead of one
  every 25 songs. Songs copied before a crash or power cut are picked up by
  the next sync instead of being copied again.
- **One sync per batch of new music.** While new music converts, the docked
  iPod stays connected and takes each part as it's ready, instead of being
  reconnected and synced again for every 25 songs.
- **`sync_batch_size = "auto"`** (new default): a twentieth of the run per
  hand-over, 25 to 500 songs. A number still sets it; 0 still turns it off.
- **Back to the preferred Wi-Fi by itself.** When the network set with
  `wifi.txt` drops out for a moment, the dock joins the old one as a
  fallback - and used to stay there. It now checks every 5 minutes and goes
  back once the preferred network is in range (never during a sync; if that
  fails, it returns to the fallback and waits 30 minutes). Run the installer
  again to add it.
- **Safe hours, on by default from 7 to 10 AM:** no syncs in that daily
  window, so you can grab the iPod in the morning. A sync running when it
  opens finishes early; a docked iPod syncs once it's over. Change it with
  `safe_hours = "06:30-08:00"` (or `SafeHours=` in `DockSetup.txt`), or turn
  it off with `"off"`.
- **RESTORING screen** for a new or wiped iPod, which fills over several
  syncs: one count across all of them and the time left, instead of each
  round counting on its own. Not yet tried on a real new iPod.
- **Player icon on SYNCING and PREPARE & SYNC:** a click-wheel player
  (stock iPod), music notes (Rockbox) or a USB plug (other players) in the
  top bar's corner shows which kind of player is syncing (from the second
  screen on, once the player is mounted).
- **SYNCING no longer shows a stage number** ("5/6"): stages went past
  between redraws, so the numbers skipped. The line below says what it's
  doing, and the bar still shows progress (e.g. songs copied).
- **Size notes** in `musicdock-status`, the sync log and the iPod's
  `MediaDock.txt`: a large library from 20,000 songs (syncs may be slower)
  and 30,000 (slowdowns or crashes may occur); close to the limit from
  45,000.
- **At most 47,000 songs on a stock iPod.** They're reported to fail at
  about 50,000, so the dock stops adding songs at 47,000 (removals and
  plays carry on as usual).
- **ALAC suggestion** for a stock iPod with more than 250 GB that still gets
  MP3, when the music would still fit as ALAC (lossless, about 3x the size;
  it converts much faster but takes about 3x as long to copy).
- **A song too big for the dock's cache is skipped** (more than half the room
  it can ever have: `max_cache_gb`, or what keeping the SD card under 80%
  full leaves). Before, such a song - on a very small SD card, or a long mix
  in FLAC - stopped every run, so nothing after it ever arrived.
- **An album cover too big to decode in the Pi's memory** (e.g. a huge PNG)
  is removed from the song instead, and Navidrome's 600 px cover is used.
  Songs themselves are streamed through the dock, so their size never
  matters for memory.

## 0.6.0

More kinds of players, and a dock that tells you when its USB port has
stopped working. Run the installer again to update (INSTALL.md,
"Updating"): it adds the new USB check.

- **Other music players:** any USB player with a `MediaDock.txt` in its top
  folder gets music copied into a `MediaDock` folder, tagged playlists'
  songs included (no playlists on the player). No plays are read; SAFE TO
  REMOVE says "No play count - unsupported". Tried with a USB flash drive
  standing in for a player.
- **Rockbox players** ran on real hardware for the first time, a USB flash
  drive with a `.rockbox` folder: 1,454 songs, covers and 7 playlists, all
  correct. Reading plays from a real Rockbox player is still untested.
- Messages say "player" rather than "iPod" for Rockbox and other players.
- **USB NOT WORKING screen.** When a device failed to connect (e.g. a
  loose plug), the dock's USB port could stay dead - nothing plugged in
  afterwards was noticed until a restart - while the screen still said
  DOCK READY. The dock now spots this in the kernel log and asks for a
  restart. It doesn't try to revive the port itself: resetting the USB
  controller crashed the Pi's kernel when tried.
- **`flac = false`** (`[device]`, or `FLAC=no` in `DockSetup.txt`): with
  stock-iPod compatibility off, FLAC is still converted (to `convert_to`)
  for players that can't play it; other formats are copied as they are.

## 0.5.1

- **Fix: the dock stopped checking for new music after a restart.** The
  check-interval setting's timer override also removed the "1 minute
  after boot" check, so after a reboot the first check never ran and
  nothing started the next ones. Running the installer again (as when
  updating) repairs an existing dock.

## 0.5.0 - first release

The first packaged version of SongDock. Used daily with an iPod nano 4th
generation on a Pi Zero W and a Pi Zero 2 W; see "Known limitations" in the
README for what hasn't been tried on real hardware yet.

**Syncing**
- Logs plays from the iPod to Navidrome; plays wait on the dock if the
  server is offline and are never lost.
- Copies starred songs and albums and `#ipod`-tagged playlists, converted
  to MP3 (LAME V0) with album art, and removes songs that leave them.
- Recreates Favorites and each tagged playlist on the iPod, with albums in
  disc/track order, one copy per recording, and a short list of genres.
- An iPod left docked syncs again by itself when new music is ready.
- On a multi-core Pi (e.g. Zero 2 W), new music is copied to a docked iPod
  in batches of 25 while the rest is still converting, so a big batch of
  new music is on the iPod minutes after the last song converts.
- Album art is stored once per album on the iPod instead of once per song
  (on the Nano: 451 MB -> 39 MB). Restart the iPod once after the first
  sync converts its existing art.
- iPods bigger than the dock's storage fill over several syncs.
- Supports the iPod classic, video and nano 1st-4th generation (only the
  nano 4G tested), and Rockbox players, including non-iPod ones in theory
  (untested on hardware); a Rockbox-only dock can copy FLAC as-is.

**Setting up and changing the dock from the iPod**
- `MediaDock.txt` opts an iPod in; after each sync it lists the iPods the
  dock knows.
- `MediaDock README.txt` on the iPod explains every file and setting.
- `wifi.txt` moves the dock to another Wi-Fi network.
- `DockSetup.txt` retires old iPods, changes the playlist tag, turns
  starred songs on or off, changes the server and sign-in, and switches
  stock-iPod compatibility (with a failsafe while a stock iPod still syncs).

**The dock**
- E-ink screen with sync status, progress and what the next sync will do;
  PREPARE & SYNC shows conversion and copying together for a whole run.
  Light or dark (`[display] theme`).
- How often it checks Navidrome is adjustable (`check_interval_minutes`,
  default 5); saving the setting is enough.
- `musicdock-status` report; `musicdock-players` to list or retire iPods.
- Several server addresses (e.g. home and away), tried in order.
- Fixes Wi-Fi on WPA2/WPA3 networks with Raspberry Pi OS's 6.18 kernels.

**Reliability**
- A sync's memory peaks around 100 MB on a 1,700-track iPod (it used to
  run a 512 MB Pi out of memory): album-art clean-up after removals now
  works one image at a time, and only when worthwhile.
- Album-art files and their index are swapped in together and kept
  recoverable until a sync succeeds, so a failed sync or a power cut can't
  leave covers mismatched.
- After a lost record or a move to a new Pi, the dock re-adopts its own
  tracks and playlists from the iPod instead of treating them as yours.
- A fresh install never empties the iPod before the first music plan
  exists.
