"""
prepare_covers.py - album covers in the cached files.

Oversized embedded covers are shrunk to a 600 px JPEG (shrink_cover); a file with
none gets the server's (add_server_cover). Each song shows its album's cover from
the server (album_art: fetched once into cache/covers/, a few re-checked each run),
embedded once (carries_cover, embed_cover). Tags only: the audio is never touched.

Part of the prepare job (jobs/dock_prepare.py); see songdock/prepare/README.md.
"""

import hashlib
import json
import logging
import math
import os
import shutil
import time

from subsonic import SubsonicError  # noqa: E402
from prepare_common import (fsync_file, label, write_bytes_atomic,  # noqa: E402
                            write_json_atomic)

log = logging.getLogger("dock_prepare")   # one logger for the whole prepare job


# ----------------------------------------------------------------- files ----
COVER_MAX = 600            # px. The Nano's largest thumbnail is 240px; keep margin
COVER_MAX_BYTES = 300_000  # for other players (e.g. Rockbox's cover.jpg).
# Decoding a cover takes ~10 bytes per pixel (a 4000x4000 cover peaked at
# 153 MB on a Pi Zero, 2026-10-16). One too big to decode safely - a huge
# PNG; JPEGs are decoded at reduced scale - is removed instead, and the
# file gets Navidrome's 600 px cover, which looks the same on the iPod. A
# quarter of the RAM: up to three conversions may decode covers at once.
COVER_DECODE_SHARE = 0.25
COVER_BYTES_PER_PIXEL = 10


def max_cover_pixels():
    try:
        ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError, AttributeError):
        ram = 512e6
    return int(ram * COVER_DECODE_SHARE / COVER_BYTES_PER_PIXEL)
_warned_no_cover_tools = False


def shrink_cover(path, cache=None):
    """Replace an oversized embedded cover with a <=COVER_MAX JPEG.

    Only the tag block changes (mutagen rewrites tags in place); the audio
    data is untouched. Big covers made every track take 30-90 s to add to
    the iPod on a Pi Zero (pygpod resizes the art per track) and wasted
    megabytes per track. `cache` maps a cover's hash to its replacement, so
    an album's shared cover is decoded once.

    Returns "none" (no cover, or one too big to decode safely, now
    removed: the caller then adds Navidrome's), "kept" (already small),
    "shrunk", or "unchecked" (mutagen/Pillow not available - run under the
    venv).
    """
    global _warned_no_cover_tools
    try:
        import hashlib
        import io
        from mutagen.flac import FLAC, Picture
        from mutagen.id3 import APIC, ID3, ID3NoHeaderError
        from mutagen.mp4 import MP4, MP4Cover
        from PIL import Image
    except ImportError:
        if not _warned_no_cover_tools:
            log.warning("mutagen/Pillow missing: covers not shrunk (run with the venv, /opt/songdock/venv)")
            _warned_no_cover_tools = True
        return "unchecked"

    def smaller(data):
        """Replacement JPEG bytes, None if the cover is already fine, or
        False if it's too big to decode here (remove it)."""
        key = hashlib.sha1(data).hexdigest()
        if cache is not None and key in cache:
            return cache[key]
        im = Image.open(io.BytesIO(data))          # reads the header only
        if (max(im.size) <= COVER_MAX and len(data) <= COVER_MAX_BYTES
                and im.format == "JPEG"):
            new = None
        else:
            im.draft("RGB", (COVER_MAX, COVER_MAX))   # JPEG: decode at reduced scale
            width, height = im.size
            if width * height > max_cover_pixels():
                log.info("Cover too big to decode here (%dx%d): using the server's instead",
                         width, height)
                new = False
                if cache is not None:
                    cache[key] = new
                return new
            im = im.convert("RGB")
            im.thumbnail((COVER_MAX, COVER_MAX), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90, optimize=True, progressive=False)
            new = buf.getvalue()
        if cache is not None:
            cache[key] = new
        return new

    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            return "none"
        pics = tags.getall("APIC")
        if not pics:
            return "none"
        front = next((p for p in pics if p.type == 3), pics[0])
        new = smaller(front.data)
        if new is False:
            tags.delall("APIC")
            tags.save(path, v2_version=3)
            return "none"
        if new is None and len(pics) == 1:
            return "kept"
        tags.delall("APIC")                         # keep one cover, not several
        tags.add(APIC(encoding=3, mime="image/jpeg" if new else front.mime,
                      type=3, desc="", data=new or front.data))
        tags.save(path, v2_version=3)
        return "shrunk" if new else "kept"
    if ext in (".m4a", ".mp4"):
        f = MP4(path)
        covers = (f.tags or {}).get("covr")
        if not covers:
            return "none"
        new = smaller(bytes(covers[0]))
        if new is False:
            del f.tags["covr"]
            f.save()
            return "none"
        if new is None and len(covers) == 1:
            return "kept"
        f.tags["covr"] = [MP4Cover(new, imageformat=MP4Cover.FORMAT_JPEG)] if new else covers[:1]
        f.save()
        return "shrunk" if new else "kept"
    if ext == ".flac":
        f = FLAC(path)
        if not f.pictures:
            return "none"
        front = next((p for p in f.pictures if p.type == 3), f.pictures[0])
        new = smaller(front.data)
        if new is False:
            f.clear_pictures()
            f.save()
            return "none"
        if new is None and len(f.pictures) == 1:
            return "kept"
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/jpeg" if new else front.mime, new or front.data
        f.clear_pictures()
        f.add_picture(pic)
        f.save()
        return "shrunk" if new else "kept"
    return "none"


