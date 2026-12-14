"""
prepare_formats.py - what format each song is kept in, and making it.

Picks a song's format (song_format: MP3 V0 by default, ALAC for #lossless songs
with a lossless source, as-is for what the players play), names its cache file
(safe_name, output_name), checks a download is what the server said it was
(sniff_suffix, correct_formats), converts it with ffmpeg (convert, audio_options)
in parallel within the Pi's limits (resolve_workers, ConversionSlots), and fills
in missing tags (fill_missing_tags).

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading

from prepare_common import (PrepareError, fsync_file, label,  # noqa: E402
                            write_json_atomic)

log = logging.getLogger("dock_prepare")   # one logger for the whole prepare job

NATIVE_FORMATS = {"stock_ipod": {"mp3", "m4a", "aac"}}   # play without conversion

# convert_to target -> file extension. MP3 is the default: ffmpeg's built-in
# AAC encoder adds audible high-frequency artifacts (measured; see CLAUDE.md),
# and the Pi has no better AAC encoder. LAME measured clean and is ~4x faster
# on the Pi Zero.
EXTENSIONS = {"mp3": "mp3", "alac": "m4a", "aac": "m4a"}
# Only these become lossless output: a lossy source is never "upgraded"
# (user's rule, 2026-10-26). m4a isn't listed: it may be AAC, and an ALAC one
# plays as it is, unless it's hi-res (hires_alac).
LOSSLESS_SOURCES = {"flac", "wav", "aif", "aiff", "ape", "wv"}
HIRES_MIN_KBPS = 800
# Which players make a #lossless tag count, per cache format: without one,
# nobody gets files a cheap MP3 player may not play (user, 2026-10-30).
LOSSLESS_PLAYERS = {"stock_ipod": {"stock"}, "rockbox_no_flac": {"rockbox"},
                    "rockbox_basic": {"rockbox"}}


def encoding(device_cfg, target=None):
    """Short description of the current conversion settings, e.g. "mp3 v0".

    Stored per track in the manifest, so changing a setting (like
    mp3_quality) re-converts tracks made with the old one. target: the
    song's own format (song_format), else the dock's convert_to.
    """
    target = target or device_cfg["convert_to"]
    if target == "mp3":
        return f"mp3 {device_cfg['mp3_quality'].lower()}"
    if target == "aac":
        return f"aac {device_cfg['aac_bitrate']}"
    return "alac 16"          # "alac" = made before hi-res was brought down


def alac_rate(track):
    """Sample rate for a song's ALAC file: as it is up to 48 kHz, else the
    rate it's a multiple of (96 -> 48, 88.2 -> 44.1). Unknown = 44.1."""
    rate = int(track.get("samplingRate") or 0)
    if not rate:
        return 44100
    if rate <= 48000:
        return rate
    return 44100 if rate % 44100 == 0 else 48000


def probe_audio(path):
    """{"samplingRate", "bitDepth"} of a file's audio, read by ffprobe, for servers
    that don't say (Aurral). {} if it can't tell."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                            "-show_entries", "stream=sample_rate,bits_per_raw_sample,"
                            "bits_per_sample", "-of", "json", path],
                           capture_output=True, text=True, timeout=60)
        stream = json.loads(r.stdout or "{}").get("streams", [{}])[0]
    except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
        return {}
    out = {}
    try:
        if int(stream.get("sample_rate") or 0):
            out["samplingRate"] = int(stream["sample_rate"])
        depth = int(stream.get("bits_per_raw_sample") or 0) or int(
            stream.get("bits_per_sample") or 0)
        if depth:
            out["bitDepth"] = depth
    except (TypeError, ValueError):
        pass
    return out


# LAME's published average bitrates for -V0 to -V9.
MP3_VBR_KBPS = (245, 225, 190, 175, 165, 130, 115, 100, 85, 65)


def estimated_size(track, target, device_cfg):
    """About how big a song's prepared file will be, before it's made. ALAC
    is about a FLAC's size at the same quality (a real 24/96 FLAC: 112 MB to
    36.6 MB, this says 37.3)."""
    size = int(track.get("size") or 0)
    if not target:
        return size
    if target == "alac":
        depth = int(track.get("bitDepth") or 0) or 16
        rate = int(track.get("samplingRate") or 0)
        return int(size * min(1, 16 / depth) * (alac_rate(track) / rate if rate else 1))
    quality = device_cfg["mp3_quality"].lower() if target == "mp3" else device_cfg["aac_bitrate"].lower()
    if quality.startswith("v"):
        kbps = MP3_VBR_KBPS[int(quality[1:])]
    else:
        kbps = int(quality.rstrip("k"))
    return int(track.get("duration") or 0) * kbps * 125


def audio_options(device_cfg, target=None, track=None):
    """ffmpeg audio options for a song's format (default: convert_to)."""
    target = target or device_cfg["convert_to"]
    if target == "mp3":
        q = device_cfg["mp3_quality"].lower()
        rate = ["-q:a", q[1:]] if q.startswith("v") else ["-b:a", q]   # VBR or CBR
        return ["-c:a", "libmp3lame", *rate,
                "-id3v2_version", "3"]          # ID3v2.3: what old iPods read
    if target == "alac":
        # Stock iPods are believed not to play ALAC above 16-bit / 48 kHz.
        # Triangular dither applies only when bits are dropped: 16-bit
        # sources stay bit-exact.
        return ["-c:a", "alac", "-af", f"aresample={alac_rate(track or {})}:osf=s16p"
                ":dither_method=triangular"]
    return ["-c:a", "aac", "-b:a", device_cfg["aac_bitrate"]]
