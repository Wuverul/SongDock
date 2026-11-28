# SongDock

A Raspberry Pi dock that keeps an iPod or music player in sync with your own music
server ([Navidrome](https://www.navidrome.org/), [Aurral](https://aurral.org/) or another
Subsonic server). Plug the player in; the dock sends what you played, brings the music
up to date, charges it, and its e-ink screen says when it's safe to unplug.

**To set one up, follow [INSTALL.md](INSTALL.md).**

![DOCK READY: next sync +12 -3 tracks](docs/screen-ready.png)

## What it does

- **Syncs three kinds of player:** stock-firmware iPods, [Rockbox](https://www.rockbox.org/)
  players, and generic MP3 / music-folder players.
- **Follows your server by itself:** it checks the server every few minutes, prepares
  new music in the background, and copies it at the next dock (an iPod left on the dock
  syncs on its own).
- **Chooses music from your server:** your favorites (songs and whole albums), plus any
  playlist with `#ipod` in its name or comment. Songs that leave those lists are removed.
- **Converts formats:** FLAC and anything the player can't play become MP3 V0; songs in
  a `#lossless` playlist become ALAC (from lossless sources only). Loud MP3s are lowered
  just enough not to clip, without re-encoding.
- **Manages your plays (scrobbles):** plays from the player are sent to your server
  account with their times. If the server is offline they wait on the dock; nothing is
  lost.
- **Turns ratings into favorites:** rate a song 4-5 stars (or add it to On-The-Go) on an
  iPod, or add it to the `Keep` playlist on Rockbox, and it's favorited on the server.
  From a dynamic playlist (Aurral's Flows), its **whole album** is favorited, so the album
  syncs too.
- **Tidies the menus:**
  - one listing per artist (guests move to the title as "feat.");
  - an artist's **singles gathered into one album**, "<Artist> Singles";
  - a playlist's **lone singles gathered** into "<Playlist> Singles";
  - a short Genres menu: each album in one group (Electronic, Hip-Hop...) instead of
    every combination of its tags;
  - album art from the server, one cover per album.
- **Keeps your playlists** on the player, in order.
- **Looks after itself:** safe hours (no syncs 7-10 AM by default, so the iPod is free
  for a commute), automatic signed updates, a warning when the SD card is failing, and
  `musicdock-status` for a full report.

## Before you start

- **Which players:** on stock firmware, the iPod classic, iPod video and iPod nano 1st-4th
  generation. Tested: nano 4th gen and classic 7th gen. Not supported: nano 5th gen and
  later, shuffle, touch. Rockbox and generic players are provided as is (see "Known
  limitations").
- **The iPod must be FAT32** ("Windows format"). A Mac-formatted iPod needs one restore
  with iTunes on Windows (INSTALL.md, step 1).
- **Only opted-in players are touched:** a `MediaDock.txt` file in the player's top
  folder. The dock fills it with *your* music and sends its plays to *your* account.
- **Don't sync the iPod with Finder or iTunes afterwards:** they replace its whole music
  database, the dock's songs included.
- **The dock keeps a copy of what it syncs** (about 2 MB per minute of music; a 64 GB
  card holds about 35-40 GB). A bigger iPod fills over several syncs.

## Which Raspberry Pi

| | Pi Zero W (32-bit OS) | Pi Zero 2 W (64-bit OS) |
|---|---|---|
| Converting FLAC to MP3 | ~1 min per minute of music | **~4 s per minute of music** |
| A first batch of ~900 songs | 1.5-2 days | **about 3 hours** |
| Copying to an iPod | ~11 s per song | **~3 s per song**, while it converts |

Both work. The **Pi Zero 2 W** is about 16 times faster at preparing music, which
matters for a first fill or a big library. A spare Pwnagotchi (a Pi Zero with a Waveshare
2.13" e-Paper HAT) can become a SongDock. More in INSTALL.md, "What you need".

## What the screen means

| | |
|---|---|
| ![SYNCING: copying 12 of 72, do not remove](docs/screen-syncing.png) | ![SAFE TO REMOVE: +12 -3 tracks, 5 plays sent](docs/screen-safe.png) |

| Screen | Meaning |
|---|---|
| **DOCK READY** | Idle. Says what the next sync will do |
| **PREPARING** | Downloading and converting new music. Safe to unplug |
| **SYNCING** / **PREPARE & SYNC** | **Don't unplug.** Copying music (while more converts) |
| **SAFE TO REMOVE** | Done: songs added and removed, plays sent |
| **PLAYER FULL** | Done, but new songs didn't fit. Safe to unplug |
| **SAFE HOURS** | No syncs in this window; the player just charges |
| **SYNC FAILED** | Something went wrong and the iPod was put back as it was |
| **NOT SYNCED** | No `MediaDock.txt` on the player; nothing was read or changed |

Every screen shows the time it was drawn and the Wi-Fi signal. The rest (Wi-Fi changes,
setup files, start-up, USB trouble) is explained in the guide the dock writes onto each
iPod, `MediaDock README.txt`.

## Using it

- **Settings:** `~/.config/musicdock/config.toml` on the Pi;
  [`config.example.toml`](config.example.toml) explains every option. Many can also be
  changed from the iPod with a `DockSetup.txt` file, and the Wi-Fi with a `wifi.txt`.
- **Status:** `musicdock-status` on the Pi (or `scripts/status.sh` from your computer)
  shows what the dock is doing and any problems. It only reads.
- **Help:** `musicdock-status --share` prints a report without your server, names or
  addresses, to paste into a [GitHub issue](https://github.com/Wuverul/SongDock/issues).
- **Updates:** the dock installs signed releases by itself once no player is connected
  (`auto_update = false` to only be told). To update by hand, see INSTALL.md,
  "Updating".

## Known limitations

- Tested on real hardware with an iPod nano 4th gen and an iPod classic 7th gen (flash
  modded, ~460 GB), on Pi Zero W and Zero 2 W, with Navidrome and Aurral. Other iPods
  should work but are untested.
- Rockbox and generic players are provided as is: tried with a USB flash drive standing
  in for one, never a real player. Generic players send no plays and get no playlists.
- One music server per dock (several addresses for it are fine).
- A stock iPod records only the last play time, so earlier plays since the last sync get
  estimated times. The dock's time zone must match the iPod's.
- Plays not yet synced are lost if the iPod is wiped before docking.
- Stock iPods take at most 47,000 songs (18,800 for 30 GB iPod videos); a 6th-gen classic
  can only use 128 GB.
- Unplugging mid-write isn't proven safe yet, though the dock is built for it: wait for
  SAFE TO REMOVE.
- Not yet tried on real hardware: `make_room` on a full player, the SD card warning on
  a failing card, Rockbox's `Keep` list, the rescan guard.
- Anyone who can dock an opted-in iPod can change the dock's settings with `DockSetup.txt`
  or `wifi.txt`.
- Only the Waveshare 2.13" e-Paper HAT (V4 tested; V2 and V3 untested) and 2.4 GHz
  Wi-Fi.
- After the dock converts an iPod's album art to one cover per album, restart the iPod
  once (hold Menu and the center button).

## What's in this repository

`songdock/` is the code (each folder has a README describing its files; start with
[`songdock/README.md`](songdock/README.md)), `pi/` the installer and services,
`scripts/` tools for developing and releasing, `tests/` the test suite.

## Legal notes

- **Not affiliated with Apple.** iPod, iTunes, Finder and Apple Music are trademarks of
  Apple Inc., named only to say which devices and software the dock works with.
  Rockbox, Navidrome and Aurral are the names of their projects.
- **Your own music, on your own devices.** Meant for music you have the right to copy.
  It doesn't remove copy protection (DRM).

## Related projects

- [iOpenPod](https://github.com/TheRealSavi/iOpenPod): an open-source desktop app for
  managing an iPod without iTunes. SongDock instead keeps an iPod in step with a music
  server, hands-off, from a dock.

## License and credits

SongDock is released under the [MIT License](LICENSE). It uses
[pygpod](https://github.com/Bionded/pygpod) (LGPL-2.1) for the iPod database,
[mutagen](https://github.com/quodlibet/mutagen) (GPL-2.0-or-later) and
[Pillow](https://python-pillow.org/) for tags and art, Waveshare's display driver (MIT,
bundled in `vendor/`), gpiozero (BSD), and ffmpeg, LAME and mp3gain as separate
programs.
