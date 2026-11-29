"""
prepare_guards.py - not mistaking a server's hiccup for a change of mind.

keep_unreadable_playlists keeps a playlist the server lists but can't return;
check_shrink holds the run (HeldBack) when the answer looks like a library half-way
through a rescan; follow_new_ids follows songs the server gave new IDs (a re-index,
another server) so their files, plays and history carry over instead of being
fetched and copied again (match_new_ids, match_renamed).

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import json
import logging
import os
import re
import time
import unicodedata
from collections import Counter

from prepare_common import HeldBack, SAME_LENGTH, write_json_atomic  # noqa: E402
from prepare_formats import safe_name  # noqa: E402

log = logging.getLogger("dock_prepare")   # one logger for the whole prepare job


SHRINK_SHARE = 0.5         # more than this share of the last plan gone at once...
SHRINK_MIN = 100           # ...from a plan at least this big, looks like a rescan
SHRINK_HOLD = 24 * 3600    # still so after this long: taken as a real change
SHRINK_FILE = "shrink.json"   # cache/: since when, and why (musicdock-status shows it)


def keep_unreadable_playlists(previous, targets, playlists):
    """A playlist that says it has songs but returns none can't be read on the server
    right now, rather than being empty (2026-11-27: Aurral after a permissions change:
    New to You listed 30 songs and returned none, while the library could be browsed
    but not played). It keeps its last known songs (`song_ids`, marked "unreadable"),
    and those not otherwise targeted stay in the plan as skipped, so no player loses
    them and their cached files stay. Everything else in the run carries on. Returns
    the last plan's entries for the songs kept this way."""
    unreadable = [p for p in playlists if p.get("listed") and not p.get("song_ids")]
    if not unreadable:
        return []
    by_id = {p.get("id"): p for p in previous.get("playlists", []) if p.get("id")}
    by_target = {p["target"]: p for p in previous.get("playlists", [])}
    entries = {e["id"]: e for key in ("tracks", "on_player", "skipped")
               for e in previous.get(key, [])}
    targeted = {t["id"] for t in targets}
    held, seen = [], set()
    for p in unreadable:
        p["unreadable"] = True
        before = by_id.get(p.get("id")) or by_target.get(p["target"]) or {}
        p["song_ids"] = list(before.get("song_ids") or [])
        for song_id in p["song_ids"]:
            if song_id not in targeted and song_id not in seen and song_id in entries:
                seen.add(song_id)
                held.append(entries[song_id])
    log.warning("%d playlist(s) say they have songs but the server returns none (%s): "
                "kept as they were (%d song(s)) until it can be read again", len(unreadable),
                ", ".join(p["name"] for p in unreadable[:3]) + (", ..." if len(unreadable) > 3
                                                                else ""), len(held))
    return held