def add_server_cover(path, t, client, images, cache=None):
    """Embed Navidrome's cover in a file that has none, then shrink it like
    any other cover.

    Navidrome also shows covers kept beside the music (e.g. a folder's
    cover.jpg), which never reach a converted file; the iPod only uses
    embedded art. `images` maps a coverArt ID to the server's image (None:
    it has none), so an album's cover is fetched once. Returns "navidrome"
    (added), "missing" (the server has no cover either) or "none" (couldn't
    tell: no mutagen, or not a format we tag). A network error is raised,
    so the track is tried again next run.
    """
    try:
        from mutagen.flac import FLAC, Picture
        from mutagen.id3 import APIC, ID3, ID3NoHeaderError
        from mutagen.mp4 import MP4, MP4Cover
    except ImportError:
        return "none"
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".mp3", ".m4a", ".mp4", ".flac"):
        return "none"
    cover_id = t.get("coverArt") or t.get("albumId")
    if not cover_id:
        return "missing"
    if cover_id not in images:
        try:
            images[cover_id] = client.cover_art(cover_id, size=COVER_MAX)
        except SubsonicError as e:
            if e.network:
                raise
            images[cover_id] = None
    data = images[cover_id]
    if not data:
        return "missing"
    # Whatever the server sends (Aurral: WebP) goes in as the JPEG the iPod reads.
    data = normalize_cover(data) or data
    png = data.startswith(b"\x89PNG")
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(APIC(encoding=3, mime="image/png" if png else "image/jpeg",
                      type=3, desc="", data=data))
        tags.save(path, v2_version=3)
    elif ext == ".flac":
        f = FLAC(path)
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/png" if png else "image/jpeg", data
        f.add_picture(pic)
        f.save()
    else:
        f = MP4(path)
        if f.tags is None:
            f.add_tags()
        f.tags["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if png
                                   else MP4Cover.FORMAT_JPEG)]
        f.save()
    shrink_cover(path, cache)       # PNG or oversized -> 600px baseline JPEG
    return "navidrome"


# ---------------------------------------------------------- album art ----
# An album's songs show the album's cover (user, 2026-11-25). Aurral gives every song
# its album's coverArt, but the files it serves keep the cover of whatever release they
# came from: RAVEPOP's songs carried five covers, most of them another single's, and the
# iPod showed one of those. The server's album cover is also the one a person picks
# (Aurral lets them choose a variant). A song whose coverArt is its own (Navidrome:
# "mf-<song id>_...", the file's own art) keeps its file's cover, as before.
COVERS_DIR = "covers"          # cache/covers/<art>.jpg, the server's album covers
COVER_REFRESH_EACH_CHECK = 20  # album covers fetched again per check, stalest first,
COVER_REFRESH_SHARE = 40       # or this share of them: a changed cover shows in ~a day
COVER_NEW_PER_CHECK = 400      # covers not seen before, fetched per check


def album_cover_id(t):
    """The server's coverArt ID for a song when it's its album's cover, else None."""
    cover = t.get("coverArt")
    if not cover or not t.get("albumId") or t["id"] in cover:
        return None
    return cover


