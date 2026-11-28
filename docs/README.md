# docs/: images for the README

Screens and icons shown in the main [README](../README.md). They're rendered by the
dock's own code (`songdock/screen/dock_status.py --preview <file>.png`), so they match
what the e-ink screen draws. Renders made on the Pi use its DejaVu font; a Mac's
fallback font is smaller, so remake them on the Pi.

| File | Shows |
|---|---|
| `screen-ready.png` | DOCK READY with the next sync's counts |
| `screen-preparing.png` | PREPARING, converting a song |
| `screen-syncing.png` | SYNCING, copying |
| `screen-syncing-dark.png` | SYNCING in dark mode |
| `screen-prepsync.png` | PREPARE & SYNC |
| `screen-safe.png` | SAFE TO REMOVE |
| `player-icons.png` | the three player icons (stock iPod, Rockbox, other player) |

`scripts/deploy.sh` doesn't copy images to the Pi; `scripts/make_release.sh` puts
them in the release package for the README.
