"""
prepare_common.py - small pieces every part of the prepare job uses: its errors
(PrepareError, and HeldBack / WrongFormat built on it), atomic file writes, reading
the plan (manifest.json), fsync, and a song's label for the log.

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import json
import os

DAY = 86400


class PrepareError(Exception):
    pass


class HeldBack(PrepareError):
    """The server's answer looks like a library being rescanned (check_shrink): the run
    stops with nothing changed. Not a failure: it says so and waits."""


class WrongFormat(PrepareError):
    """A download wasn't the format the server listed (see sniff_suffix)."""


def unique_ids(songs):
    seen, ids = set(), []
    for s in songs:
        if s["id"] not in seen:
            seen.add(s["id"])
            ids.append(s["id"])
    return ids
SAME_LENGTH = 2              # seconds: copies of one recording are this close


def label(track):
    return f"{track.get('artist') or 'Unknown'} - {track.get('title') or track['id']}"


def write_bytes_atomic(path, data):
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def fsync_file(path):
    """Make sure a file's data is on the SD card before we rename it."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json_atomic(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_manifest(cache_dir):
    try:
        with open(os.path.join(cache_dir, "manifest.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}