def normalize_cover(data):
    """The server's image as the dock embeds covers: a JPEG of at most COVER_MAX px
    and COVER_MAX_BYTES, kept byte for byte when it already is one, so the same image
    gives the same bytes every time. None if it can't be read (or is too big to
    decode here)."""
    import io
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        if max(im.size) <= COVER_MAX and len(data) <= COVER_MAX_BYTES and im.format == "JPEG":
            return data
        im.draft("RGB", (COVER_MAX, COVER_MAX))
        if im.size[0] * im.size[1] > max_cover_pixels():
            return None
        im = im.convert("RGB")
        im.thumbnail((COVER_MAX, COVER_MAX), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=90, optimize=True, progressive=False)
        return buf.getvalue()
    except Exception:
        return None


def cover_thumb(data):
    """A 16x16 colour thumbnail of an image's centre square (768 values), or None."""
    import io
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.draft("RGB", (64, 64))
        im = im.convert("RGB")
        w, h = im.size
        m = min(w, h)
        im = im.crop(((w - m) // 2, (h - m) // 2, (w - m) // 2 + m, (h - m) // 2 + m))
        return [v for px in im.resize((16, 16), Image.BILINEAR).getdata() for v in px]
    except Exception:
        return None


def same_picture(a, b):
    """Whether two images show the same picture. Aurral sends an album's cover from
    one source, then another: the same art at 500 or 512 px, cropped and compressed a
    little differently (2026-12-14: 12 albums went A, B, A, each time rewriting every
    cached song of the album). Measured on the dock: same art differed by at most 4.5 on
    average and no thumbnail value by over 24; Monstercat covers that differ only in
    colour and title had 0.8% or more of values off by over 24."""
    ta, tb = cover_thumb(a), cover_thumb(b)
    if not ta or not tb:
        return False
    diffs = [abs(x - y) for x, y in zip(ta, tb)]
    return sum(diffs) / len(diffs) <= 5 and sum(d > 24 for d in diffs) <= 1


COVERS_FILE = "covers.json"    # cache/covers.json: what album_art knows (not in the plan,
                               # whose times would change and rewrite it every check)


def album_art(client, songs, known, cache_dir, clock=time.time, dry_run=False):
    """({song id: art}, covers): which album cover each song shows. `art` names
    cache/covers/<art>.jpg (a hash of the image). known / covers: {coverArt ID: {"art":
    art or None (the server has none), "checked": epoch}}, kept in cache/covers.json. New IDs
    are fetched (up to COVER_NEW_PER_CHECK), and the stalest few again each check, since
    a server can't say when a cover changed. A network failure ends the fetching for
    this check; what's known stays."""
    import hashlib
    covers_dir = os.path.join(cache_dir, COVERS_DIR)
    ids = {c for c in map(album_cover_id, songs) if c}

    def on_disk(e):
        return not e.get("art") or os.path.exists(os.path.join(covers_dir, e["art"] + ".jpg"))
    kept = {c: dict(known[c]) for c in ids if c in known and on_disk(known[c])}
    stale = sorted(kept, key=lambda c: (kept[c].get("checked", 0), c))
    stale = stale[:max(COVER_REFRESH_EACH_CHECK, math.ceil(len(kept) / COVER_REFRESH_SHARE))]
    new = sorted(ids - kept.keys())
    changed = resent = 0
    for cid in new[:COVER_NEW_PER_CHECK] + stale:
        try:
            data = client.cover_art(cid, size=COVER_MAX)
        except SubsonicError as e:
            if e.network:
                log.warning("Couldn't fetch album covers (%s); the next check carries on", e)
                break
            data = None
        jpeg = normalize_cover(data) if data else None
        art = hashlib.sha1(jpeg).hexdigest()[:20] if jpeg else None
        old = kept.get(cid, {}).get("art")
        if art and old and art != old:
            try:
                with open(os.path.join(covers_dir, old + ".jpg"), "rb") as f:
                    if same_picture(f.read(), jpeg):
                        art = old              # the same picture in another size: keep
                        resent += 1
            except OSError:
                pass
        if art and not dry_run:
            path = os.path.join(covers_dir, art + ".jpg")
            if not os.path.exists(path):
                os.makedirs(covers_dir, exist_ok=True)
                write_bytes_atomic(path, jpeg)
        if cid in kept and kept[cid].get("art") != art:
            changed += 1
        kept[cid] = {"art": art, "checked": int(clock())}
    if changed:
        log.info("%d album cover(s) changed on the server", changed)
    if resent:
        log.info("%d album cover(s) came back as the same picture in another size or "
                 "crop: kept as they were", resent)
    if not dry_run and os.path.isdir(covers_dir):
        used = {e["art"] + ".jpg" for e in kept.values() if e.get("art")}
        for name in os.listdir(covers_dir):
            if name not in used:
                os.remove(os.path.join(covers_dir, name))
    art = {}
    for t in songs:
        e = kept.get(album_cover_id(t))
        if e and e.get("art"):
            art[t["id"]] = e["art"]
    return art, kept


COVER_EXTENSIONS = (".mp3", ".m4a", ".mp4", ".flac")    # what embed_cover can tag


def carries_cover(path, art):
    """Whether the file's only cover is already the image named `art` (album_art names
    a cover by the start of its SHA-1). Reads the tags only. A check stopped half-way
    records nothing, so the next one would otherwise rewrite the files it had done."""
    try:
        ext = os.path.splitext(path)[1].lower()
        if ext == ".mp3":
            from mutagen.id3 import ID3
            images = [p.data for p in ID3(path).getall("APIC")]
        elif ext in (".m4a", ".mp4"):
            from mutagen.mp4 import MP4
            images = [bytes(c) for c in (MP4(path).tags or {}).get("covr", [])]
        elif ext == ".flac":
            from mutagen.flac import FLAC
            images = [p.data for p in FLAC(path).pictures]
        else:
            return False
    except Exception:
        return False
    return len(images) == 1 and hashlib.sha1(images[0]).hexdigest()[:20] == art


def embed_cover(path, jpeg):
    """Make `jpeg` the file's only cover (tags only; the audio is untouched).
    False for a format it can't tag (COVER_EXTENSIONS)."""
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC, ID3, ID3NoHeaderError
    from mutagen.mp4 import MP4, MP4Cover
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall("APIC")
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=jpeg))
        tags.save(path, v2_version=3)
    elif ext in (".m4a", ".mp4"):
        f = MP4(path)
        if f.tags is None:
            f.add_tags()
        f.tags["covr"] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
        f.save()
    elif ext == ".flac":
        f = FLAC(path)
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/jpeg", jpeg
        f.clear_pictures()
        f.add_picture(pic)
        f.save()
    else:
        return False
    return True


