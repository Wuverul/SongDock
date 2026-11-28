# SongDock

A Raspberry Pi dock that keeps a stock-firmware iPod, a Rockbox player or a
simple music-folder player in sync with your own music server ([Navidrome](https://www.navidrome.org/),
[Aurral](https://aurral.org/) or another Subsonic server). Plug the iPod in, and
the dock:

1. **Logs what you played** on the iPod to your account on the server (play counts
   and "last played"). If the server is offline, plays wait on the dock and are
   sent later. Nothing is lost.
2. **Copies new music** from your **Favorites** on the server and/or from any playlist
   you tag with `#ipod`, converted for the iPod (MP3), with album art.
3. **Removes music** that has left those lists.
4. **Keeps your playlists** on the iPod (Favorites plus each tagged playlist).
5. **Favorites songs you rate** 4 or 5 stars on the iPod.
6. **Charges the iPod**, and shows on its e-ink screen when it's safe to unplug.

Between docks it quietly checks the server every 5 minutes (adjustable) and prepares new
music in the background, so syncs are quick.

**To set one up, follow [INSTALL.md](INSTALL.md).**

---

## Before you start: read these

- **Which iPods work.** It depends on the firmware. On Apple's own
  (stock) firmware, the dock writes the iPod's music database, which newer
  iPods sign in ways the dock can't reproduce. With
  [Rockbox](https://www.rockbox.org/) installed, the dock just copies files,
  but Rockbox itself only runs on some iPods. So Rockbox adds the older
  iPods, but doesn't help the newer nanos.

  | iPod | Stock firmware | Rockbox |
  |---|---|---|
  | iPod nano 4th generation | **Tested** | Rockbox Unsupported |
  | iPod nano 3rd generation | Should work; not tested | Rockbox Unsupported |
  | iPod classic 7th generation (2009) | **Tested** (a 160 GB model with a flash-storage mod) | Should work; not tested |
  | iPod classic 6th/6.5th generation (2007-2008) | Should work; not tested | Should work; not tested |
  | iPod video (5th/5.5th generation) | Should work; not tested | Should work; not tested |
  | iPod nano 1st/2nd generation | Should work; not tested | Should work; not tested |
  | iPod photo/color, iPod 4th generation, iPod mini | Not supported | Should work; not tested |
  | iPod 1st-3rd generation (2001-2003) | Not supported | N/A |
  | iPod nano 5th generation and later, iPod shuffle, iPod touch | Not supported | Rockbox Unsupported |

  Rockbox itself decides which iPods it runs on, and its list changes over
  time: check [Rockbox's device status page](https://www.rockbox.org/wiki/TargetStatus)
  for the current, accurate list.

  **Other Rockbox players** (not iPods) should work too, in theory: the
  dock treats any player with a `.rockbox` folder and a `MediaDock.txt` the
  same way. Your mileage may vary: no non-iPod player has been tried, and a
  player that also has a memory card syncs only the drive with Rockbox on
  it. Leaving one docked won't make it sync again by itself when new music
  arrives (that only works for iPods); unplug and replug it.

  **Other music players** (neither an iPod nor Rockbox: cheap MP3 players,
  and players like the SnowSky that just play a folder of music) get the
  basics: a `MediaDock.txt` in the player's top folder opts it in, and the
  dock copies music into a `MediaDock` folder and removes songs that left
  your lists. Songs from tagged playlists are copied too, but into the
  music library only: there are no playlists on the player. These players
  don't keep a play history the dock can read, so **no plays reach
  the server**; SAFE TO REMOVE says "No play count - unsupported". Like
  Rockbox players, they need an unplug and replug to sync new music. Tried
  so far with a USB flash drive standing in for one, not with a real
  player.

  **Rockbox and other music players are provided as is.** Stock-firmware
  iPods are what SongDock is built and tested for. Support for the others
  is kept simple (mostly copying music into a folder) and kept working,
  and bug reports are welcome, but it isn't tested on real players and
  may not get new features.

  On stock firmware, an unsupported iPod gets **SYNC FAILED** with its
  model name, before anything on it is changed. Rockbox support has been
  tried with a USB flash drive set up like a Rockbox player, but not yet
  with a real one (see "Known limitations").

  **How the two differ in the dock:**

  | | Stock firmware | Rockbox | Other music players |
  |---|---|---|---|
  | How the dock spots it | Apple's firmware folders | its `.rockbox` folder | neither, but a `MediaDock.txt` |
  | Where music goes | the iPod's own music database | files in a `MediaDock` folder (artist/album), with `cover.jpg` art; your other files are left alone | the same as Rockbox |
  | Playlists | in the iPod's database | `.m3u8` files in `Playlists` | none (their songs go in the library) |
  | Plays sent to the server | a play count and the last play's time (earlier plays get estimated times) | every play with its exact time; skips don't count (turn on Rockbox's Last.fm log) | none |
  | Music formats | MP3 (default), ALAC or AAC | the same by default; FLAC, Ogg and Opus as-is on a Rockbox-only dock (below) | MP3 on a Rockbox-only dock: while one of these is in the dock's player list, everything but MP3 and M4A is converted (for every player there, Rockbox too) |
  | Favoriting songs from the player | rate 4 or 5 stars | add to the `Keep` playlist | not available |
  | Browsing by artist/album | built in | turn on Rockbox's database auto-update | up to the player (most read the tags) |
  | Formatting | FAT32 ("Windows format") | FAT32 as well | FAT32 or exFAT, as the player came |

  See "Rockbox players" in INSTALL.md for setting one up.

  **Music format for Rockbox:** by default a Rockbox player gets the same
  files as stock iPods (FLAC converted to MP3, or ALAC if you choose it), so
  one dock serves both kinds. If the dock only serves Rockbox players, you
  can turn stock-iPod compatibility off (`type = "rockbox"` in the
  settings): music is then copied **as it is on the server, FLAC
  included**, lossless and with no conversion. FLAC takes about 2-3 times
  the space on the dock's SD card and the player, and a dock set this way
  doesn't sync music to stock iPods, which can't play FLAC (their plays are
  still read). This can also be switched from a `DockSetup.txt` on a docked
  player (`StockCompatible=no` / `yes`); switching it off is refused while
  any stock iPod still syncs, and a stock iPod can always switch it back on.

  Some players can't play FLAC (many cheap MP3 players). With stock
  compatibility off, `flac = false` in the settings (or `FLAC=no` in a
  `DockSetup.txt`) still converts FLAC, to the same format as for stock
  iPods, while other formats are copied as they are. Once a basic music
  player has synced, the dock also converts Ogg, Opus and FLAC by itself,
  for every player on it, since it keeps one copy of each song. Forgetting
  that player puts the original formats back.

- **The iPod must be formatted FAT32 ("Windows format").** An iPod restored
  with Finder/iTunes on a **Mac** is usually formatted for Mac (HFS+), which the
  dock can't write to. Restore it once with iTunes on a **Windows** PC. See
  INSTALL.md, step 1.

- **The dock fills the iPod with *your* music and logs its plays to *your*
  account.** It only touches iPods that opted in with a `MediaDock.txt` file
  (see INSTALL.md). Don't add that file to someone else's iPod unless that's
  what you both want.

- **Music added any other way may be ignored.** Songs the dock didn't add are
  left alone, but don't sync the iPod with Finder/iTunes after setting up the
  dock: that replaces the whole iPod database, including the dock's music.

- **The dock keeps a copy of the songs it syncs** (about 2 MB per minute of
  music); a 64 GB card holds roughly 35-40 GB. A bigger iPod fills over
  several syncs: once the card is full, the dock drops its copies of songs
  already on the iPod to make room for the rest, those not played lately first.
  They stay on the iPod. (Tried with an iPod classic and a cache smaller
  than the music: about 4,000 songs went over in rounds of syncs, finishing
  the same day.) A single
  song bigger than half the room the dock has for music (on a very small
  card, or a long mix in FLAC) is skipped rather than holding up the rest.

## What else it does

Everything here changes only what's on the player, unless it says otherwise.

- **Lossless for chosen songs:** add `#lossless` to a playlist's name or comment
  on the server and its songs sync as ALAC (FLAC on a Rockbox-only dock) if the
  server's copy is lossless, replacing the MP3. ALAC takes about 3 times the
  space. Lossy files are never "upgraded", and hi-res files become 16-bit for stock
  iPods. If a song's new format doesn't fit, it keeps the old one, and an interrupted
  swap can't lose the iPod's play count or rating.
- **One listing per artist:** a song lists under its album's artist, or on a
  Various Artists album the first name in its credit, with anyone else moved to
  the title as "(feat. X)". A name split by mistake can be kept whole with
  `artist_names`, or `ArtistNames=` in a `DockSetup.txt`. `compilation_albums`
  lists chosen compilations as one artist. One artist spelled two ways (e.g. also in
  another script) lists once with `artist_aliases`, or `ArtistAliases=` in a
  `DockSetup.txt`. `primary_artist = false` turns the rest off.
- **Singles in one place:** an artist with 4 or more singles gets them as one album,
  "<Artist> Singles", each song keeping its own art. A single is a release tagged as
  one (its MusicBrainz release type), or, untagged, one song in several versions (a
  single with its remixes or instrumental). EPs, albums and remix albums stay albums,
  and songs kept from a longer album don't count. `singles_album_min` (or
  `SinglesAlbum=` in a `DockSetup.txt`) sets how many singles it takes, 0 turns it
  off; `singles_max_tracks` (or `SinglesTracks=`) also counts untagged releases of
  different songs up to that many tracks (default 1).
- **A short Genres menu:** songs carry several genre tags, and the iPod would list every
  combination. Instead each song goes in one group from a list (Electronic, Hip-Hop,
  Soundtracks...: 26 groups, with over 300 styles filed under them), and a
  whole album in one. Tags only one or two albums carry don't become genres of their own:
  such albums take their artist's genre, one looked up on MusicBrainz or Deezer, or that of
  a playlist that's mostly one style. To make your own list (new groups, rules by artist,
  album or playlist name), see [`genres.example.toml`](genres.example.toml).
- **Ratings become favorites (this one does change the server):** rate a song 4 or 5
  stars on a stock iPod and the next sync favorites it, once, so it stays on the iPod
  after leaving its playlists. It only ever adds a favorite: lowering a rating changes
  nothing, and a favorite you remove stays removed. `favorite_rating` (or
  `FavoriteRating=` in a `DockSetup.txt`) sets the stars; 0 turns it off. Adding a
  song to On-The-Go (or a playlist saved from it on the iPod) does the same, and
  On-The-Go stays as you left it across syncs; `favorite_on_the_go = false` (or
  `FavoriteOnTheGo=no`) turns that off. On Rockbox,
  add songs to the `Keep` playlist the dock makes in `Playlists` instead.
- **Looks after itself:** DOCK READY says "SD card failing: replace" if the Pi's SD card
  shows read/write or filesystem errors, and `scripts/backup_dock.sh` keeps daily copies
  of the dock's settings and records on your computer (INSTALL.md, "Backups").
- **Safe hours:** no syncs from 7 to 10 AM by default, so the iPod is free for a morning
  commute. A sync running when the window opens stops early, leaving nothing missing,
  and a docked iPod syncs afterwards. Other players need plugging in again. Set
  `safe_hours`, or `"off"`.
- **No clipping:** loud masters made into MP3 decode above full scale, which a player clips
  into distortion. Every MP3 is measured, and lowered just enough not to clip, in 1.5 dB
  steps that don't re-encode it (mp3gain). A whole album goes down by the same amount, its
  loudest song's, so quiet and loud moments keep their balance. Albums that don't clip
  are left as they are. ALAC and songs copied as-is (FLAC on Rockbox, AAC) aren't changed.
- **When a player fills up:** new songs wait, and the screen shows PLAYER FULL. Nothing
  is removed unless you set `make_room = true` (experimental, off by default: not yet
  tried on a real full iPod). Then the oldest songs
  make way, only as many as needed, oldest by last play, arrival on the player, or a
  change to a playlist holding them. Nothing newer than `recent_play_months` (default 3)
  goes. Removed songs come back, with their iPod counts, when there's room, or as soon
  as you play them in the server's own apps (web or desktop). `MediaDock.txt` on the iPod lists
  what was taken off. Whole
  albums go and come back together, dated by their newest song
  (`make_room_albums = false` for song by song).

## Which Raspberry Pi

Both the **Pi Zero W** (first generation) and the **Pi Zero 2 W** run the
dock. Both have 512 MB of memory and 2.4 GHz-only Wi-Fi, and the dock works
out how many songs to convert at once each time it runs.

Measured on the real hardware (FLAC music converted to MP3 V0), each on the
operating system it was tested with:

| | Pi Zero W - 32-bit OS | Pi Zero 2 W - 64-bit OS |
|---|---|---|
| Processor | 1 core | 4 cores |
| Songs converted at once | 1 | 3 (one core is left free for syncing) |
| Time to convert music | a little under 1 minute per minute of music | **3.7 seconds per minute of music** (16 minutes of music per minute) |
| Preparing a first batch of ~900 songs (~2,600 minutes of music) | about 1.5-2 days | **about 3 hours** |
| A weekly handful of new songs (~30) | about 1.5 hours | 5-10 minutes |
| Copying to an iPod nano 4G | ~11 s per song (~1.3-1.5 MB/s; about half of it is the Pi updating the iPod's database and album art) | **~2.5-2.8 s per song, ~2.2-3 MB/s** (e.g. 902 songs, 5.4 GB, in 41 minutes) |
| When copying happens | **after** all the music is converted, so it adds its own time (one core can't do both) | **during** conversion, in batches of finished songs (`sync_batch_size`, 25-500 a batch), so it isn't extra time: in a 73-song test the iPod was complete 1¼ minutes after the last song converted* |
| Temperature while converting | no throttling seen | ~50 °C with a small heatsink, never throttled |

**Which to get:** the **Pi Zero 2 W** is about 16 times faster at preparing
music, which matters for the first fill of an iPod, for big libraries, and
after changing the music format (everything is converted again). Day to
day - a few new songs a week - a Pi Zero W keeps up fine; songs that are
already MP3 or AAC on the server need no conversion on either.

\* Verified on a Pi Zero 2 W with an iPod nano 4G: three batch syncs ran
alongside three conversions with memory to spare. (An earlier version ran
the Pi out of memory, until the iPod's album art was stored once per album
and the sync's memory use was cut.) Most of the Zero W's 11 seconds per
song was the processor (updating the iPod's database and album art), not
the USB link.

For a very large library (200 GB of FLAC): the Pi Zero 2 W converts it in
about a day and a half and copies it (about a day at ~2.2 MB/s) at the same
time, batch by batch, so the whole fill takes about a day and a half. On a
Zero W: about 20 days of conversion, then ~40 hours of copying.

**Have a Pwnagotchi you no longer use?** It's usually the same hardware:
a Pi Zero W or Zero 2 W with a Waveshare 2.13" e-Paper HAT, so it can
become a SongDock. Check the version printed on the back of the screen:
**V4** is the tested one; **V3** and **V2** work too (set `display.model`;
untested on real screens so far), and a V2 does a full refresh - a brief
flash - on every update.

**32-bit or 64-bit Raspberry Pi OS:**
- The **Pi Zero W can only run the 32-bit** version (its processor has no
  64-bit mode). The Pi Zero 2 W runs either; the dock is tested on it with
  **64-bit**.
- A **32-bit** SD card works in both Pis, so you can move it from a Zero W
  to a Zero 2 W later without reinstalling. A **64-bit** card only starts
  on the Zero 2 W.
- Part of the Zero 2 W's speed may come from the 64-bit OS (the 32-bit one
  is built for the Zero W's older processor, even on a Zero 2 W) rather
  than from its extra cores alone; that hasn't been measured separately.
- On 64-bit, each conversion thread can hold far more memory by default,
  which ran a Zero 2 W out of memory before the dock learned to limit it
  (fixed; it now stays around 75-150 MB while converting).

## What the screen means

| | |
|---|---|
| ![DOCK READY: next sync +12 -3 tracks](docs/screen-ready.png) | ![PREPARING 37/120: converting a song](docs/screen-preparing.png) |
| ![SYNCING: copying 12 of 72, do not remove](docs/screen-syncing.png) | ![SAFE TO REMOVE: +12 -3 tracks, 5 plays sent](docs/screen-safe.png) |

While new music is still converting and a docked iPod is already copying
the first batches (Pi Zero 2 W), both show at once, with one bar for the
whole job:

![PREPARE & SYNC: converting 32/73, synced 25/87](docs/screen-prepsync.png)

Every screen shows the time it was drawn, the Wi-Fi signal, and (when
idle) the dock's IP address. With dark mode on (`display.theme = "dark"`,
for a dark case):

![SYNCING in dark mode](docs/screen-syncing-dark.png)

| Screen | Meaning |
|---|---|
| **STARTING UP...** | The dock is booting: waiting for Wi-Fi and the clock |
| **UPDATING** | A new version of SongDock is installing (see Updating). Leave the power connected |
| **PLAYER FULL** | The sync finished and it's safe to unplug, but new songs didn't fit. `make_room = true` lets old songs make way for them |
| **DOCK READY** | Idle. Shows what the next sync will do ("Next sync: +12 -3 tracks" or "iPod is up to date"). "No room to convert 7" means 7 songs keep their current format until the player has space. "Player full: 72 waiting" means 72 songs come once there's room; a docked iPod isn't re-synced for them |
| **PREPARING 3/12** | Downloading and converting new music. The iPod is safe to unplug |
| **SYNCING** | **Don't unplug.** Says what it's doing (reading plays, copying music); the bar shows progress, e.g. songs copied. The icon in the corner shows the kind of player (below) |
| **PREPARE & SYNC** | **Don't unplug.** New music is still converting while the first batches copy to the iPod (Pi Zero 2 W). Shows both counts; the bar covers both |
| **SAFE TO REMOVE** | Done: tracks added/removed and plays sent. Unplug whenever you like |
| **SYNC FAILED** | Something went wrong; the iPod was put back the way it was. Safe to unplug. See the log |
| **NOT SYNCED** | The iPod has no `MediaDock.txt`, or it isn't an iPod. Nothing was read or changed |
| **WI-FI CHANGED / UNCHANGED** | Result of a `wifi.txt` on the iPod (see INSTALL.md) |
| **DOCK UPDATED / SETUP NOT USED** | Result of a `DockSetup.txt` on the iPod (see `MediaDock README.txt` on the iPod) |
| **NO WI-FI / CLOCK NOT SET** | The dock can't reach the network after starting up |
| **USB NOT WORKING** | A plug-in failed (e.g. a loose connector) and the dock's USB port stopped responding. Unplug the dock's power briefly to restart it; until then, players aren't noticed |
| **SAFE HOURS** | Inside the `safe_hours` window with a player connected: no syncs. Shows when syncing resumes, or "replug after 10:00 AM" for a player the dock can't reconnect itself; safe to unplug |

The icon in the corner of SYNCING and PREPARE & SYNC shows what kind of player
is syncing: a stock iPod, a Rockbox player, or another music player.

![Player icons: iPod, Rockbox, other player](docs/player-icons.png)

After a sync, the screen goes back to DOCK READY when you unplug the iPod, or
after 10 minutes.

## Checking on the dock

The screen is kept simple on purpose. For the full picture (what the dock is
doing now, time left on a batch of conversions, the last syncs, plays waiting
to be sent, disk space, temperature and any problems), run on the Pi:

```sh
musicdock-status                       # last 24 hours
musicdock-status --since "3 days ago"
```

or from your computer, in one go: `ssh yourname@musicdock.local musicdock-status`
(or `scripts/status.sh yourname@musicdock.local` from this folder on a Mac or Linux).
It only reads; it never changes anything.

### Getting help

To ask for help or report a bug, run:

```sh
musicdock-status --share
```

and paste what it prints into a
[GitHub issue](https://github.com/Wuverul/SongDock/issues) or a message to whoever
is helping. It covers the Pi and system, player types and sizes, song counts and
formats, settings, conversion and copy speed, and recent errors. It leaves out your
server address, sign-in details, Wi-Fi names, IP addresses, player and playlist names,
and song names. **It sends nothing by itself.** Read it first, in case it holds
something else you'd rather keep private.

## Settings

All settings are in `~/.config/musicdock/config.toml` on the Pi. See
[`config.example.toml`](config.example.toml) for every option with
explanations: which lists to sync, MP3 quality, how long removed songs stay
cached, dark mode, and more.

## Updating

Your settings, cache and the record of what's on your players are kept. Plays
waiting to be sent stay queued.

1. Wait until the screen shows **DOCK READY** or **SAFE TO REMOVE**, then unplug
   the iPod, so no sync is running during the update.
2. Find the newest version on the
   [releases page](https://github.com/Wuverul/SongDock/releases). Read its notes
   in `CHANGELOG.md`: they say if the next sync will change anything on your iPod.
3. On the Pi, download and install it, putting that version in place of `0.8.1`:

   ```sh
   VERSION=0.8.1
   curl -LO "https://github.com/Wuverul/SongDock/releases/download/v$VERSION/songdock-$VERSION.tar.gz"
   tar -xzf "songdock-$VERSION.tar.gz" -C ~/musicdock
   cd ~/musicdock/songdock && sudo ./pi/install.sh
   ```

4. Reboot if the installer asks you to, then run `musicdock-status` and check
   that **Problems** says none.

There's no need to reinstall Raspberry Pi OS or set anything up again.

**Automatic updates** are on by default from 0.7.2; on anything older, install by hand
as above once. The dock checks GitHub once a day. A newer release
shows on DOCK READY with its install time, 4 hours ahead ("Update 0.8.0 at 3:15
PM"). At that time, or later if needed, it installs once no player is connected
and no sync or prepare run is going. A player left docked holds the update back
and is never written to. The dock installs only releases signed with the project's
key, and goes back to the old version if the install fails, which
`musicdock-status` reports. `auto_update = false` in the settings, or
`AutoUpdate=no` in a `DockSetup.txt`, announces releases without installing them.

## What's in this repository

Each folder has a README describing its files: what each does and how it works
(start with [`songdock/README.md`](songdock/README.md)).

| Folder | What's there |
|---|---|
| `songdock/jobs` | What runs on the dock: the sync, the prepare job, boot, updates and small helpers |
| `songdock/players` | iPod and Rockbox syncing, and working out what fits |
| `songdock/music` | Tidying artist names and genres |
| `songdock/screen` | The e-ink screens |
| `songdock/setup` | `DockSetup.txt`, `wifi.txt` and the guide written to each player |
| `songdock/report` | `musicdock-status` and `--share` |
| `songdock/core` | Settings, the dock's record, safe hours and the server (Subsonic) client |
| `pi` | The installer and system services |
| `scripts` | Tools for developing and releasing |
| `tests`, `docs`, `vendor` | Tests, README images and the bundled display driver |

## Known limitations

This is an early release, built and used with one iPod. What hasn't been
proven yet:

**Tested on real hardware:** an iPod nano 4th generation on a Pi Zero W and
a Pi Zero 2 W, and an iPod classic 7th generation (a 160 GB model fitted with
about 460 GB of flash storage) on the Pi Zero 2 W, with Navidrome and then Aurral:
music, album art, menus, playlists, lossless (ALAC) songs, a full rebuild of a
wiped iPod, and a first fill bigger than the dock's storage. Everything else
below is either untested on hardware or not built.

- **Other iPods are untested.** On stock firmware, the iPod classic 6th and
  6.5th generation, iPod video and iPod nano 1st-3rd generation should work
  but haven't been tried; with Rockbox, so should the iPod photo/color, 4th generation and
  mini (see the table above). Newer nanos, the iPod touch and the shuffle
  work with neither.
- **Rockbox support is untested on a real player.** A USB flash drive set
  up like one got its music, covers and playlists as expected, but reading
  plays from Rockbox's log hasn't run on a real player. The other unknown
  is how a Rockbox player identifies itself over USB: if the dock can't
  identify it, the sync stops with "Can't identify the player" before
  changing anything.
- **Other music players are untested with a real player** (a USB flash
  drive standing in for one worked), and the dock can't read their plays
  at all. A player that shows up as two drives
  (built-in memory and a memory card) syncs only the drive with
  `MediaDock.txt` on it.
- **The iPod's model can be guessed wrong** after a restore wipes the file
  that names it, since every iPod classic looks the same over USB: a 7th
  generation showed as a 6th generation 80 GB. `MediaDock.txt` shows the model
  and says when it's a guess; `Model=MC297` in a `DockSetup.txt` corrects it (only
  to a model whose database is written the same way). It matters for how many
  songs the dock puts on the iPod (below).
- **Very large libraries:** the dock adds at most 47,000 songs to a stock
  iPod that handles about 50,000 (every classic, the bigger iPod videos), and
  18,800 to one that handles about 20,000 (the 30 GB iPod videos), going by
  [iFlash's table](https://www.iflash.xyz/store/iflash-compatibility/); the
  real limit depends on the iPod and its songs. A 6th-gen classic (80 GB, 120 GB or the
  thick 160 GB; MB029, MB147, MB145, MB150, MB565, MB562) can only use 128 GB, even
  flash-modded with more: the same table says its firmware addresses no more. Once its
  model is known (not a guess), the dock fills it only to 128 GB, and warns when the
  storage is bigger: restoring it in iTunes or Finder formats just the 128 GB, the safe
  size. `musicdock-status` (and
  `MediaDock.txt` on the iPod) warn from 20,000, and near the model's limit. The iPod's database was measured fine at 40,000 songs on a
  Pi Zero 2 W; album art and the music preparation haven't been measured at
  that size yet.
- **One server and library per dock.** Tested with Navidrome and Aurral; other
  Subsonic-compatible servers may work but aren't tested. Say which kind in the
  settings: `server.type = "navidrome"` (the default) or `"subsonic"` (Aurral and the
  rest); the dock checks it against what the server reports and warns if it's wrong. Several addresses for the same server
  (e.g. at home and away) are fine; combining several servers' libraries
  isn't supported.
- **Play times from a stock iPod are partly estimated.** The iPod only
  records how many times a song was played and when it was *last* played,
  so earlier plays since the last sync get estimated times. The dock's time
  zone must match the iPod's clock. Rockbox records every play's real time.
- **Plays since the last sync are lost if the iPod is wiped or restored**
  before it's docked again. Everything already synced is safe.
- **Mac-formatted iPods can't receive music.** The dock reads their plays,
  then asks for a restore to Windows format (FAT32), which erases the iPod.
- **Don't mix the dock with Finder, iTunes or Apple Music** on the same
  iPod: they replace its whole music database, including the dock's songs.
  An iPod that iTunes filled with more than 3,000 songs can't be taken over
  by the dock (it would have to load that database whole once); restore it
  first, or remove the music with iTunes.
- **Anyone who can dock an opted-in iPod can reconfigure the dock** with
  `wifi.txt` or `DockSetup.txt` (Wi-Fi, server, what syncs). Fine at home;
  think about it before lending a dock. Opt-in iPods are the ones with
  `MediaDock.txt`.
- **Hardware is specific:** the Waveshare 2.13" e-Paper HAT (V4 tested;
  V3 and V2 supported but untested on real screens),
  2.4 GHz Wi-Fi only (both Pi Zero models), and FAT32-formatted iPods.
- **Unplugging an iPod while it's being written to isn't proven safe yet.** The
  dock is built for it: it saves the iPod's database by writing a new one and
  swapping it in, keeps a log of copied files and a backup, and repairs an iPod
  that was pulled before writing to it again. An iPod nano pulled mid-copy was
  repaired and carried on, but pulling one mid-swap and cutting the dock's power
  mid-sync haven't been tried. Wait for SAFE TO REMOVE.
- **Written but not yet tried on real hardware:** `make_room` on
  a full player; `Keep.m3u8` on a real Rockbox player; a favorite from On-The-Go
  or a rating sent to Aurral; a playlist saved from On-The-Go; the SD card warning
  on a failing card; the rescan guard on a real rescan. (PLAYER FULL, an automatic
  update, a sync stopped by safe hours and plays waiting while the server was down
  have now run on a real dock.)
- **Restart the iPod once after its album art is converted.** The dock
  stores one cover per album rather than one per song (about 12 times
  less space). The first sync after updating converts the art already on
  the iPod; straight after it, the iPod showed no album art and froze when
  a song played, until it was restarted (hold **Menu** and the **center
  button** until the Apple logo appears). After that everything worked.

## Legal notes

- **Not affiliated with Apple.** SongDock is an independent project, not
  affiliated with, endorsed by, or sponsored by Apple Inc. iPod, iTunes,
  Finder and Apple Music are trademarks of Apple Inc., used here only to say
  which devices and software the dock works with. Rockbox, Navidrome and
  Aurral are the names of their respective projects.
- **Your own music, on your own devices.** The dock copies music from your
  music server to iPods you've opted in. It's meant for music you have
  the right to use and copy. It doesn't remove copy protection (DRM) and
  can't play or copy protected purchases. Putting your library on other
  people's iPods may not be allowed where you live; that's up to you.

## Related projects

- [iOpenPod](https://github.com/TheRealSavi/iOpenPod): an open-source
  desktop app for managing an iPod without iTunes, syncing music from a
  folder on your computer. SongDock instead keeps an iPod in step with a
  music server, hands-off, from a dock.

## License

SongDock is released under the [MIT License](LICENSE): free to use,
change and share, as long as the copyright notice stays with it. It comes
with no warranty. The libraries it installs keep their own licenses (below).

## Credits

- iPod database handling: [pygpod](https://github.com/Bionded/pygpod) (LGPL-2.1)
- Tags and album art: [mutagen](https://github.com/quodlibet/mutagen) (GPL-2.0-or-later),
  [Pillow](https://python-pillow.org/)
- E-ink display driver: Waveshare (MIT), bundled in `vendor/`; GPIO via gpiozero (BSD)
- Conversion: ffmpeg with LAME, and mp3gain to lower MP3s without re-encoding (both run as
  separate programs)
