"""
dock_config.py - loads the dock's config.toml (see config.example.toml).

The real file lives on the Pi at ~/.config/musicdock/config.toml, mode 600.
MUSICDOCK_CONFIG overrides the path (e.g. for a root-run service).
"""

import json
import logging
import os
import re
import tomllib

import dock_genres

log = logging.getLogger("dock_config")

DEFAULT_PATH = os.environ.get("MUSICDOCK_CONFIG", "~/.config/musicdock/config.toml")
PLACEHOLDER_PASSWORD = "your-password"
PLACEHOLDERS = {PLACEHOLDER_PASSWORD, "your-navidrome-password"}   # older examples
# server.type (user, 2026-11-26): Navidrome, as the dock was built for (also what a
# config without the line means), or any other Subsonic server (Aurral...).
SERVER_TYPES = ("navidrome", "subsonic")

def type_mismatch(setting, reported):
    """What to say when server.type (`setting`) doesn't fit what the server calls
    itself (`reported`: the "type" of its ping answer, "" if it gives none), else
    None. Navidrome says "navidrome"; Aurral says "Aurral"."""
    navidrome = (reported or "").strip().lower() == "navidrome"
    if setting == "navidrome" and not navidrome:
        return (f'server.type is "navidrome", but the server says it is '
                f'{reported or "another Subsonic server"}: set server.type = "subsonic" '
                f'in config.toml (or ServerType=subsonic in DockSetup.txt)')
    if setting == "subsonic" and navidrome:
        return ('server.type is "subsonic", but the server is Navidrome: set server.type = '
                '"navidrome" in config.toml (or ServerType=navidrome in DockSetup.txt)')
    return None


DEFAULTS = {
    "sync": {"targets": ["starred"], "favorites_playlist": "Favorites",
             "playlist_tag": "#ipod", "lossless_tag": "#lossless", "singles_tag": "#singles",
             "primary_artist": True, "artist_names": [], "compilation_albums": [], "artist_aliases": [], "playlist_prefixes": [], "workers": "auto", "removal_grace_days": 7,
             "recent_play_months": 3, "singles_album_min": 4, "singles_max_tracks": 1, "make_room": False, "make_room_albums": True, "favorite_rating": 4, "auto_update": True,
             # Albums with no genre anywhere: asked of MusicBrainz and Deezer (dock_lookup).
             "genre_lookup": True,
             # Every synced playlist gathers its lone songs in "<Playlist> Singles",
             # no #singles tag needed (user, 2026-11-25).
             "playlist_singles": True,
             # A rated song from an Aurral Flow (playlist ID "flow:...") also gets its
             # album favorited (user, 2026-11-25).
             "favorite_flow_albums": True,
             # A song put in On-The-Go on a stock iPod gets favorited, like a rated
             # one (user, 2026-11-26).
             "favorite_on_the_go": True,
             "cache_dir": "~/musicdock/cache", "max_cache_gb": 20,
             "check_interval_minutes": 5,
             # Concurrent batches: on (2026-10-23) after the memory fixes -
             # verified on a Zero 2 W; single-core Pis skip it by themselves.
             # "auto": sized per run (prepare_cache.batch_size).
             "sync_batch_size": "auto",
             # No syncs in this daily window (dock_safehours.py); "off" = none.
             # On by default (user's choice, 2026-10-26): a morning commute.
             "safe_hours": "07:00-10:00"},
    "device": {"type": "stock_ipod", "convert_to": "mp3", "mp3_quality": "v0",
               "aac_bitrate": "256k", "write": False, "auto_resync": True,
               "flac": True},                  # Rockbox-only dock: FLAC as-is (false = convert)
    "display": {"theme": "", "invert": False,      # theme "" = follow invert (older configs)
                "model": "v4"},                    # Waveshare 2.13" HAT version: v4, v3, v2
    "genres": {"unmatched": dock_genres.DEFAULT_UNMATCHED,
               "groups": dock_genres.DEFAULT_GROUPS},
}


class ConfigError(Exception):
    pass


