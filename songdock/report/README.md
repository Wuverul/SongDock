# songdock/report/: checking on the dock

Both are read-only: they open the record with `mode=ro`, read the plan, the screen
state, the journal and the system, and change nothing. Installed as
`/usr/local/bin/musicdock-status` (a wrapper that sets the venv and
`MUSICDOCK_CONFIG`); `scripts/status.sh` runs it from a Mac over SSH.

## dock_report.py: musicdock-status

```sh
musicdock-status                      # the last 24 hours
musicdock-status --since "3 days ago"
musicdock-status --share              # the shareable version (dock_share)
```

Sections, each built by its own function:

- **Dock** (`system_section`): uptime, temperature, throttling, memory, SD card,
  Wi-Fi.
- **Screen** (`screen_section`): what's on the e-ink panel now.
- **iPod** (`ipod_section`): each player's last sync, tracks, what the next sync
  will do, plays waiting, size notes.
- **Music** (`music_section`): the plan and the cache, the next check
  (`next_check`).
- **Activity** (`activity_section`): from the journal (`journal`,
  `parse_journal`, read as `-o short-unix`, several times faster than JSON on a Pi
  Zero): prepare checks, batch progress with an ETA (`summarize_prepare`), docking
  sessions (`summarize_syncs`), server outages counted separately.
- **Problems** (`problems`): failed units, real errors (`real_errors`: not ones an
  outage explains), heat, disk space, plays stuck over a day, a failing SD card, a
  held-back plan, an unreadable playlist, a wrong `server.type`.

## dock_share.py: a report safe to share

`musicdock-status --share` prints a report for a bug report or a friend helping
out, and sends nothing. It's a fixed list of facts (`system_lines`,
`player_lines`, `plan_lines`, `settings_lines` from `SHARED_SETTINGS`, `speeds`), so a
new field can't slip in by itself. Error lines lose song, artist and album names
(`clean_error`), and everything goes through `scrub()`: server address, sign-in,
Wi-Fi names, player and playlist names, IP/MAC addresses, device IDs, home paths.
**Add a new setting to `SHARED_SETTINGS` on purpose**, or it stays out.