def check_cached_covers(client, wanted, existing, missing_names, previous, kept,
                        tracks_dir, tmp_dir, show=None):
    """Cached files whose cover was never checked: an oversized cover is shrunk, a file
    with none gets the server's (once per file; each edited in tmp/ and swapped in
    whole). Returns (covers: {song id: result}, cover_cache, server_images), which the
    run's new conversions go on using."""
    # Shrink covers on tracks cached before covers were checked, and give
    # coverless ones Navidrome's cover (one-time pass per track; "none" =
    # not yet asked the server; each file is edited in tmp/ and swapped in
    # whole).
    cover_cache, covers, server_images = {}, {}, {}
    checked = {t["id"]: t.get("cover")
               for t in list(previous.get("tracks", [])) + previous.get("on_player", [])
               + list(kept.items.values())
               if t.get("cover_max") == COVER_MAX and "id" in t}
    unchecked = [(n, t) for n, t in wanted.items()
                 if n in existing and n not in missing_names
                 and checked.get(t["id"], "none") == "none"]
    if unchecked:
        log.info("Checking covers on %d cached tracks", len(unchecked))
    offline = False
    for i, (name, t) in enumerate(unchecked):
        if show and i % 10 == 0:
            show("preparing", "--done", str(i), "--total", str(len(unchecked)),
                 "--detail", f"Checking covers: {label(t)}")
        tmp = os.path.join(tmp_dir, f"cover-{name}")
        try:
            shutil.copy2(os.path.join(tracks_dir, name), tmp)
            result = shrink_cover(tmp, cover_cache)
            if result == "none" and not offline:
                try:
                    result = add_server_cover(tmp, t, client, server_images, cover_cache)
                except SubsonicError as e:
                    log.warning("Can't get covers from the server (%s); next run tries again", e)
                    offline = True
                if result == "navidrome":
                    log.info("Added the server's cover: %s", label(t))
            if result in ("shrunk", "navidrome"):
                fsync_file(tmp)
                os.replace(tmp, os.path.join(tracks_dir, name))
            covers[t["id"]] = result
        except Exception:
            log.exception("Couldn't check the cover of %s (left as is)", label(t))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    covers.update({k: v for k, v in checked.items() if k not in covers})
    return covers, cover_cache, server_images


