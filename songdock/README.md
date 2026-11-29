# songdock/: the dock's code

Everything that runs on the Pi. The modules are grouped in folders by purpose, but
they import each other by plain name (`import dock_record`, not
`from songdock.core import dock_record`). Each folder has its own README describing
its files.

| Folder | What's there |
|---|---|
| [`core/`](core/README.md) | Shared foundations: settings, the record (SQLite), the server client, safe hours, logging, progress files, the SD card check |
| [`jobs/`](jobs/README.md) | The programs systemd runs: the prepare job, the sync job, boot screens, re-sync, updates, timers and watchers |
| [`prepare/`](prepare/README.md) | The prepare job's parts: targets, names, guards, formats, loudness, covers, cache room |
| [`players/`](players/README.md) | Talking to players: stock iPods (the iTunesDB), Rockbox and plain music players, plays, size limits, restores, making room |
| [`music/`](music/README.md) | Tidying what the player shows: one artist per song, a short genre list, genres looked up online |
| [`screen/`](screen/README.md) | The e-ink screens and their icons |
| [`setup/`](setup/README.md) | Files a person puts on a docked player (`wifi.txt`, `DockSetup.txt`) and the guide written onto it |
| [`report/`](report/README.md) | `musicdock-status` and its shareable version |

## dock_paths.py

Lets the code find itself. Importing it puts every folder above on Python's path,
so a module in `jobs/` can `import dock_record` from `core/`. A file that's run
directly (a job, a tool) does this first, because Python only adds the running
file's own folder:

```python
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dock_paths
```

- `CODE`: this folder. `ROOT`: the project folder (`VERSION`, `vendor/`, `pi/`).
- `script(name)`: the full path of a module, to run it in its own process (e.g.
  the sync job starts `dock_status.py` for each screen).

`tests/test_layout.py` checks that every service and script can find what it runs.

## How the pieces fit

```
                      music server (Navidrome / Aurral, Subsonic API)
                                   ▲
                       core/subsonic.py (token auth)
                                   │
 musicdock-prepare.timer ──► jobs/dock_prepare.py ──► cache/ (music files)
   (login user, nice 19)         │  prepare/ (its parts)    + cache/manifest.json (the plan)
                                 │  music/ (artists, genres)
                                 ▼
                         jobs/dock_resync.py  (re-plugs a docked iPod when the plan changes)
                                 │
 udev (99-musicdock.rules) ──► jobs/dock_sync.py (root) ──► players/ipod_handler.py
                                 │                           players/rockbox_handler.py
                                 │                           players/dock_plays.py ─► server
                                 │                           setup/ (wifi.txt, DockSetup.txt)
                                 ▼
                       core/dock_record.py  (/var/lib/musicdock/dock.db:
                                             what's on each player, queued plays)

 Every job draws through screen/dock_status.py, in a short-lived process.
```

The prepare job never touches a player; the sync job never talks to the music
server except to send plays and favorites, and to check a new server address.
They share the plan (`manifest.json`), the record, and one screen-state file.

The prepare and sync jobs and `musicdock-status` run in the dock's virtual environment
(`/opt/songdock/venv`: pygpod, mutagen); everything else runs under the system
`python3` with only apt's packages (Pillow and gpiozero for the screen), so the
updater and watchers keep working even if the venv breaks. Each folder's README
says what its files need.