def expand_home(value, config_path):
    """Expand a leading ~ to the home of the config file's owner, not the
    current user's: the sync job runs as root, whose ~ is /root."""
    if not value.startswith("~"):
        return value
    try:
        import pwd
        home = pwd.getpwuid(os.stat(config_path).st_uid).pw_dir
    except (KeyError, OSError, ImportError):
        return os.path.expanduser(value)
    return home + value[1:] if value in ("~",) or value.startswith("~/") \
        else os.path.expanduser(value)


def load(path=None):
    path = os.path.expanduser(path or DEFAULT_PATH)
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"No config at {path}. Copy config.example.toml there "
                          f"and run: chmod 600 {path}") from None
    except tomllib.TOMLDecodeError as e:
        hint = ""
        if "twice" in str(e):
            # A [sync]-style block pasted into a file of "sync.setting = ..." lines.
            hint = (". Write each setting as group.setting = value (e.g. "
                    "sync.make_room = true) without a [group] heading, or keep all of a "
                    "group's settings under its one heading")
        raise ConfigError(f"{path}: {e}{hint}") from None

    if os.stat(path).st_mode & 0o077:
        log.warning("%s is readable by other users; run: chmod 600 %s", path, path)

    cfg = {section: {**defaults, **raw.get(section, {})}
           for section, defaults in DEFAULTS.items()}

    server = raw.get("server", {})
    missing = [k for k in ("url", "username", "password") if not server.get(k)]
    if missing:
        raise ConfigError(f"{path}: [server] is missing {', '.join(missing)}")
    if server["password"] in PLACEHOLDERS:
        raise ConfigError(f"{path}: still has the placeholder password")
    urls = [server["url"]] if isinstance(server["url"], str) else server["url"]
    if not (isinstance(urls, list) and urls and all(
            isinstance(u, str) and re.fullmatch(r"https?://\S+", u) for u in urls)):
        raise ConfigError(f'{path}: [server] url must be an address like '
                          f'"https://music.example.com", or a list of them in the '
                          f'order to try, e.g. ["http://192.168.1.50:4533", '
                          f'"https://music.example.com"]')
    server = {"type": "navidrome", **server}
    if server["type"] not in SERVER_TYPES:
        raise ConfigError(f'{path}: server.type must be "navidrome" or "subsonic" (Aurral or '
                          f'another Subsonic server), not {server["type"]!r}')
    cfg["server"] = server

    cfg["sync"]["cache_dir"] = expand_home(cfg["sync"]["cache_dir"], path)

    # Older configs had a single `target = "starred"`.
    sync_raw = raw.get("sync", {})
    if "target" in sync_raw and "targets" not in sync_raw:
        cfg["sync"]["targets"] = [sync_raw["target"]]
    cfg["sync"].pop("target", None)
    targets = cfg["sync"]["targets"]
    if (not isinstance(targets, list)
            or not all(t == "starred" or (isinstance(t, str) and t.startswith("playlist:")
                                          and len(t) > len("playlist:"))
                       for t in targets)):
        raise ConfigError(f'{path}: targets must be a list like '
                          f'["starred", "playlist:Road Trip"]')
    if not isinstance(cfg["sync"]["playlist_tag"], str) or \
            any(c.isspace() for c in cfg["sync"]["playlist_tag"]):
        raise ConfigError(f'{path}: playlist_tag must be one word, e.g. "#ipod" ("" = off)')
    names = cfg["sync"]["artist_names"]
    if not isinstance(cfg["sync"]["primary_artist"], bool) or not isinstance(names, list) \
            or not all(isinstance(n, str) for n in names):
        raise ConfigError(f'{path}: primary_artist must be true or false, and artist_names '
                          'a list like ["Now, Now"]')
    albums = cfg["sync"]["compilation_albums"]
    if not isinstance(albums, list) or not all(
            isinstance(a, str) and a.partition("=")[0].strip() for a in albums):
        raise ConfigError(f'{path}: compilation_albums must be a list like '
                          '["Chillhop Essentials = Chillhop Releases", "Now That\'s What I Call Music"]')
    renames = cfg["sync"]["artist_aliases"]
    if not isinstance(renames, list) or not all(
            isinstance(a, str) and all(p.strip() for p in a.partition("=")[::2])
            for a in renames):
        raise ConfigError(f'{path}: artist_aliases must be a list like '
                          '["Beatles = The Beatles"] (other spelling = name)')
    lossless = cfg["sync"]["lossless_tag"]
    if not isinstance(lossless, str) or any(c.isspace() for c in lossless):
        raise ConfigError(f'{path}: lossless_tag must be one word, e.g. "#lossless" ("" = off)')
    if lossless and lossless.lower() == cfg["sync"]["playlist_tag"].lower():
        raise ConfigError(f"{path}: lossless_tag and playlist_tag can't be the same tag: "
                          "every tagged playlist would become lossless")
    prefixes = cfg["sync"]["playlist_prefixes"]
    if not isinstance(prefixes, list) or not all(isinstance(x, str) and x.strip() for x in prefixes):
        raise ConfigError(f'{path}: playlist_prefixes must be a list like ["MixSync:"]')
    singles = cfg["sync"]["singles_tag"]
    if not isinstance(singles, str) or any(c.isspace() for c in singles):
        raise ConfigError(f'{path}: singles_tag must be one word, e.g. "#singles" ("" = off)')
    if singles and singles.lower() == cfg["sync"]["playlist_tag"].lower():
        raise ConfigError(f"{path}: singles_tag and playlist_tag can't be the same tag: "
                          "every tagged playlist's songs would leave their albums")
    if not targets and not cfg["sync"]["playlist_tag"]:
        # targets = [] is fine: playlists found by their tag only.
        raise ConfigError(f'{path}: nothing to sync: targets is empty and playlist_tag '
                          f'is "" (set one, e.g. targets = ["starred"])')
    if cfg["device"]["type"] not in ("stock_ipod", "rockbox"):
        raise ConfigError(f"{path}: device type must be stock_ipod or rockbox")
    if not isinstance(cfg["display"]["invert"], bool):
        raise ConfigError(f"{path}: [display] invert must be true or false")
    if cfg["display"]["theme"] not in ("", "light", "dark"):
        raise ConfigError(f'{path}: [display] theme must be "light" or "dark"')
    if str(cfg["display"]["model"]).lower() not in ("v4", "v3", "v2"):
        raise ConfigError(f'{path}: [display] model must be "v4", "v3" or "v2" (the '
                          f'version printed on the back of the screen)')
    b = cfg["sync"]["sync_batch_size"]
    if b != "auto" and not (isinstance(b, int) and not isinstance(b, bool) and 0 <= b <= 1000):
        raise ConfigError(f'{path}: sync_batch_size must be "auto" or a whole number of '
                          f'tracks from 0 to 1000 (0 = only when all are prepared)')
    try:
        import dock_safehours
        dock_safehours.parse(cfg["sync"]["safe_hours"])
    except (ValueError, AttributeError) as e:
        raise ConfigError(f'{path}: [sync] {e}' if "safe hours" in str(e)
                          else f'{path}: safe_hours must look like "07:00-10:00"')
    m = cfg["sync"]["check_interval_minutes"]
    if not (isinstance(m, int) and not isinstance(m, bool) and 1 <= m <= 1440):
        raise ConfigError(f"{path}: check_interval_minutes must be a whole number of "
                          f"minutes from 1 to 1440 (default 5)")
    if not isinstance(cfg["device"]["write"], bool):
        raise ConfigError(f"{path}: [device] write must be true or false")
    if not isinstance(cfg["device"]["flac"], bool):
        raise ConfigError(f"{path}: [device] flac must be true or false")
    if not isinstance(cfg["device"]["auto_resync"], bool):
        raise ConfigError(f"{path}: [device] auto_resync must be true or false")
    if cfg["device"]["convert_to"] not in ("mp3", "alac", "aac"):
        raise ConfigError(f"{path}: convert_to must be mp3, alac, or aac")
    if not re.fullmatch(r"v[0-9]|(128|160|192|224|256|320)k",
                        str(cfg["device"]["mp3_quality"]).lower()):
        raise ConfigError(f"{path}: mp3_quality must be v0-v9 (variable) or a "
                          "constant rate: 128k, 160k, 192k, 224k, 256k, 320k")
    g = cfg["sync"]["removal_grace_days"]
    if not (isinstance(g, int) and not isinstance(g, bool) and 0 <= g <= 30):
        raise ConfigError(f"{path}: removal_grace_days must be a whole number from 0 to 30")
    m = cfg["sync"]["recent_play_months"]
    # A fraction is fine: 0.25 is about a week (user, 2026-11-15: testing Make Room).
    if not (isinstance(m, (int, float)) and not isinstance(m, bool) and 0 <= m <= 120):
        raise ConfigError(f"{path}: recent_play_months must be a number from 0 to 120 "
                          "(0.25 is about a week)")
    f = cfg["sync"]["favorite_rating"]
    if not (isinstance(f, int) and not isinstance(f, bool) and 0 <= f <= 5):
        raise ConfigError(f"{path}: favorite_rating must be a whole number from 0 to 5")
    n = cfg["sync"]["singles_album_min"]
    if not (isinstance(n, int) and not isinstance(n, bool) and (n == 0 or 2 <= n <= 100)):
        raise ConfigError(f"{path}: singles_album_min must be 0 (off) or a whole number from 2 to 100")
    n = cfg["sync"]["singles_max_tracks"]
    if not (isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 20):
        raise ConfigError(f"{path}: singles_max_tracks must be a whole number from 1 to 20")
    if not isinstance(cfg["sync"]["make_room"], bool):
        raise ConfigError(f"{path}: make_room must be true or false")
    if not isinstance(cfg["sync"]["make_room_albums"], bool):
        raise ConfigError(f"{path}: make_room_albums must be true or false")
    if not isinstance(cfg["sync"]["genre_lookup"], bool):
        raise ConfigError(f"{path}: genre_lookup must be true or false")
    if not isinstance(cfg["sync"]["playlist_singles"], bool):
        raise ConfigError(f"{path}: playlist_singles must be true or false")
    if not isinstance(cfg["sync"]["favorite_flow_albums"], bool):
        raise ConfigError(f"{path}: favorite_flow_albums must be true or false")
    if not isinstance(cfg["sync"]["favorite_on_the_go"], bool):
        raise ConfigError(f"{path}: favorite_on_the_go must be true or false")
    if not isinstance(cfg["sync"]["auto_update"], bool):
        raise ConfigError(f"{path}: auto_update must be true or false")
    w = cfg["sync"]["workers"]
    if not (w == "auto" or (isinstance(w, int) and not isinstance(w, bool) and w >= 1)):
        raise ConfigError(f'{path}: workers must be "auto" or a whole number >= 1')
    check_genres(cfg["genres"], path)
    if cfg["device"]["convert_to"] == "aac":
        log.warning("convert_to = \"aac\" uses ffmpeg's built-in AAC encoder, which "
                    "adds audible artifacts; \"mp3\" is recommended")
    return cfg