# Ogg/Opus keep their tags on the audio stream, not in the file's global
# metadata, so ffmpeg's -map_metadata 0 drops them (2026-10-18: Leashes
# tracks reached the iPod titled by their Navidrome ID, artist unknown).
OGG_SUFFIXES = {"ogg", "oga", "opus"}
# Tags filled in from Navidrome when a prepared file has none:
# (mutagen "easy" key, Navidrome song field).
TAG_FIELDS = (("title", "title"), ("artist", "artist"), ("album", "album"),
              ("tracknumber", "track"), ("discnumber", "discNumber"), ("date", "year"))


def serves_basic_player(mode, player_kinds, previous):
    """The format mode once the dock's players are known: one cache holds one
    format per song, so a Rockbox-only dock keeps the server's formats (OGG,
    FLAC) only while no basic music player is in the list (user, 2026-10-30).
    A new player counts once its first sync finishes. player_kinds None (the
    record can't be read): as last run, so nothing swaps either way."""
    if mode not in ("rockbox", "rockbox_no_flac"):
        return mode
    basic = (previous.get("device") == "rockbox_basic" if player_kinds is None
             else "generic" in player_kinds)
    return "rockbox_basic" if basic else mode


def format_mode(device):
    """How the cache holds music, from config [device]: "stock_ipod",
    "rockbox" (as on the server) or "rockbox_no_flac" (FLAC converted,
    everything else as-is). `flac` only matters on a Rockbox-only dock:
    stock compatibility converts FLAC anyway."""
    if device["type"] == "rockbox" and not device.get("flac", True):
        return "rockbox_no_flac"
    return device["type"]


def needs_conversion(suffix, device_type):
    suffix = (suffix or "").lower()
    if device_type == "rockbox":
        return False
    if device_type == "rockbox_no_flac":
        return suffix == "flac"
    # A stock iPod, or a basic player sharing a Rockbox dock.
    return suffix not in NATIVE_FORMATS["stock_ipod"]


def hires_alac(track):
    """An .m4a stock iPods are believed not to play: ALAC over 16-bit / 48 kHz.
    Navidrome reports AAC as 16-bit, so over 48 kHz it's the bitrate that
    tells them apart: AAC never gets near HIRES_MIN_KBPS."""
    if (track.get("suffix") or "").lower() != "m4a":
        return False
    return (int(track.get("bitDepth") or 0) > 16
            or (int(track.get("samplingRate") or 0) > 48000
                and int(track.get("bitRate") or 0) >= HIRES_MIN_KBPS))


def song_format(track, device_type, convert_to, lossless=(), loud=()):
    """What a song is converted to, or None to keep the server's file.
    lossless: IDs of the songs in #lossless playlists. loud: IDs of AAC files
    that would clip (loud_aac)."""
    suffix = (track.get("suffix") or "").lower()
    if device_type == "stock_ipod" and hires_alac(track):
        return "alac"
    source_lossless = suffix in LOSSLESS_SOURCES
    if track["id"] in lossless and source_lossless:
        return "alac" if device_type == "stock_ipod" else None    # Rockbox plays FLAC
    if not needs_conversion(suffix, device_type):
        # An AAC that clips becomes an MP3, which mp3gain can lower (nothing
        # lowers an AAC without re-encoding it anyway).
        return "mp3" if suffix in AAC_SUFFIXES and track["id"] in loud else None
    if convert_to == "alac" and (not source_lossless or device_type == "rockbox_basic"):
        return "mp3"
    return convert_to