def cover_file(cache_dir, art):
    """The bytes of an album cover kept in cache/covers/ (album_art names it)."""
    with open(os.path.join(cache_dir, COVERS_DIR, art + ".jpg"), "rb") as f:
        return f.read()


def put_album_covers(client, targets, wanted, existing, missing, missing_names, previous,
                     cache_dir, tracks_dir, tmp_dir, clock, dry_run, show=None):
    """Every song of an album shows the album's cover from the server: works out which
    (album_art) and embeds it in cached files that don't carry it yet. Returns (art_of:
    {song id: art}, carried: what each file now holds, no_art: files that couldn't take
    a cover), for the plan and for the run's new conversions."""
    # Every song of an album shows the album's cover from the server (album_art): put
    # it in cached files that don't carry it yet; new conversions get it as they're
    # made. `carried`: the cover each cached file holds, from the last plan.
    covers_path = os.path.join(cache_dir, COVERS_FILE)
    try:
        with open(covers_path) as f:
            known_covers = json.load(f)
    except (OSError, ValueError):
        known_covers = {}
    try:
        art_of, known_covers = album_art(client, targets, known_covers, cache_dir, clock,
                                         dry_run)
    except Exception:
        log.exception("Couldn't check album covers (files keep their covers)")
        art_of = {}
    if not dry_run and known_covers:
        write_json_atomic(covers_path, known_covers)
    carried = {t["id"]: t["art"] for t in previous.get("tracks", []) if t.get("art")}
    # Files that couldn't take a cover, by the cover tried: not tried again (each try
    # copies the whole file) until that album's cover changes (user, 2026-11-26).
    no_art = {t["id"]: t["art_skipped"] for t in previous.get("tracks", [])
              if t.get("art_skipped")}
    for _, t in missing:                       # made again this run: carries what it's given
        carried.pop(t["id"], None)
        no_art.pop(t["id"], None)

    restyle = [(n, t) for n, t in wanted.items()
               if n in existing and n not in missing_names and art_of.get(t["id"])
               and carried.get(t["id"]) != art_of[t["id"]]
               and no_art.get(t["id"]) != art_of[t["id"]]]
    for name, t in [r for r in restyle if not r[0].lower().endswith(COVER_EXTENSIONS)]:
        no_art[t["id"]] = art_of[t["id"]]        # a format with no cover tag: never copied
    restyle = [r for r in restyle if r[0].lower().endswith(COVER_EXTENSIONS)]
    if restyle and not dry_run:
        log.info("Putting album covers in %d cached file(s)", len(restyle))
        done = 0
        for i, (name, t) in enumerate(restyle):
            if show and i % 25 == 0:
                show("preparing", "--done", str(i), "--total", str(len(restyle)),
                     "--detail", f"Album covers: {label(t)}")
            if carries_cover(os.path.join(tracks_dir, name), art_of[t["id"]]):
                carried[t["id"]] = art_of[t["id"]]       # done by a check that was cut off
                done += 1
                continue
            tmp = os.path.join(tmp_dir, f"art-{name}")
            try:
                shutil.copy2(os.path.join(tracks_dir, name), tmp)
                if embed_cover(tmp, cover_file(cache_dir, art_of[t["id"]])):
                    fsync_file(tmp)
                    os.replace(tmp, os.path.join(tracks_dir, name))
                    carried[t["id"]] = art_of[t["id"]]
                    done += 1
                else:
                    no_art[t["id"]] = art_of[t["id"]]
            except Exception:
                no_art[t["id"]] = art_of[t["id"]]
                log.exception("Couldn't put the album cover in %s (left as is; tried again "
                              "only if the album's cover changes)", label(t))
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
        log.info("Album covers: %d of %d cached file(s) now carry their album's cover",
                 done, len(restyle))
    return art_of, carried, no_art