def check_genres(genres, path):
    """[genres]: unmatched is text; groups is a list of {name, match}."""
    if not isinstance(genres["unmatched"], str):
        raise ConfigError(f'{path}: [genres] unmatched must be text, e.g. "Other" '
                          '("" = keep each song\'s first tag)')
    groups = genres["groups"]
    ok = isinstance(groups, list) and all(
        isinstance(g, dict) and isinstance(g.get("name"), str) and g["name"].strip()
        and isinstance(g.get("match"), list) and g["match"]
        and all(isinstance(m, str) and m.strip() for m in g["match"])
        for g in groups)
    if not ok:
        raise ConfigError(f"{path}: each [[genres.groups]] needs a name and a match "
                          f'list, e.g. name = "Rock" / match = ["rock", "punk"]')


# ------------------------------------------------------------------ edits ----
# The dock changes a few settings itself (DockSetup.txt on an iPod). The file
# is edited in place - comments and layout kept - checked by loading it, and
# swapped in whole with its owner and mode 600.

def toml_literal(value):
    """A TOML value for a string, bool, int or list of strings."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_literal(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)   # a valid TOML basic string


def _value_end(text, start):
    """Index just past the TOML value starting at text[start] (a string,
    array - possibly over several lines - or bare word)."""
    i, depth, quote = start, 0, None
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
                if depth == 0:
                    return i + 1
        elif c in "\"'":
            quote = c
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return i + 1
        elif c == "#" and depth:                        # comment inside an array
            i = text.find("\n", i)
            if i < 0:
                return len(text)
            continue
        elif depth == 0 and (c in "#\n" or c.isspace()):
            return i
        i += 1
    return i


def _put_value(text, value_start, literal):
    """`text` with the value at value_start replaced, keeping a trailing
    comment's column."""
    stop = _value_end(text, value_start)
    rest = text[stop:]
    pad = (stop - value_start) - len(literal)
    if pad > 0 and re.match(r"[ \t]+#", rest):
        literal += " " * pad
    return text[:value_start] + literal + rest