MAX_NAME = 230        # cache file names: room for the temp names' prefixes and suffixes
                      # within ext4's 255 bytes (Errno 36 on Aurral's longest IDs)


def safe_name(song_id, ext):
    """A cache file name for a song ID: its letters and digits as they are, or, for
    an ID too long for a file name, the start of it plus a hash of the whole (IDs
    that fit keep the names they always had)."""
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", song_id)
    if len(safe) + 1 + len(ext) > MAX_NAME:
        digest = hashlib.sha1(song_id.encode("utf-8")).hexdigest()[:16]
        safe = f"{safe[:MAX_NAME - 2 - len(ext) - len(digest)]}_{digest}"
    return f"{safe}.{ext}"


def output_name(track, target):
    """The cache file for a song; target from song_format."""
    suffix = (track.get("suffix") or "bin").lower()
    ext = EXTENSIONS[target] if target else suffix
    return safe_name(track["id"], ext)


# What a downloaded file really is: a server may list a song in one format and send
# another (Aurral, 2026-11-26: two songs listed as MP3 came as FLAC, after it got
# better copies, and mp3gain refused them).
FORMATS_FILE = "formats.json"     # cache/: {song id: the format really sent}
_FAMILIES = {"m4a": "mp4", "mp4": "mp4", "m4b": "mp4", "aac": "mp4", "alac": "mp4",
             "ogg": "ogg", "oga": "ogg", "opus": "ogg"}


def format_family(suffix):
    s = (suffix or "").lower()
    return _FAMILIES.get(s, s)


