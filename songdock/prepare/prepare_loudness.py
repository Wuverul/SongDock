"""
prepare_loudness.py - keeping MP3s from clipping.

Loud masters made into MP3 decode above full scale, which a player clips. Each
MP3 is measured once (decoded_peak) and lowered with mp3gain in exact 1.5 dB steps
without re-encoding (steps_needed, lower), one amount per album (album_key). The
amount is part of the file's encoding label ("mp3 v0 -1.5dB": gain_label,
base_label, label_steps). AAC files that would clip are made into MP3s (loud_aac).

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import math
import re
import subprocess

from prepare_common import PrepareError  # noqa: E402
from prepare_formats import AAC_SUFFIXES  # noqa: E402


# No clipping (user, 2026-11-04: "We should absolutely be encoding in ways that
# don't clip"). A loud master made into an MP3 decodes above full scale, and the
# player clips it: 33 of 40 sampled songs did, up to +3 dB (Venjent - Chipshop
# Chewsday). Every MP3 in the cache is measured once at full level, and lowered
# without re-encoding (mp3gain: the gain field of each frame, 1.5 dB steps,
# exact and lossless) just enough not to clip. A whole album gets the same
# steps, those of its loudest song (user: albums with deliberately quiet parts
# must keep them), and an album's steps only ever grow, so it stays even. A
# lowered song's encoding says so ("mp3 v0 -1.5dB"), so players swap it.
MP3GAIN = "mp3gain"
GAIN_STEP = 1.50515      # dB per mp3gain step: 2 ** (1/4) in amplitude
CLIP_CEILING = -0.2      # dBFS: a decoded peak above this would clip on a player


def loud_aac(entries):
    """IDs of AAC sources to make into MP3s, from plan entries: those measured
    above CLIP_CEILING, and those already made into MP3s (their MP3's peak may
    measure a little lower; this keeps them from flipping back)."""
    return {e["id"] for e in entries
            if (e.get("source_suffix") or "").lower() in AAC_SUFFIXES
            and ((e.get("peak") is not None and e["peak"] > CLIP_CEILING)
                 or (e.get("encoding") or "").startswith("mp3 "))}


def decoded_peak(path):
    """The highest sample of `path` decoded to floating point, in dBFS (above
    0 = clipping on a player). Streams: about 3 s for a song on a Pi Zero 2 W.
    ffmpeg prints the file's tags here, as they are: errors="replace", or a tag
    that isn't UTF-8 fails the song (Virtual Riot - We're Not Alone, 2026-11-25)."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", path,
                        "-map", "0:a", "-af", "aformat=sample_fmts=flt,astats="
                        "measure_perchannel=none:measure_overall=Peak_level",
                        "-f", "null", "-"], capture_output=True, text=True,
                       errors="replace", timeout=600)
    found = re.findall(r"Peak level dB: (-?[\d.]+|-?inf)", r.stderr)
    if r.returncode or not found:
        raise PrepareError(f"couldn't measure the peak: {r.stderr.strip()[-200:]}")
    return float(found[-1])


def steps_needed(peak):
    """mp3gain steps that bring a song peaking at `peak` dBFS (at full level)
    under CLIP_CEILING."""
    return 0 if peak <= CLIP_CEILING else math.ceil((peak - CLIP_CEILING) / GAIN_STEP)


def lower(path, steps):
    """Lower an MP3 by `steps` mp3gain steps, in place (no re-encoding; no
    tags added)."""
    r = subprocess.run([MP3GAIN, "-g", str(-steps), "-c", "-s", "s", path],
                       capture_output=True, text=True, errors="replace", timeout=300)
    if r.returncode:
        raise PrepareError(f"mp3gain failed: {(r.stderr or r.stdout).strip()[-200:]}")


def gain_label(base, steps):
    """A file's encoding: "mp3 v0", or "mp3 v0 -1.5dB" when lowered."""
    return f"{base} -{1.5 * steps:.1f}dB" if steps else base


def base_label(label):
    """The settings part of an encoding: "mp3 v0 -1.5dB" -> "mp3 v0"."""
    return re.sub(r" -\d+(\.\d+)?dB$", "", label) if label else label


def label_steps(label):
    """mp3gain steps in an encoding: "mp3 v0 -3.0dB" -> 2."""
    found = re.search(r" -(\d+(\.\d+)?)dB$", label or "")
    return round(float(found.group(1)) / 1.5) if found else 0


def album_key(t):
    """Which album a song's gain goes with: Navidrome's album, else its name."""
    return t.get("albumId") or ((t.get("displayAlbumArtist") or t.get("artist") or ""),
                                t.get("album") or "")
