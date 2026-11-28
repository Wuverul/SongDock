# songdock/screen/: the e-ink screens

Needs Pillow (from apt on the Pi; both the system python3 and the venv see it).

## dock_status.py: every screen the dock draws

A command-line program: each job draws by running it in a **short-lived process**,
because the Waveshare driver holds the GPIO pins (and a busy thread) until its
process exits. `main(argv)` is also callable directly.

```sh
dock_status.py idle [--ready 38 --total 40] [--boot] [--detail "..."]
dock_status.py preparing --done 12 --total 40 --detail "Converting: Artist - Song"
dock_status.py syncing --step 3 --total 6 --detail "Copying 12/40: Artist - Song"
dock_status.py prepsync --done 32 --total 73 --synced 25 --to-copy 87
dock_status.py safe --added 14 --removed 9 --plays 38
dock_status.py failed --reason "Server unreachable"
dock_status.py idle --preview out.png      # any screen as a PNG, no panel needed
```

Screens: `idle` (DOCK READY), `preparing`, `syncing`, `prepsync` (PREPARE & SYNC),
`safe` (SAFE TO REMOVE), `nospace` (PLAYER FULL), `failed`, `notsynced`, `wifi` /
`wififail`, `setup` / `setupfail`, `starting` / `offline` (boot), `connecting`
(re-sync), `usbstuck`, `safehours`, `updating`, and `restoring` (built, but switched
off: `dock_restore.SCREEN`). Every screen shows the time it was
drawn and the Wi-Fi signal; DOCK READY also the IP address (or the SD card
warning).

How it works:

- `render()` builds the 250×122 image (`--preview` saves it; `--wifi`, `--ip`,
  `--sd-warning` fake readings for previews). Dark mode inverts it last
  (`dark_mode`: `display.theme = "dark"`).
- **One shared screen state** (`/var/lib/musicdock/dock_status.json`;
  `DOCK_STATE_FILE` overrides it) records what's on the panel, so jobs can't draw
  over each other's screens: `--only-over` lists the screens a draw may replace,
  checked under a lock (`panel_lock`). The prepare job never covers SYNCING.
- **Flash-free updates:** `draw_on_panel()` keeps the last frame in `/run/musicdock`
  and does a partial refresh (only changed pixels) when the screen type is
  unchanged; a full refresh on a screen change, every 20 draws, or when the last
  frame is unknown. Progress redraws are limited to one per 30 s.
- `Panel` wraps the V2, V3 and V4 drivers (`display.model`); the image is rotated
  270°. `release_pins()` closes the GPIO pins quietly at exit.
- Modes besides drawing: `--rest` (swap SAFE/FAILED for DOCK READY with a summary
  of the last sync: on unplug, or 10 min after a sync), `--refresh` (redraw a
  resting screen when Wi-Fi or the SD card warning changed), and a streaming mode
  for the boot screen's burst of partial updates (`PartialUpdates`).

## dock_icons.py: player icons

The 22-px, 1-bit icons in the top corner of SYNCING and PREPARE & SYNC: a click-wheel
player (stock iPod), music notes (Rockbox), a USB plug (other players). Stored as
rows of text (`#` = drawn) so no image files need deploying; drawn for this
project. `KIND_ICON` maps a player kind to its icon.