def set_value(text, section, key, value):
    """`text` (a config.toml) with [section] key set to `value`. Two layouts:
    "section.key = value" lines before any table (config.example.toml since
    2026-11-04; a "# section.key = default" line is switched on in place), or
    [section] tables (older configs)."""
    literal = toml_literal(value)
    first_table = re.search(r"^[ \t]*\[", text, re.M)
    root_end = first_table.start() if first_table else len(text)
    dotted = rf"{re.escape(section)}\.{re.escape(key)}[ \t]*=[ \t]*"
    line = re.compile(rf"^[ \t]*{dotted}", re.M).search(text, 0, root_end)
    if line:
        return _put_value(text, line.end(), literal)
    off = re.compile(rf"^#[ \t]*{dotted}", re.M).search(text, 0, root_end)
    if off:                                       # "# sync.make_room = false"
        text = text[:off.start()] + f"{section}.{key} = " + text[off.end():]
        return _put_value(text, off.start() + len(f"{section}.{key} = "), literal)
    head = re.search(rf"^\[{re.escape(section)}\][ \t]*(#.*)?$", text, re.M)
    if not head and re.search(r"^[ \t]*[A-Za-z0-9_]+\.[A-Za-z0-9_]+[ \t]*=", text[:root_end], re.M):
        # Dotted layout without this setting: after the group's last line, else
        # before any table (a line after one would belong to it).
        same = list(re.finditer(rf"^[ \t]*{re.escape(section)}\.[A-Za-z0-9_]+[ \t]*=[ \t]*",
                                text[:root_end], re.M))
        at = _value_end(text, same[-1].end()) if same else root_end
        at = text.find("\n", at) + 1 if same and "\n" in text[at:] else at
        new = f"{section}.{key} = {literal}\n"
        if at and text[at - 1] != "\n":
            new = "\n" + new
        return text[:at] + new + text[at:]
    if not head:
        return text.rstrip("\n") + f"\n\n[{section}]\n{key} = {literal}\n"
    nxt = re.search(r"^\[", text[head.end():], re.M)
    end = head.end() + nxt.start() if nxt else len(text)
    line = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*=[ \t]*", re.M).search(text, head.end(), end)
    if line:
        return _put_value(text, line.end(), literal)
    return text[:head.end()] + f"\n{key} = {literal}" + text[head.end():]


def update(changes, path=None):
    """Apply {(section, key): value} to config.toml. Raises ConfigError (and
    changes nothing) if the result wouldn't load or doesn't say what was
    asked. Returns the loaded new config."""
    path = os.path.expanduser(path or DEFAULT_PATH)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    for (section, key), value in changes.items():
        text = set_value(text, section, key, value)
    st = os.stat(path)
    tmp = path + ".new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if os.geteuid() == 0:
            os.chown(tmp, st.st_uid, st.st_gid)        # stays the login user's file
        try:
            cfg = load(tmp)
            with open(tmp, "rb") as f:
                raw = tomllib.load(f)
        except ConfigError as e:
            raise ConfigError(str(e).replace(tmp, path)) from None
        wrong = [f"{s}.{k}" for (s, k), v in changes.items() if raw.get(s, {}).get(k) != v]
        if wrong:
            raise ConfigError(f"{path}: couldn't set {', '.join(wrong)}")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    fd = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return cfg