def check_shrink(previous, targets, playlists, cache_dir, clock=time.time, dry_run=False,
                 kept=()):
    """Stop (HeldBack) when the server's answer looks like a library half-way through a
    rescan rather than a change of mind (2026-11-26: Navidrome rescanning after its music
    folders changed listed every playlist with its song count but returned no songs, and
    no favorites; the plan would have taken everything off a docked iPod): more than
    SHRINK_SHARE of the songs planned last time are gone at once. `kept`: songs kept for
    playlists that can't be read (keep_unreadable_playlists), which count as there.
    Nothing changes while it holds. A rescan ends within hours; the same answer still
    there after SHRINK_HOLD is taken as meant, and the run carries on. Called after new
    IDs are followed, so a move to another server, which keeps the songs, passes."""
    reasons = []
    before = {t["id"] for key in ("tracks", "on_player", "skipped")
              for t in previous.get(key, [])}
    gone = len(before - {t["id"] for t in targets} - set(kept))
    if len(before) >= SHRINK_MIN and gone > SHRINK_SHARE * len(before):
        reasons.append(f"{gone} of the {len(before)} songs planned last time are gone")
    path = os.path.join(cache_dir, SHRINK_FILE)
    if not reasons:
        if os.path.exists(path) and not dry_run:
            os.remove(path)
        return
    try:
        with open(path) as f:
            since = float(json.load(f)["since"])
    except (OSError, ValueError, KeyError, TypeError):
        since = clock()
    if not dry_run:
        write_json_atomic(path, {"since": since, "until": since + SHRINK_HOLD,
                                 "why": reasons})
    if clock() - since >= SHRINK_HOLD:
        log.warning("Still so after %d hours (%s): taken as a real change, carrying on",
                    SHRINK_HOLD // 3600, "; ".join(reasons))
        return
    until = time.strftime("%a %H:%M", time.localtime(since + SHRINK_HOLD))
    raise HeldBack(f"nothing changed: {'; '.join(reasons)}. A server rescanning its "
                   f"library looks like this; if it's still so at {until}, the dock takes "
                   f"it as a real change and carries on")


def song_identity(e):
    """What still says "the same song" when Navidrome hands out new IDs: (by its
    MusicBrainz recording, by its names, by artist and title alone), each with the
    length. The last also follows a song whose kept copy moved to another edition
    of its album (2026-11-04: 32 songs on two-edition albums, whose recording IDs
    can differ too). Plan entries and Navidrome songs both work (their disc fields
    differ)."""
    def norm(x):
        return re.sub(r"\s+", " ", str(x or "")).strip().casefold()
    length = int(e.get("duration") or 0)
    mbid = e.get("mbid") or e.get("musicBrainzId")
    disc = e.get("disc") if "disc" in e else e.get("discNumber")
    return (("mbid", mbid.lower(), length) if mbid else None,
            ("name", norm(e.get("artist")), norm(e.get("title")),
             norm(e.get("folder_album") or e.get("album")), int(e.get("track") or 0),
             int(disc or 0), length),
            ("loose", norm(e.get("artist")), norm(e.get("title")), length))


def match_new_ids(earlier, targets, sources=None):
    """{old id: new id} for songs the plan had that Navidrome now lists under
    another ID (a re-index, e.g. after an update: 2026-11-04, 3,572 songs). By
    recording first, then by names; only one-to-one matches, so two songs that
    look alike are never confused (by any of the three), except copies alike in
    every named field, which are paired up."""
    now = {t["id"] for t in targets}
    before = {e["id"] for e in earlier}
    gone = {e["id"]: e for e in earlier if e["id"] not in now}
    new = {t["id"]: t for t in targets if t["id"] not in before}
    mapping = {}

    def close(old_id, new_id):
        return abs(int(gone[old_id].get("duration") or 0)
                   - int(new[new_id].get("duration") or 0)) <= SAME_LENGTH

    # Exact lengths first; then the same keys without the length, lengths within
    # SAME_LENGTH: another server rounds them its own way (Aurral, 2026-11-25: 140
    # of 299 songs a second longer than Navidrome said, so half the library looked new).
    for exact in (True, False):
        for which in (0, 1, 2):
            olds, news = {}, {}
            for i, e in gone.items():
                key = song_identity(e)[which]
                if i not in mapping and key:
                    olds.setdefault(key if exact else key[:-1], []).append(i)
            taken = set(mapping.values())
            for i, t in new.items():
                key = song_identity(t)[which]
                if i not in taken and key:
                    news.setdefault(key if exact else key[:-1], []).append(i)
            for key, ids in olds.items():
                found = news.get(key, ())
                if len(ids) == 1 and len(found) == 1:
                    if exact or close(ids[0], found[0]):
                        mapping[ids[0]] = found[0]
                elif which == 1 and len(ids) == len(found):
                    # Copies alike in every field (two editions of one album, both
                    # selected: Nightwish's Dark Passion Play, 2026-11-04): any pairing
                    # is the same.
                    pairs = list(zip(sorted(ids), sorted(found)))
                    if exact or all(close(a, b) for a, b in pairs):
                        mapping.update(pairs)
    mapping.update(match_renamed(gone, new, mapping, sources))
    return mapping


NOT_TITLE_WORDS = {"feat", "ft", "featuring"}


def _words(text):
    """A name's words, case and punctuation aside ("You’ve" = "You've", "J‐Man" = "J-Man")."""
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", str(text or "")).casefold())


def match_renamed(gone, new, mapping, sources=None):
    """The last pass of match_new_ids: songs a server renamed when it gave them new
    IDs (Aurral, 2026-11-26, matching songs to MusicBrainz: "Sam Binga - Proud feat.
    Tiffanie Malvo - Enei Remix" came back as "Sam Binga & Rider Shafique - Proud (Enei
    remix) (feat. Tiffanie Malvo)"; 20 of 21 such songs were removed and copied again).
    The same title words in any order, one artist's words all in the other's, lengths
    within SAME_LENGTH, a target in common (when both name theirs: `sources`, {new
    id: targets}, or the song's own "sources"), and one-to-one."""
    taken = set(mapping.values())
    by_title = {}
    for i, t in new.items():
        if i not in taken:
            key = frozenset(_words(t.get("title"))) - NOT_TITLE_WORDS
            if key:
                by_title.setdefault(key, []).append(i)

    def same_names(e, t):
        a, b = set(_words(e.get("artist"))), set(_words(t.get("artist")))
        return bool(a and b and (a <= b or b <= a))

    def confirmed(e, t):
        if abs(int(e.get("duration") or 0) - int(t.get("duration") or 0)) > SAME_LENGTH:
            return False
        sources_e = set(e.get("sources") or ())
        sources_t = set((sources or {}).get(t["id"]) or t.get("sources") or ())
        return not (sources_e and sources_t) or bool(sources_e & sources_t)

    # The names must pick out one song on each side by themselves; the length and the
    # list only confirm it. Two songs of one name (a studio and a live take) are never
    # told apart by their lengths here.
    found = {}
    for i, e in gone.items():
        if i in mapping:
            continue
        key = frozenset(_words(e.get("title"))) - NOT_TITLE_WORDS
        found[i] = [j for j in by_title.get(key, ()) if same_names(e, new[j])]
    wanted = Counter(j for js in found.values() for j in js)
    return {i: js[0] for i, js in found.items()
            if len(js) == 1 and wanted[js[0]] == 1 and confirmed(gone[i], new[js[0]])}


def follow_new_ids(previous, targets, cache_dir, rename_fn=None, dry_run=False,
                   sources=None, still=()):
    """Songs Navidrome re-numbered keep their cache files (converted, lowered)
    and, through rename_fn(mapping) (Record.rename_songs), everything
    the record knows, so nothing is fetched or copied to a player again and no
    play count is lost. Changes `previous` (the last plan) to the new IDs too.
    `still`: songs kept as they were (a playlist the server can't read): not gone,
    so never matched to another song. Returns the mapping."""
    still = set(still)
    retired_path = os.path.join(cache_dir, "retired.json")
    try:
        with open(retired_path) as f:
            retired = json.load(f)
    except (OSError, ValueError):
        retired = {}
    files = {}                                    # song id -> its cache file name
    earlier = {}
    for name, e in retired.items():
        if e.get("id"):
            files[e["id"]], earlier[e["id"]] = name, e
    for e in previous.get("tracks", []) + previous.get("on_player", []):
        earlier[e["id"]] = e
        if e.get("file"):
            files[e["id"]] = e["file"].split("/", 1)[-1]
    mapping = match_new_ids([e for i, e in earlier.items() if i not in still], targets,
                            sources)
    now = {t["id"] for t in targets}
    lost = [e for i, e in earlier.items()
            if i not in now and i not in mapping and i not in still]
    if mapping and lost:
        # Gone without a match: really left the library, or changed beyond recognition.
        log.info("%d song(s) gone from the server without a match under a new ID, e.g. %s",
                 len(lost), "; ".join(f"{e.get('artist')} - {e.get('title')} "
                                      f"({e.get('album')}, {e.get('duration')} s)" for e in lost[:8]))
    if not mapping:
        return {}
    if dry_run:
        log.info("  would follow %d songs the server gave new IDs (no fetching or copying)",
                 len(mapping))
        return {}
    tracks_dir = os.path.join(cache_dir, "tracks")
    moved = 0
    for old, new in mapping.items():
        name = files.get(old)
        if not name:
            continue
        path = os.path.join(tracks_dir, name)
        new_name = safe_name(new, os.path.splitext(name)[1].lstrip("."))
        if os.path.exists(path):
            os.replace(path, os.path.join(tracks_dir, new_name))   # over a fresh download too
            moved += 1
        retired.pop(name, None)
        e = earlier[old]
        if e not in previous.get("tracks", []) + previous.get("on_player", []):
            previous.setdefault("tracks", []).append(e)    # set aside earlier: in use again
        e["file"] = f"tracks/{new_name}"
    for e in previous.get("tracks", []) + previous.get("on_player", []) + previous.get("skipped", []):
        e["id"] = mapping.get(e["id"], e["id"])
    for pl in previous.get("playlists", []):
        pl["song_ids"] = [mapping.get(n, n) for n in pl.get("song_ids", [])]
    write_json_atomic(retired_path, retired)
    try:                                          # songs found coming back (played_again)
        with open(os.path.join(cache_dir, "coming_back.json")) as f:
            back = json.load(f)
        write_json_atomic(os.path.join(cache_dir, "coming_back.json"),
                          [mapping.get(k, k) for k in back])
    except (OSError, ValueError):
        pass
    changed = rename_fn(mapping) if rename_fn else 0
    # The plan on disk follows at once (2026-11-25, the move to Aurral): the record now
    # has the new IDs, and a sync before this run wrote its next plan compared them with
    # the old plan's - 6,967 songs would have looked gone and been removed from the iPod.
    # After the record: a crash between the two leaves the old plan, and the next run
    # follows again (the record's rename is then a no-op).
    if rename_fn and previous.get("tracks") is not None:
        write_json_atomic(os.path.join(cache_dir, "manifest.json"), previous)
    log.warning("The server gave %d songs new IDs (a re-index after an update, or another "
                "server): followed them; %d cache files kept, %d record rows updated, "
                "nothing fetched or copied again", len(mapping), moved, changed or 0)
    return mapping