def sniff_suffix(path):
    """The format a file's first bytes say it is (flac, mp3, m4a, ogg, wav), or None.
    An ID3v2 tag in front is skipped (several, if stacked): FLAC files can carry one
    too (2026-12-13: NOFX - Don't Call Me White, listed as FLAC, was taken for an MP3
    and would have reached the iPod as FLAC in an .mp3)."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            for _ in range(4):
                if head[:3] != b"ID3" or len(head) < 10:
                    break
                size = (head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | \
                    (head[8] & 0x7F) << 7 | (head[9] & 0x7F)
                f.seek(f.tell() - len(head) + 10 + size + (10 if head[5] & 0x10 else 0))
                after = f.read(64)
                if not after:
                    return "mp3"               # a tag and nothing after: as before
                head = after
    except OSError:
        return None
    if head[:4] == b"fLaC":
        return "flac"
    if head[4:8] == b"ftyp":
        return "m4a"
    if head[:4] == b"OggS":
        return "opus" if b"OpusHead" in head else "ogg"
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0
                              and head[1] & 0x06):        # an MPEG audio frame, not AAC
        return "mp3"
    return None


def correct_formats(targets, cache_dir, dry_run=False):
    """Songs a download showed to be another format than listed (FORMATS_FILE) get
    their real one, so they're converted as they should be. A song the server now
    lists right, or that left the targets, is forgotten."""
    path = os.path.join(cache_dir, FORMATS_FILE)
    try:
        with open(path) as f:
            known = json.load(f)
    except (OSError, ValueError):
        return
    kept = {}
    for t in targets:
        real = known.get(t["id"])
        if real and format_family(real) != format_family(t.get("suffix")):
            t["suffix"] = real
            kept[t["id"]] = real
    if kept != known and not dry_run:
        write_json_atomic(path, kept)


# --------------------------------------------------------------- workers ----
HOT_C = 75.0               # above this, convert one track at a time until it cools


def resolve_workers(setting="auto", cpu_count=None):
    """How many conversions to run at once.

    "auto" = cores - 1 (at least 1): 1 on a Pi Zero W, 3 on a Pi Zero 2 W.
    Worked out every run, so moving the SD card to another board just works.
    The spare core's worth is for the sync, the screen, and the system;
    nice 19 means a sync still wins the CPU whenever it needs it.
    """
    if setting in (None, "auto"):
        return max(1, (cpu_count or os.cpu_count() or 1) - 1)
    return max(1, int(setting))


def cpu_temp():
    """SoC temperature in degrees C, or None if unknown (e.g. not a Pi)."""
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return int(f.read().strip()) / 1000
    except (OSError, ValueError):
        return None


class ConversionSlots:
    """Lets at most `limit` conversions run at once; only one while the Pi is
    hot (multi-core boards in an enclosure can reach thermal throttling)."""

    def __init__(self, limit, temp=cpu_temp, recheck=10):
        self.limit, self.temp, self.recheck = limit, temp, recheck
        self.active = 0
        self.cond = threading.Condition()
        self.warned_hot = False

    def __enter__(self):
        with self.cond:
            while True:
                t = self.temp()
                hot = t is not None and t >= HOT_C
                if hot and not self.warned_hot:
                    log.warning("Pi is at %.0f C: converting one track at a time", t)
                    self.warned_hot = True
                if self.active < (1 if hot else self.limit):
                    self.active += 1
                    return self
                self.cond.wait(timeout=self.recheck)   # re-check the temperature

    def __exit__(self, *exc):
        with self.cond:
            self.active -= 1
            self.cond.notify_all()


def convert(src, dst, options, duration=None):
    """FLAC (or other) -> another format (ffmpeg audio `options`), keeping
    tags and cover art.

    If the cover art can't be carried over, retries without it rather than
    failing the track.
    """
    from_stream = os.path.splitext(src)[1].lstrip(".").lower() in OGG_SUFFIXES
    base = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", src, *options, "-map_metadata", "0:s:a:0" if from_stream else "0"]
    attempts = [(["-c:v", "copy", "-disposition:v", "attached_pic"], "with cover art"),
                (["-vn"], "without cover art")]
    timeout = max(600, int(duration or 0) * 10)    # the Pi Zero is slow
    for extra, how in attempts:
        try:
            r = subprocess.run(base + extra + [dst], capture_output=True,
                               text=True, errors="replace", timeout=timeout)
        except FileNotFoundError:
            raise PrepareError("ffmpeg isn't installed (sudo apt install ffmpeg)") from None
        if r.returncode == 0:
            return
        log.warning("ffmpeg failed %s: %s", how, r.stderr.strip()[-400:])
    raise PrepareError("conversion failed")


#
# AAC files kept as they are clip too (2026-11-12: Vulpey - Sever, a 256 kbps
# AAC made by ffmpeg, decodes to +4.2 dBFS and crackled on the iPod from its
# first second). AAC has no mp3gain: aacgain isn't in Debian. So each is
# measured once too, and one that would clip is converted to MP3 (from the
# decoded floats, which keep the peaks) and lowered like any other. A lossy to
# lossy conversion, but a small loss next to clipping. ALAC in .m4a never goes
# above full scale, so it stays as it is.
AAC_SUFFIXES = {"m4a", "aac"}


def fill_missing_tags(path, t):
    """Give a prepared file Navidrome's title/artist/album/track/disc/year
    where it has none, so the player never falls back to the file name (the
    Navidrome ID). Tags the file already has are left alone. Returns True if
    the file was changed. Needs mutagen (the venv); without it, does nothing."""
    try:
        import mutagen
        from mutagen.easyid3 import EasyID3
    except ImportError:
        return False
    audio = mutagen.File(path, easy=True)
    if audio is None:
        return False
    if audio.tags is None:
        audio.add_tags()
    changed = False
    for key, field in TAG_FIELDS:
        value = t.get(field)
        if value and not audio.tags.get(key):
            audio.tags[key] = str(value)
            changed = True
    if changed:
        if isinstance(audio.tags, EasyID3):
            audio.save(v2_version=3)       # ID3v2.3: what old iPods read
        else:
            audio.save()
    return changed


def fill_ogg_tags(wanted, existing, missing_names, tracks_dir, tmp_dir):
    """Cached files made from Ogg/Opus before tags were read from the audio stream have
    no title or artist: fill them in from the server (only those files are checked,
    and each is written only if incomplete)."""
    # Ogg/Opus-sourced tracks converted before tags were read from the audio
    # stream have no title/artist: fill them in from Navidrome (cheap; only
    # these few files are checked, and each is written only if incomplete).
    for name, t in wanted.items():
        if (name in existing and name not in missing_names
                and (t.get("suffix") or "").lower() in OGG_SUFFIXES):
            tmp = os.path.join(tmp_dir, f"tags-{name}")
            try:
                shutil.copy2(os.path.join(tracks_dir, name), tmp)
                if fill_missing_tags(tmp, t):
                    fsync_file(tmp)
                    os.replace(tmp, os.path.join(tracks_dir, name))
                    log.info("Filled in missing tags from the server: %s", label(t))
            except Exception:
                log.exception("Couldn't check the tags of %s (left as is)", label(t))
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
