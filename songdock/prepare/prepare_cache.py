"""
prepare_cache.py - how much the cache may hold, and what it keeps.

cache_room / no_room keep the SD card under 80% full and within max_cache_gb;
KeptTracks keeps songs that left every list for the grace period (retired.json);
batch_size decides how many songs go to a docked iPod per hand-over;
last_played_at dates songs for eviction.

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import json
import logging
import os
import shutil
import time
from datetime import datetime

from prepare_common import DAY, label, write_json_atomic  # noqa: E402

log = logging.getLogger("dock_prepare")   # one logger for the whole prepare job
MAX_DISK_FRACTION = 0.80     # keep the SD card under 80% full (CLAUDE.md)
MIN_FREE_FOR_KEPT = 0.25     # below 25% free, kept (removed) tracks go first


def dir_bytes(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


MAX_FILE_SHARE = 0.5         # a song may use at most half the room the cache can have


def cache_room(cache_dir, max_bytes, disk_usage=shutil.disk_usage):
    """The most the cache can ever hold: max_cache_gb, or what keeping the
    SD card under 80% full leaves once everything else on it is counted,
    whichever is less. A song being converted reserves twice its size, so
    one of up to half this always fits in an emptied cache."""
    usage = disk_usage(cache_dir)
    others = usage.used - dir_bytes(cache_dir)
    return max(0, min(max_bytes, MAX_DISK_FRACTION * usage.total - others))


def no_room(cache_dir, need, max_bytes, disk_usage=shutil.disk_usage):
    """Return why `need` more bytes won't fit, or None if they will."""
    if dir_bytes(cache_dir) + need > max_bytes:
        return "cache limit (max_cache_gb) reached"
    usage = disk_usage(cache_dir)
    if (usage.used + need) / usage.total > MAX_DISK_FRACTION:
        return "SD card would be over 80% full"
    return None


# --------------------------------------------------------------- prepare ----
class KeptTracks:
    """Tracks that left every target but stay cached for the grace period
    (removal_grace_days), in case they're re-added. Stored in retired.json:
    {cache file name: {"since": epoch, **its last manifest entry}}.
    They're not in the plan, so the next sync still removes them from the
    player; re-adding one within the grace period reuses the file."""

    def __init__(self, cache_dir, tracks_dir, clock=time.time):
        self.path = os.path.join(cache_dir, "retired.json")
        self.tracks_dir = tracks_dir
        self.clock = clock
        try:
            with open(self.path) as f:
                self.items = json.load(f)
        except (OSError, ValueError):
            self.items = {}
        self.dirty = False

    def keep(self, name, entry):
        if name not in self.items:
            self.items[name] = {**(entry or {}), "since": self.clock()}
            self.dirty = True
            return True
        return False

    def reuse(self, name):
        if self.items.pop(name, None) is not None:
            self.dirty = True
            return True
        return False

    def drop(self, name, why):
        info = self.items.pop(name, {})
        self.dirty = True
        path = os.path.join(self.tracks_dir, name)
        if os.path.exists(path):
            os.remove(path)
        log.info("Deleting kept track (%s): %s - %s", why, info.get("artist"),
                 info.get("title") or name)

    def oldest(self):
        return min(self.items, key=lambda n: self.items[n]["since"]) if self.items else None

    def expire(self, grace_days):
        for name in sorted(self.items, key=lambda n: self.items[n]["since"]):
            if self.clock() - self.items[name]["since"] >= grace_days * DAY:
                self.drop(name, f"grace period of {grace_days} days over"
                          if grace_days else "no grace period")

    def save(self):
        if self.dirty:
            write_json_atomic(self.path, self.items)
            self.dirty = False


# sync_batch_size = "auto": about BATCH_GROUPS hand-overs per run, each at
# least BATCH_MIN and at most BATCH_MAX tracks (user's rule, 2026-10-26).
# Every hand-over rewrites the whole plan (~21 MB at 40,000 tracks) and the
# sync re-reads it: a few hundred per run at most. Smaller batches start
# copying sooner and leave less to copy once conversion ends.
BATCH_GROUPS, BATCH_MIN, BATCH_MAX = 20, 25, 500


def batch_size(setting, count, cores):
    """Tracks per hand-over for a run preparing `count` tracks (0 = none:
    one core, where a sync would only slow conversion, or turned off)."""
    if cores < 2:
        return 0
    if setting == "auto":
        return min(BATCH_MAX, max(BATCH_MIN, -(-count // BATCH_GROUPS)))
    return int(setting or 0)


def last_played_at(track, plays):
    """When a song was last played (epoch; 0 = never): Navidrome's date or
    the dock's own record of plays, whichever is later."""
    played = plays.get(track["id"]) or 0
    try:
        when = datetime.fromisoformat((track.get("played") or "").replace("Z", "+00:00"))
        return max(played, when.timestamp())
    except ValueError:
        return played


def retire_unwanted(kept, to_remove, wanted, previous, tracks_dir, cache_dir, grace,
                    disk_usage):
    """Cache files no song wants any more: an old format of a still-wanted song goes
    at once; a song that left every target is kept `grace` days in case it's re-added
    (KeptTracks), and sooner if the SD card is short of space. Songs re-added within
    the grace period reuse their file. Returns how many were reused (they still have
    to reach the players)."""
    prev_entries = {t["file"].split("/", 1)[-1]: t for t in previous.get("tracks", [])}
    wanted_stems = {os.path.splitext(n)[0] for n in wanted}
    for name in to_remove:
        if os.path.splitext(name)[0] in wanted_stems and name not in kept.items:
            # Same song, old format (e.g. .m4a after switching to MP3): it'll
            # never be reused, so no grace period.
            os.remove(os.path.join(tracks_dir, name))
            log.info("Deleted old format of a still-wanted track: %s", name)
            continue
        entry = prev_entries.get(name)
        if kept.keep(name, entry) and grace:
            log.info("No longer targeted, kept %d days in case it's re-added: %s - %s",
                     grace, (entry or {}).get("artist"), (entry or {}).get("title") or name)
    reused = 0             # re-added songs whose cached file is reused: no conversion,
    for name in wanted:    # but they still have to reach the iPod (PREPARE & SYNC total)
        if kept.reuse(name):
            reused += 1
            log.info("Re-added within the grace period, reusing: %s", label(wanted[name]))
    kept.expire(grace)
    while kept.items:
        usage = disk_usage(cache_dir)
        if usage.free / usage.total >= MIN_FREE_FOR_KEPT:
            break
        kept.drop(kept.oldest(), "SD card below 25% free")
    kept.save()
    return reused
