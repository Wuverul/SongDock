# tests/: the test suite

```sh
python3 -m unittest discover -s tests -v      # everything
python3 -m unittest discover -s tests -p 'test_dock_genres.py'   # one file
scripts/test_pygpod.sh                        # with pygpod installed (iPod tests too)
```

No network, music server, iPod or screen is needed: servers, players and
NetworkManager are stand-ins. Tests that need pygpod, mutagen or Pillow skip
themselves when those aren't installed (about 240 on a plain Mac); on the Pi's venv
or through `scripts/test_pygpod.sh` they all run. `scripts/deploy.sh` and
`scripts/make_release.sh` refuse to go on if anything fails.

## Helpers

- `isolate_state.py`: points `DOCK_STATE_FILE` at a temporary folder, so tests never
  read or change a live dock's screen state or progress files (a real prepare run
  once failed four sync tests). **Any test module that runs prepare or sync code
  must import it**, after `dock_paths`.
- `ipod_fixtures.py`: builds fake iPods in a temporary folder: a real iTunesDB made
  by pygpod, silent MP3s with covers, Play Counts files.

## What each file covers

| File | Covers |
|---|---|
| `test_config_example.py` | `config.example.toml` and `genres.example.toml` match the code's defaults; every setting is shown; lines fit 88 columns |
| `test_layout.py` | every service and script finds what it runs; no service runs code from the user's home |
| `test_dock_prepare.py` | the prepare job: targets, formats, cache limits, grace period, covers, loudness, batches, the plan |
| `test_new_ids.py` | songs the server re-numbers are followed, not fetched again |
| `test_rescan_guard.py` | a server mid-rescan doesn't empty the iPod; an unreadable playlist is kept |
| `test_flows_and_missing.py` | an Aurral Flow waits until its rebuild settles; a favorite the server deleted stays, in "Missing from <server>" |
| `test_server_types.py` | the whole prepare job against a Navidrome-like and an Aurral-like server |
| `test_pending.py` | DOCK READY's "next sync" counts |
| `test_dock_sync.py` | the sync job's order and safety rules (SYNCING first, read-only until opted in, failures) |
| `test_ipod_handler.py` | the stock-iPod handler on fake iPods: adds, removals, swaps, playlists, art, crashes |
| `test_ipod_db.py` | `StreamDatabase` against pygpod: the same changes read back the same |
| `test_ipod_plays.py` | reading Play Counts and ratings |
| `test_ipod_session.py` | a whole iPod dock session end to end |
| `test_rockbox_handler.py` | Rockbox and generic players (fake folders), the scrobbler log, Keep.m3u8 |
| `test_dock_record.py` | the SQLite record, the play queue, favorites, renames |
| `test_dock_plays.py` | sending plays and favorites; songs gone from the server |
| `test_dock_players.py` | `musicdock-players` and `DockSetup.txt` |
| `test_dock_artists.py` | one artist per song, guests, compilations, singles |
| `test_dock_genres.py` | the genre list rules |
| `test_dock_lookup.py` | genres looked up online (stand-in answers) |
| `test_dock_limits.py` | size and model notes |
| `test_dock_restore.py` | the restore count |
| `test_dock_guide.py` | the guide written onto each iPod mentions the main settings |
| `test_dock_status.py` | screen rendering and the Wi-Fi refresh (needs Pillow) |
| `test_dock_boot.py` | boot screens |
| `test_dock_resync.py` | re-plugging a docked iPod |
| `test_dock_safehours.py` | safe hours |
| `test_dock_timer.py` | the check interval drop-in |
| `test_dock_update.py` | announcing, signatures, swapping folders |
| `test_dock_usbport.py` | the USB port and Wi-Fi chip watch |
| `test_dock_sdcard.py` | the SD card warning |
| `test_dock_wifi.py` | `wifi.txt` (fake NetworkManager) |
| `test_dock_wifiprefer.py` | returning to the preferred Wi-Fi |
| `test_dock_report.py` | `musicdock-status` |
| `test_dock_share.py` | `--share`: what it holds, and what it must never hold |
| `test_dock_log.py` | warnings survive `LogLevelMax=warning` |
| `test_subsonic.py` | the server client's fallback addresses and retries |

On the Pi, `/tmp` is a small RAM disk and fake iPods keep 200 MB free: run the
suite with `/tmp` nearly empty.
