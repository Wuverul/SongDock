# songdock/setup/: files a person puts on a docked player

The dock has no buttons and no web page: it's set up through text files on an
opted-in player (one with `MediaDock.txt`). The sync job handles them in write mode
only, after the music, because success deletes the file (and any password in it).
Anyone who can dock an opted-in player can use them: physical access is control.
Standard library only.

## dock_wifi.py: wifi.txt

```
SSID=New Network
Password=the password        (omit for an open network)
Hidden=yes                   (optional)
```

`apply_wifi_file()` writes the password into a root-only NetworkManager profile
(`musicdock: <network>`, priority 10), never a command line or the log, and tries
the network. Joined with an address = success: `wifi.txt` deleted, WI-FI CHANGED
with the new IP. Otherwise the previous network comes back, the new profile is
deleted, the file stays, and WI-FI UNCHANGED gives the reason. Saved networks stay
saved as fallbacks (`jobs/dock_wifiprefer.py` returns to the preferred one).

## dock_setup.py: DockSetup.txt and MediaDock.txt

`DockSetup.txt` holds `Key=Value` lines (`parse_setup_file`):

- **Players:** `Forget=<name>`, `Forget=all others`, `Keep=<name>`,
  `Model=MC297` (correct a guessed iPod model).
- **Settings**, written into `config.toml` through `core/dock_config.update`
  (in place, checked before an atomic swap; `plan_settings`): `PlaylistTag=`,
  `SyncStarred=`, `SafeHours=`, `MakeRoom=`, `ArtistNames=`, `GenreLookup=`,
  `FavoriteRating=`, `AutoUpdate=`, `StockCompatible=`, … (the iPod's guide lists
  them all).
- **Server:** `Server=` with `Username=` and `Password=`. A new sign-in is tried first
  (`check_login`); a new address must have some of this iPod's songs, or it's another
  library and needs `NewLibrary=yes` (and no unsent plays). Passwords are never
  logged or shown.

All or nothing: one bad line changes nothing, and the file stays with the reason on
screen (SETUP NOT USED). On success: DOCK UPDATED, file deleted. Switching
stock-iPod compatibility off is refused while a stock iPod is still active
(`stock_blocker`).

Every write sync also rewrites **`MediaDock.txt`** (`write_marker`, `marker_text`):
the known players (name, model, tracks, last sync), notes about size, songs taken
off to make room, a one-line example, and the last DockSetup outcome.

## dock_guide.py: the guide on every player

`write_guide()` keeps `MediaDock README.txt` in the player's top folder: every file a
person can add or edit there, every `DockSetup.txt` setting, how music is chosen on
the server (built from the dock's own settings: tag, Favorites name, grace days,
configured playlists), and what the screens mean. Rewritten only when its text
changes. **Keep it in step** with new settings or screens
(`tests/test_dock_guide.py` checks the main ones appear).
