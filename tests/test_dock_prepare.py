"""Tests for the prepare job and config loading. No network or ffmpeg needed.

Run: python3 -m unittest discover -s tests -v
"""

import json
import re
import logging
import os
import sys
import tempfile
import unittest
from unittest import mock
from collections import namedtuple
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "songdock"))
import dock_paths  # noqa: E402,F401
sys.path.insert(0, os.path.dirname(__file__))
import isolate_state  # noqa: E402,F401  (before anything reads the dock's state)
import dock_config  # noqa: E402
import dock_prepare  # noqa: E402
import prepare_covers  # noqa: E402  (the cover code tests replace parts of)
from dock_prepare import needs_conversion, prepare  # noqa: E402
from subsonic import SubsonicError  # noqa: E402

logging.disable(logging.CRITICAL)

Usage = namedtuple("Usage", "total used free")
ROOMY = lambda path: Usage(100e9, 10e9, 90e9)   # noqa: E731


def song(id, suffix="flac", size=1000, **kw):
    return {"id": id, "suffix": suffix, "size": size, "title": f"Song {id}",
            "artist": "Artist", "album": "Album", "duration": 200, **kw}


class FakeServer:
    """Stands in for subsonic.Client."""

    def __init__(self, songs=(), albums=None, fail_download=(), playlists=None,
                 album_names=None, album_meta=None):
        self.songs = list(songs)
        self.albums = albums or {}            # album id -> [songs]
        self.album_names = album_names or {}  # album id -> the album's own name
        self.album_meta = album_meta or {}    # album id -> releaseTypes, songCount...
        self.playlists = playlists or {}      # playlist id -> (name, [songs][, comment])
        self.fail_download = set(fail_download)
        self.downloads = []

    def call(self, endpoint, **params):
        if endpoint == "getStarred2":
            return {"starred2": {"song": self.songs, "album": [
                {"id": a, **{k: v for k, v in self.album_meta.get(a, {}).items()
                             if k in ("songCount", "duration", "name")}}
                for a in self.albums]}}
        if endpoint == "getAlbum":
            self.album_lookups = getattr(self, "album_lookups", []) + [params["id"]]
            return {"album": {"name": self.album_names.get(params["id"]),
                              **self.album_meta.get(params["id"], {}),
                              "song": self.albums.get(params["id"], [])}}
        if endpoint == "ping":
            return {"status": "ok", "type": getattr(self, "server_type", "navidrome"),
                    "serverVersion": getattr(self, "server_version", "0.64.2")}
        if endpoint == "getPlaylists":
            return {"playlists": {"playlist": [
                {"id": pid, "name": v[0], **({"comment": v[2]} if len(v) > 2 else {}),
                 **({"songCount": self.listed[pid]} if pid in getattr(self, "listed", {})
                    else {})}
                for pid, v in self.playlists.items()]}}
        if endpoint == "search3":
            self.searches = getattr(self, "searches", []) + [params["query"]]
            if getattr(self, "search_error", None):
                raise self.search_error
            return {"searchResult3": {"song": [s for s in getattr(self, "library", [])
                                               if s.get("title") == params["query"]]}}
        if endpoint == "getSong":
            if getattr(self, "song_error", None):
                raise self.song_error
            return {"song": next(s for s in self.library if s["id"] == params["id"])}
        if endpoint == "getPlaylist":
            if params["id"] not in self.playlists:
                raise SubsonicError("getPlaylist: not found (code 70)")
            name, songs = self.playlists[params["id"]][:2]
            # Like a Navidrome smart playlist: "changed" moves on every read.
            self.reads = getattr(self, "reads", 0) + 1
            return {"playlist": {"id": params["id"], "name": name,
                                 "changed": f"2026-10-18T11:{self.reads:02d}",
                                 **({"songCount": self.listed[params["id"]]}
                                    if params["id"] in getattr(self, "listed", {}) else {}),
                                 "entry": songs}}
        raise AssertionError(endpoint)

    def cover_art(self, cover_id, size=None):
        self.cover_fetches = getattr(self, "cover_fetches", []) + [cover_id]
        if cover_id in getattr(self, "covers", {}):
            return self.covers[cover_id]
        raise SubsonicError("getCoverArt: not found (code 70)", code=70)

    def download(self, song_id, dest):
        self.downloads.append(song_id)
        if song_id in getattr(self, "offline_from", ()):
            raise SubsonicError("download: can't reach server (name resolution)",
                                network=True)
        if song_id in self.fail_download:
            raise SubsonicError("download: HTTP 500")
        with open(dest, "wb") as f:
            f.write(getattr(self, "sent_as", {}).get(song_id, b"") + b"audio-" + song_id.encode())


def fake_convert(src, dst, options, duration=None):
    """Writes "<options>:<source bytes>" so tests can see how it was made."""
    with open(src, "rb") as f, open(dst, "wb") as g:
        g.write(" ".join(options).encode() + b":" + f.read())


def config(device="stock_ipod", max_gb=20, convert_to="mp3", mp3_quality="v0",
           targets=("starred",), flac=True):
    return {"sync": {"targets": list(targets), "max_cache_gb": max_gb},
            "device": {"type": device, "convert_to": convert_to,
                       "mp3_quality": mp3_quality, "aac_bitrate": "256k", "flac": flac},
            # No "release:" groups, so album lookups stay what each test expects.
            "genres": {"unmatched": "Other",
                       "groups": [{"name": "Electronic", "match": ["electronic", "dance"]},
                                  {"name": "Hip-Hop", "match": ["hip hop"]}]}}


def serves(mode, kinds, previous=None):
    return dock_prepare.serves_basic_player(mode, kinds, previous or {})


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def run_prepare(self, server, cfg=None, **kw):
        kw.setdefault("disk_usage", ROOMY)
        kw.setdefault("player_kinds", {"stock"})
        kw.setdefault("lower_fn", None)      # the clipping tests pass their own
        return prepare(server, cfg or config(), self.cache,
                       convert_fn=fake_convert, **kw)

    def files(self):
        return sorted(os.listdir(os.path.join(self.cache, "tracks")))

    def manifest(self):
        with open(os.path.join(self.cache, "manifest.json")) as f:
            return json.load(f)

    def test_a_song_id_too_long_for_a_file_name_still_prepares(self):
        # Aurral names songs it couldn't match by their tags: IDs of 200+ characters,
        # and the temp names made from them passed ext4's 255 bytes (Errno 36).
        long_id = "song:name:track:name%20album%20mbid%20" + "x%20remix%20" * 30
        server = FakeServer(songs=[song(long_id)])
        self.run_prepare(server)
        t = self.manifest()["tracks"][0]
        self.assertEqual(t["id"], long_id)
        self.assertLessEqual(len(os.path.basename(t["file"])), dock_prepare.MAX_NAME)
        self.run_prepare(server)
        self.assertEqual(server.downloads, [long_id])                 # found again
        # Every ID that fits keeps the name it always had.
        self.assertEqual(dock_prepare.output_name(song("song:recording:ab-1"), "mp3"),
                         "song_recording_ab-1.mp3")

    def test_a_song_sent_in_another_format_than_listed_is_prepared_as_sent(self):
        # Aurral listed two songs as MP3 and sent FLAC (better copies it got since):
        # they were kept as "MP3", and mp3gain refused them on every check.
        server = FakeServer(songs=[song("m1", suffix="mp3"), song("m2", suffix="mp3")])
        server.sent_as = {"m1": b"fLaC"}
        self.run_prepare(server)
        m = self.manifest()
        self.assertEqual([s["id"] for s in m["skipped"]], ["m1"])
        self.assertIn("sent flac", m["skipped"][0]["reason"])
        self.assertFalse(m["skipped"][0]["error"])
        self.run_prepare(server)
        t = {t["id"]: t for t in self.manifest()["tracks"]}
        self.assertEqual((t["m1"]["source_suffix"], t["m1"]["converted"]), ("flac", True))
        self.assertTrue(t["m1"]["file"].endswith(".mp3"))
        self.assertEqual((t["m2"]["source_suffix"], t["m2"]["converted"]), ("mp3", False))
        # The server lists it right later: nothing left to correct.
        server.songs[0]["suffix"] = "flac"
        self.run_prepare(server)
        with open(os.path.join(self.cache, dock_prepare.FORMATS_FILE)) as f:
            self.assertEqual(json.load(f), {})

    def test_file_formats_are_told_by_their_first_bytes(self):
        import tempfile as tf
        cases = {b"fLaC\0\0": "flac", b"ID3\4\0": "mp3", b"\xff\xfb\x90\x00": "mp3",
                 b"\xff\xf1\x50\x80": None,                    # AAC (ADTS), not MP3
                 b"\0\0\0\x20ftypM4A ": "m4a", b"OggS\0\2" + b"\0" * 22 + b"OpusHead": "opus",
                 b"OggS\0\2" + b"\0" * 22 + b"\x01vorbis": "ogg",
                 b"RIFF\0\0\0\0WAVE": "wav", b"audio-x": None}
        for head, want in cases.items():
            with tf.NamedTemporaryFile(dir=self.cache) as f:
                f.write(head)
                f.flush()
                self.assertEqual(dock_prepare.sniff_suffix(f.name), want, head)

    def test_an_id3_tag_in_front_is_skipped(self):
        # 2026-12-13 on the dock: a FLAC with an ID3v2 tag in front was taken for an MP3
        import tempfile as tf

        def tag(body):
            n = len(body)
            return b"ID3\4\0\0" + bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F,
                                          (n >> 7) & 0x7F, n & 0x7F]) + body
        cases = {tag(b"\0" * 300) + b"fLaC\0\0\0\x22": "flac",
                 tag(b"\0" * 300) + b"\xff\xfb\x90\x00": "mp3",
                 tag(b"\0" * 20) + tag(b"\0" * 40) + b"\xff\xfb\x90\x00": "mp3",
                 tag(b"\0" * 20) + tag(b"\0" * 40) + b"fLaC\0\0": "flac",
                 tag(b"\0" * 300): "mp3"}
        for data, want in cases.items():
            with tf.NamedTemporaryFile(dir=self.cache) as f:
                f.write(data)
                f.flush()
                self.assertEqual(dock_prepare.sniff_suffix(f.name), want, data[-8:])

    def test_starred_album_expands_and_duplicates_collapse(self):
        server = FakeServer(songs=[song("a1")],
                            albums={"alb": [song("a1"), song("a2")]})
        summary = self.run_prepare(server)
        self.assertEqual(summary["total"], 2)
        self.assertEqual(self.files(), ["a1.mp3", "a2.mp3"])

    def test_one_album_gets_one_name(self):
        # Navidrome groups by album ID; a song's own album field can differ.
        re = "Hold Your Colour (2007 re-release)"
        songs = [song("p1", album=re, albumId="hyc", track=1),
                 song("p10", album="Hold Your Colour", albumId="hyc", track=10)]
        server = FakeServer(albums={"hyc": songs}, album_names={"hyc": re})
        self.run_prepare(server)
        self.assertEqual({t["album"] for t in self.manifest()["tracks"]}, {re})
        self.assertEqual(server.album_lookups, ["hyc"])        # no extra lookup

    def test_album_name_looked_up_only_when_songs_disagree(self):
        server = FakeServer(songs=[song("a", album="X (deluxe)", albumId="x"),
                                   song("b", album="X", albumId="x"),
                                   song("c", album="Y", albumId="y")],
                            album_names={"x": "X (deluxe)"})
        self.run_prepare(server)
        albums = {t["id"]: t["album"] for t in self.manifest()["tracks"]}
        self.assertEqual(albums, {"a": "X (deluxe)", "b": "X (deluxe)", "c": "Y"})
        self.assertEqual(server.album_lookups, ["x"])

    def test_same_recording_on_single_and_album_kept_once_from_album(self):
        single = song("s1", title="Liebe", album="Liebe", albumId="sgl",
                      musicBrainzId="REC-1", duration=166)
        album = song("a1", title="Liebe", album="Squaredance", albumId="alb",
                     musicBrainzId="rec-1", duration=167)       # case, 1 s apart
        server = FakeServer(songs=[single], playlists={"p1": ("Mix", [single, album], "#ipod")},
                            album_meta={"sgl": {"releaseTypes": ["single"], "songCount": 1},
                                        "alb": {"releaseTypes": ["album"], "songCount": 31}})
        cfg = config()
        cfg["sync"]["playlist_tag"] = "#ipod"
        self.run_prepare(server, cfg)
        m = self.manifest()
        self.assertEqual([t["id"] for t in m["tracks"]], ["a1"])
        self.assertEqual(sorted(m["tracks"][0]["sources"]), ["playlist:Mix", "starred"])
        lists = {p["name"]: p["song_ids"] for p in m["playlists"]}
        self.assertEqual(lists, {"Favorites": ["a1"], "Mix": ["a1"]})   # listed once

    def test_album_preferred_over_release_without_a_type(self):
        a = song("old", album="I Kind of Really Want...", albumId="x", musicBrainzId="r")
        b = song("new", album="Squaredance", albumId="y", musicBrainzId="r")
        server = FakeServer(songs=[a, b], album_meta={"x": {"releaseTypes": [], "songCount": 26},
                                                      "y": {"releaseTypes": ["album"],
                                                            "songCount": 31}})
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["new"])

    def test_ep_preferred_over_one_track_release_without_a_type(self):
        a = song("one", title="DINNER!", albumId="x", musicBrainzId="r")
        b = song("ep", title="DINNER!", albumId="y", musicBrainzId="r")
        server = FakeServer(songs=[a, b], album_meta={"x": {"releaseTypes": [], "songCount": 1},
                                                      "y": {"releaseTypes": ["ep"],
                                                            "songCount": 6}})
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["ep"])

    def library_with_album_copy(self, copy_types=("album",)):
        single = song("s1", title="Liebe", album="Liebe", albumId="sgl",
                      musicBrainzId="rec-1", duration=166)
        album = song("a1", title="Liebe", album="Squaredance", albumId="alb",
                     musicBrainzId="rec-1", duration=166)
        server = FakeServer(songs=[single], album_meta={
            "sgl": {"releaseTypes": ["single"], "songCount": 1},
            "alb": {"releaseTypes": list(copy_types), "songCount": 31}})
        server.library = [single, album]
        return server

    def test_single_moves_to_its_album_when_the_album_isnt_selected(self):
        server = self.library_with_album_copy()
        self.run_prepare(server)
        m = self.manifest()
        self.assertEqual([(t["id"], t["album"]) for t in m["tracks"]], [("a1", "Squaredance")])
        self.assertEqual(m["tracks"][0]["sources"], ["starred"])
        self.assertEqual(m["playlists"][0]["song_ids"], ["a1"])
        self.run_prepare(server)                      # stays, and isn't searched for again
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["a1"])
        self.assertEqual(server.searches, ["Liebe"])

    def test_single_doesnt_move_to_a_compilation_or_live_album(self):
        for types in (["album", "compilation"], ["album;live"]):
            with self.subTest(types):
                self.run_prepare(self.library_with_album_copy(types))
                self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["s1"])
                os.remove(os.path.join(self.cache, "manifest.json"))

    def test_single_with_no_album_copy_is_searched_for_weekly(self):
        server = self.library_with_album_copy()
        server.library = server.library[:1]
        self.run_prepare(server)
        self.run_prepare(server)
        self.assertEqual(server.searches, ["Liebe"])
        path = os.path.join(self.cache, "manifest.json")
        m = self.manifest()
        m["album_copies"]["s1"]["checked"] -= 8 * 86400
        with open(path, "w") as f:
            json.dump(m, f)
        server.library = self.library_with_album_copy().library
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["a1"])

    def test_album_copy_unreadable_stops_the_run_and_gone_returns_the_single(self):
        server = self.library_with_album_copy()
        self.run_prepare(server)
        server.song_error = SubsonicError("getSong: can't reach server", network=True)
        with self.assertRaises(SubsonicError):
            self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["a1"])
        server.song_error = SubsonicError("getSong: database locked", code=0)
        with self.assertRaises(dock_prepare.PrepareError):
            self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["a1"])
        server.song_error = SubsonicError("getSong: not found (code 70)", code=70)
        server.library = server.library[:1]
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["s1"])

    def test_failed_search_leaves_the_single_and_tries_again(self):
        server = self.library_with_album_copy()
        server.search_error = SubsonicError("search3: can't reach server", network=True)
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["s1"])
        server.search_error = None
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["a1"])

    def two_copies(self):
        a = song("keep", albumId="alb", musicBrainzId="r")
        b = song("other", albumId="oth", musicBrainzId="r")

        class Server(FakeServer):
            fail = None

            def call(self, endpoint, **params):
                if endpoint == "getAlbum" and self.fail and params["id"] == "alb":
                    raise self.fail
                return super().call(endpoint, **params)
        return Server(songs=[a, b], album_meta={"alb": {"releaseTypes": ["album"], "songCount": 12},
                                                "oth": {"releaseTypes": [], "songCount": 26}})

    def test_failed_album_lookup_stops_the_run_and_changes_nothing(self):
        server = self.two_copies()
        self.run_prepare(server)
        before = self.manifest()
        self.assertEqual([t["id"] for t in before["tracks"]], ["keep"])
        downloads = list(server.downloads)
        for error in (SubsonicError("getAlbum: can't reach server", network=True),
                      SubsonicError("getAlbum: database locked", code=0),
                      SubsonicError("getAlbum: HTTP 404")):
            with self.subTest(str(error)):
                server.fail = error
                with self.assertRaises(SubsonicError):
                    self.run_prepare(server)
                self.assertEqual(self.manifest(), before)
                self.assertEqual(server.downloads, downloads)

    def test_album_the_server_no_longer_has_doesnt_stop_the_run(self):
        server = self.two_copies()
        server.fail = SubsonicError("getAlbum: not found (code 70)", code=70)
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["other"])

    def test_playlist_unreachable_is_an_outage_not_a_failure(self):
        class Server(FakeServer):
            def call(self, endpoint, **params):
                if endpoint == "getPlaylist":
                    raise SubsonicError("getPlaylist: can't reach server", network=True)
                return super().call(endpoint, **params)
        cfg = config()
        cfg["sync"]["playlist_tag"] = "#ipod"
        server = Server(playlists={"p1": ("Mix", [song("a")], "#ipod")})
        with self.assertRaises(SubsonicError) as caught:
            self.run_prepare(server, cfg)
        self.assertTrue(caught.exception.network)

    def test_different_lengths_or_no_ids_are_not_merged(self):
        studio = song("st", title="Look at the Sky", albumId="n", musicBrainzId="r1",
                      duration=309)
        live = song("lv", title="Look at the Sky", albumId="l", musicBrainzId="r1",
                    duration=370)                                # same ID, other length
        a = song("x1", title="Intro", albumId="p")                # no IDs: never merged
        b = song("x2", title="Intro", albumId="q")
        self.run_prepare(FakeServer(songs=[studio, live, a, b]))
        self.assertEqual(sorted(t["id"] for t in self.manifest()["tracks"]),
                         ["lv", "st", "x1", "x2"])

    def test_isrc_identifies_a_recording_without_musicbrainz(self):
        a = song("a", albumId="s", isrc=["USQE92000004"])
        b = song("b", albumId="l", isrc=["usqe92000004"])
        server = FakeServer(songs=[a, b], album_meta={"s": {"releaseTypes": ["single"]},
                                                      "l": {"releaseTypes": ["album"]}})
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["b"])

    def test_manifest_carries_one_genre_per_album(self):
        server = FakeServer(songs=[
            song("a", albumId="x", genres=[{"name": "rave"}, {"name": "dance"}]),
            song("b", albumId="x", genres=[{"name": "electronic"}]),
            song("c", albumId="x", genres=[{"name": "hip hop"}]),      # outvoted
            song("d", albumId="y", genre="jazz fusion", artist="Else")])  # no group
        self.run_prepare(server)
        genres = {t["id"]: t["genre"] for t in self.manifest()["tracks"]}
        self.assertEqual(genres, {"a": "Electronic", "b": "Electronic",
                                  "c": "Electronic", "d": "Other"})
        self.assertNotIn("album_types", self.manifest())     # no "release:" groups

    def test_release_types_looked_up_once_and_kept(self):
        cfg = config()
        cfg["genres"]["groups"].insert(0, {"name": "Live", "match": ["release:live"]})
        server = FakeServer(songs=[song("a", albumId="x", genres=[{"name": "electronic"}]),
                                   song("b", albumId="y", genres=[{"name": "electronic"}])],
                            album_meta={"x": {"releaseTypes": "album;live"},   # a string
                                        "y": {"releaseTypes": ["album"]}})
        self.run_prepare(server, cfg)
        m = self.manifest()
        self.assertEqual({t["id"]: t["genre"] for t in m["tracks"]},
                         {"a": "Live", "b": "Electronic"})
        self.assertEqual(m["album_types"], {"x": ["album", "live"], "y": ["album"]})
        server.album_lookups = []
        self.run_prepare(server, cfg)
        self.assertEqual(server.album_lookups, [])             # remembered

    def test_release_types_saved_letter_by_letter_are_read_again(self):
        # Saved before the string fix (2 albums on the dock, 2026-11-04), and never
        # read again since known albums aren't looked up.
        cfg = config()
        cfg["genres"]["groups"].insert(0, {"name": "Live", "match": ["release:live"]})
        server = FakeServer(songs=[song("a", albumId="x", genres=[{"name": "electronic"}]),
                                   song("b", albumId="y", genres=[{"name": "electronic"}])],
                            album_meta={"x": {"releaseTypes": "album;live"},
                                        "y": {"releaseTypes": ["album"]}})
        self.run_prepare(server, cfg)
        path = os.path.join(self.cache, "manifest.json")
        m = self.manifest()
        m["album_types"]["x"] = ["a", "b", "e", "i", "l", "m", "u", "v"]
        with open(path, "w") as f:
            json.dump(m, f)
        server.album_lookups = []
        self.run_prepare(server, cfg)
        self.assertEqual(server.album_lookups, ["x"])           # only the broken one
        self.assertEqual(self.manifest()["album_types"]["x"], ["album", "live"])

    def test_plausible_release_types(self):
        import dock_genres
        self.assertTrue(dock_genres.plausible_types(["album", "ep"]))
        self.assertTrue(dock_genres.plausible_types([]))
        self.assertFalse(dock_genres.plausible_types(["a", "l", "b", "u", "m"]))
        self.assertFalse(dock_genres.plausible_types(["a;l;b;u;m", ";", "a"]))
        self.assertFalse(dock_genres.plausible_types("album"))

    def test_release_types_given_as_one_string_rank_correctly(self):
        # Read letter by letter, "album" ranked below a single (2026-10-19).
        a = song("lp", album="Squaredance", albumId="x", musicBrainzId="r")
        b = song("single", album="Liebe", albumId="y", musicBrainzId="r")
        server = FakeServer(songs=[a, b],
                            album_meta={"x": {"releaseTypes": "album", "songCount": 12},
                                        "y": {"releaseTypes": ["single"], "songCount": 1}})
        self.run_prepare(server)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["lp"])

    def test_formats_for_stock_ipod(self):
        server = FakeServer(songs=[song("f", "flac"), song("m", "mp3"),
                                   song("a", "m4a"), song("o", "opus")])
        self.run_prepare(server)
        self.assertEqual(self.files(), ["a.m4a", "f.mp3", "m.mp3", "o.mp3"])
        with open(os.path.join(self.cache, "tracks", "m.mp3"), "rb") as f:
            self.assertEqual(f.read(), b"audio-m")          # copied, not re-encoded
        with open(os.path.join(self.cache, "tracks", "a.m4a"), "rb") as f:
            self.assertEqual(f.read(), b"audio-a")          # AAC/ALAC kept as-is
        with open(os.path.join(self.cache, "tracks", "f.mp3"), "rb") as f:
            self.assertTrue(f.read().startswith(b"-c:a libmp3lame -q:a 0"))   # converted

    def read(self, name):
        with open(os.path.join(self.cache, "tracks", name), "rb") as f:
            return f.read()

    def test_quality_change_reconverts_only_converted_tracks(self):
        server = FakeServer(songs=[song("f", "flac"), song("m", "mp3")])
        self.run_prepare(server, config(mp3_quality="v0"))
        summary = self.run_prepare(server, config(mp3_quality="320k"))
        self.assertEqual(summary["added"], 1)                 # only the FLAC
        self.assertTrue(self.read("f.mp3").startswith(b"-c:a libmp3lame -b:a 320k"))
        self.assertEqual(self.read("m.mp3"), b"audio-m")       # original untouched
        encodings = {t["id"]: t["encoding"] for t in self.manifest()["tracks"]}
        self.assertEqual(encodings, {"f": "mp3 320k", "m": "original"})
        server.downloads.clear()
        self.assertEqual(self.run_prepare(server, config(mp3_quality="320k"))["added"], 0)

    def test_old_manifest_without_encoding_is_not_reconverted(self):
        server = FakeServer(songs=[song("f", "flac")])
        self.run_prepare(server)
        m = self.manifest()
        for t in m["tracks"]:
            del t["encoding"]                                  # as written before
        dock_prepare.write_json_atomic(os.path.join(self.cache, "manifest.json"), m)
        server.downloads.clear()
        self.run_prepare(server)
        self.assertEqual(server.downloads, [])

    def test_audio_options(self):
        opts = dock_prepare.audio_options
        self.assertEqual(opts(config()["device"])[:4], ["-c:a", "libmp3lame", "-q:a", "0"])
        self.assertEqual(opts(config(mp3_quality="320K")["device"])[:4],
                         ["-c:a", "libmp3lame", "-b:a", "320k"])
        self.assertIn("-id3v2_version", opts(config()["device"]))

    def test_starred_and_playlist_share_tracks_once(self):
        # Album "alb" is starred; the playlist has one of its songs plus a
        # different album. Every song is stored once.
        server = FakeServer(albums={"alb": [song("a1"), song("a2")]},
                            playlists={"P1": ("Mel Test", [song("a2"), song("b1", album="Other"),
                                                           song("b2", album="Other")])})
        summary = self.run_prepare(server, config(targets=["starred", "playlist:Mel Test"]))
        self.assertEqual(self.files(), ["a1.mp3", "a2.mp3", "b1.mp3", "b2.mp3"])
        self.assertEqual(sorted(server.downloads), ["a1", "a2", "b1", "b2"])   # no repeats
        self.assertEqual(summary["total"], 4)
        m = self.manifest()
        sources = {t["id"]: t["sources"] for t in m["tracks"]}
        self.assertEqual(sources["a2"], ["starred", "playlist:Mel Test"])
        self.assertEqual(sources["b1"], ["playlist:Mel Test"])
        self.assertEqual(m["playlists"], [
            {"target": "starred", "id": None, "name": "Favorites",
             "via": "starred", "song_ids": ["a1", "a2"]},
            {"target": "playlist:Mel Test", "id": "P1", "name": "Mel Test",
             "via": "config", "song_ids": ["a2", "b1", "b2"]}])
        plan = dock_prepare.show_plan(m)
        self.assertIn("iPod playlist 'Favorites': 2 songs from 1 album(s): Album", plan)
        self.assertIn("iPod playlist 'Mel Test' [config]: 3 songs from 2 album(s): "
                      "Album, Other", plan)

    def test_starred_albums_are_read_again_only_when_they_change(self):
        """user, 2026-11-25: all 763 starred albums took ~6 min of every check on
        Aurral. The dock keeps their track lists; getStarred2's summary says which
        changed, and the 20 stalest copies are re-read anyway."""
        def server(extra=False):
            albums = {f"al{i}": [song(f"s{i}", albumId=f"al{i}", album=f"A{i}")]
                      for i in range(60)}
            meta = {a: {"songCount": 1, "duration": 200} for a in albums}
            if extra:                                   # al5 gains a track
                albums["al5"].append(song("s5b", albumId="al5", album="A5", track=2))
                meta["al5"] = {"songCount": 2, "duration": 400}
            albums["plain"] = [song("p1", albumId="plain", album="P")]   # no songCount
            return FakeServer(albums=albums, album_meta=meta)
        first = server()
        self.run_prepare(first)
        self.assertEqual(len(first.album_lookups), 61)
        second = server()
        self.run_prepare(second)
        self.assertEqual(len(second.album_lookups), 21)           # 20 stalest + "plain"
        self.assertIn("plain", second.album_lookups)
        third = server(extra=True)
        self.run_prepare(third)
        self.assertIn("al5", third.album_lookups)
        self.assertLessEqual(len(third.album_lookups), 22)
        self.assertIn("s5b", {t["id"] for t in self.manifest()["tracks"]})
        # Copies are re-read in turn: the third check refreshes others than the second,
        # besides "plain" (no summary) and al5 (changed).
        self.assertEqual(set(second.album_lookups) & set(third.album_lookups), {"plain", "al5"})

    def test_an_unstarred_album_leaves_the_dock_copy(self):
        albums = {"a1": [song("s1", albumId="a1")], "a2": [song("s2", albumId="a2")]}
        meta = {a: {"songCount": 1} for a in albums}
        self.run_prepare(FakeServer(albums=albums, album_meta=meta))
        self.run_prepare(FakeServer(albums={"a1": albums["a1"]}, album_meta=meta))
        with open(os.path.join(self.cache, dock_prepare.ALBUM_CACHE)) as f:
            self.assertEqual(set(json.load(f)["albums"]), {"a1"})

    def test_favorites_playlist_dedupes_and_can_be_turned_off(self):
        # A starred song that's also on a starred album appears once.
        server = FakeServer(songs=[song("a2", track=2)],
                            albums={"alb": [song("a1", track=1), song("a2", track=2)]})
        self.run_prepare(server)
        self.assertEqual(self.manifest()["playlists"][0]["song_ids"], ["a1", "a2"])
        cfg = config()
        cfg["sync"]["favorites_playlist"] = ""
        self.run_prepare(server, cfg)
        self.assertEqual(self.manifest()["playlists"], [])

    def tagged_cfg(self, targets=("starred",)):
        cfg = config(targets=targets)
        cfg["sync"]["playlist_tag"] = "#ipod"
        return cfg

    def test_tagged_playlists_sync_without_config(self):
        server = FakeServer(playlists={
            "P1": ("Mel Test", [song("b1")], "road trip #iPod"),     # any case
            "P2": ("Podcasts", [song("c1")], "#ipodcast"),           # not the tag
            "P3": ("Untagged", [song("d1")])})
        self.run_prepare(server, self.tagged_cfg())
        self.assertEqual(self.files(), ["b1.mp3"])
        pls = [p for p in self.manifest()["playlists"] if p["via"] != "starred"]
        self.assertEqual([(p["name"], p["via"]) for p in pls], [("Mel Test", "tag")])

    def test_tag_in_the_name_counts_and_is_left_off_on_the_player(self):
        """Aurral's web UI can't edit comments (user, 2026-11-25): "#ipod" may go in
        the name, and the player shows the name without it."""
        server = FakeServer(playlists={
            "P1": ("Future Funk #iPod", [song("b1")]),
            "P2": ("Top 2024  #ipod #lossless", [song("c1")]),
            "P3": ("#ipodcast picks", [song("d1")]),                  # not the tag
            "P4": ("#ipod", [song("e1")])})                           # nothing else
        cfg = self.tagged_cfg()
        cfg["sync"]["lossless_tag"] = "#lossless"
        self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["b1.mp3", "c1.m4a", "e1.mp3"])   # c1: #lossless
        pls = {p["id"]: (p["target"], p["name"]) for p in self.manifest()["playlists"]
               if p["via"] == "tag"}
        self.assertEqual(pls, {"P1": ("playlist:Future Funk", "Future Funk"),
                               "P2": ("playlist:Top 2024", "Top 2024"),
                               "P4": ("playlist:#ipod", "#ipod")})

    def test_aurral_flows_are_marked_in_the_plan(self):
        server = FakeServer(playlists={
            "flow:abc": ("Trending DnB Mix #iPod", [song("b1")]),
            "shared:def": ("Future Funk #iPod", [song("c1")])})
        cfg = self.tagged_cfg()
        cfg["sync"]["favorite_flow_albums"] = True
        self.run_prepare(server, cfg)
        m = self.manifest()
        self.assertEqual({p["id"]: p.get("flow", False) for p in m["playlists"]
                          if p["via"] == "tag"}, {"flow:abc": True, "shared:def": False})
        self.assertIs(m["favorite_flow_albums"], True)

    def test_the_plan_says_whether_on_the_go_favorites(self):
        server = FakeServer(playlists={"P1": ("Mel Test #iPod", [song("b1")])})
        cfg = self.tagged_cfg()
        self.run_prepare(server, cfg)
        self.assertNotIn("favorite_on_the_go", self.manifest())     # hand-made config: off
        cfg["sync"]["favorite_on_the_go"] = True
        self.run_prepare(server, cfg)
        self.assertIs(self.manifest()["favorite_on_the_go"], True)

    def test_moving_the_tag_from_comment_to_name_keeps_the_playlist(self):
        server = FakeServer(playlists={"P1": ("Mel Test", [song("b1")], "#ipod")})
        self.run_prepare(server, self.tagged_cfg())
        before = [p for p in self.manifest()["playlists"] if p["via"] == "tag"]
        server.playlists["P1"] = ("Mel Test #ipod", [song("b1")], "")
        summary = self.run_prepare(server, self.tagged_cfg())
        after = [p for p in self.manifest()["playlists"] if p["via"] == "tag"]
        self.assertEqual(after, before)            # same target and name: no re-add
        self.assertEqual(summary["removed"], 0)

    def test_removing_the_tag_from_the_name_unsyncs_playlist(self):
        server = FakeServer(songs=[song("a1")],
                            playlists={"P1": ("Mel Test #ipod", [song("b1")])})
        self.run_prepare(server, self.tagged_cfg())
        server.playlists["P1"] = ("Mel Test", [song("b1")])
        cfg = self.tagged_cfg()
        cfg["sync"]["removal_grace_days"] = 0
        self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["a1.mp3"])

    def test_tagged_and_configured_playlist_counted_once(self):
        server = FakeServer(playlists={"P1": ("Mel Test", [song("b1")], "#ipod")})
        self.run_prepare(server, self.tagged_cfg(["playlist:Mel Test"]))
        self.assertEqual([p["via"] for p in self.manifest()["playlists"]], ["config"])

    def test_removing_tag_unsyncs_playlist(self):
        server = FakeServer(songs=[song("a1")],
                            playlists={"P1": ("Mel Test", [song("b1")], "#ipod")})
        self.run_prepare(server, self.tagged_cfg())
        server.playlists["P1"] = ("Mel Test", [song("b1")], "")      # tag removed
        cfg = self.tagged_cfg()
        cfg["sync"]["removal_grace_days"] = 0
        summary = self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["a1.mp3"])
        self.assertEqual(summary["removed"], 1)

    def test_empty_playlist_listing_stops_without_pruning(self):
        server = FakeServer(playlists={"P1": ("Mel Test", [song("b1")], "#ipod")})
        self.run_prepare(server, self.tagged_cfg())
        server.playlists = {}                       # server glitch: no playlists at all
        with self.assertRaisesRegex(dock_prepare.PrepareError, "stopping without removing"):
            self.run_prepare(server, self.tagged_cfg())
        self.assertEqual(self.files(), ["b1.mp3"])

    def test_missing_playlist_stops_without_pruning(self):
        server = FakeServer(playlists={"P1": ("Mel Test", [song("b1")])})
        self.run_prepare(server, config(targets=["playlist:Mel Test"]))
        server.playlists = {}                       # gone (or a typo in the config)
        with self.assertRaisesRegex(dock_prepare.PrepareError, "not found"):
            self.run_prepare(server, config(targets=["playlist:Mel Test"]))
        self.assertEqual(self.files(), ["b1.mp3"])  # nothing deleted

    def test_renamed_playlist_found_by_previous_id(self):
        server = FakeServer(playlists={"P1": ("Mel Test", [song("b1")])})
        self.run_prepare(server, config(targets=["playlist:Mel Test"]))
        server.playlists = {"P1": ("Mel Road Trip", [song("b1"), song("b2")])}
        summary = self.run_prepare(server, config(targets=["playlist:Mel Test"]))
        self.assertEqual(summary["added"], 1)
        self.assertEqual(self.manifest()["playlists"][0]["name"], "Mel Road Trip")

    def test_duplicate_playlist_names_rejected(self):
        server = FakeServer(playlists={"P1": ("Mix", []), "P2": ("Mix", [])})
        with self.assertRaisesRegex(dock_prepare.PrepareError, "several"):
            self.run_prepare(server, config(targets=["playlist:Mix"]))

    def test_alac_target(self):
        self.run_prepare(FakeServer(songs=[song("f", "flac")]), config(convert_to="alac"))
        self.assertEqual(self.files(), ["f.m4a"])

    def lossless_server(self, *songs, comment="#ipod #lossless"):
        return FakeServer(playlists={"L": ("Hi-Fi", list(songs), comment)})

    def lossless_config(self, device="stock_ipod", **kw):
        cfg = config(device, targets=[], **kw)
        cfg["sync"].update(playlist_tag="#ipod", lossless_tag="#lossless")
        return cfg

    def test_plan_lists_the_main_artist_and_can_be_turned_off(self):
        s = song("f", "mp3", artist="Daft Punk feat. Panda Bear", title="Doin' it Right")
        self.run_prepare(FakeServer(songs=[dict(s)]))
        planned = self.manifest()["tracks"][0]
        self.assertEqual((planned["artist"], planned["title"]),
                         ("Daft Punk", "Doin' it Right (feat. Panda Bear)"))
        cfg = config()
        cfg["sync"]["primary_artist"] = False
        self.run_prepare(FakeServer(songs=[dict(s)]), cfg)
        self.assertEqual(self.manifest()["tracks"][0]["artist"], "Daft Punk feat. Panda Bear")

    def test_lossless_playlist_makes_alac_of_lossless_sources_only(self):
        songs = [song("f", "flac"), song("m", "mp3"), song("o", "opus")]
        self.run_prepare(self.lossless_server(*songs), self.lossless_config())
        self.assertEqual(self.files(), ["f.m4a", "m.mp3", "o.mp3"])
        made = {t["id"]: t["encoding"] for t in self.manifest()["tracks"]}
        self.assertEqual(made, {"f": "alac 16", "m": "original", "o": "mp3 v0"})

    def test_song_in_favorites_and_lossless_has_one_alac_file(self):
        flac = song("f", "flac")
        server = FakeServer(songs=[flac], playlists={"L": ("Hi-Fi", [flac], "#lossless"),
                                                     "O": ("Other", [flac], "#ipod")})
        cfg = self.lossless_config()
        cfg["sync"]["targets"] = ["starred"]
        self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["f.m4a"])
        self.assertEqual(len(self.manifest()["tracks"]), 1)

    def test_flagging_replaces_the_mp3_and_unflagging_brings_it_back(self):
        flac = song("f", "flac")
        cfg = self.lossless_config()
        self.run_prepare(self.lossless_server(flac, comment="#ipod"), cfg)
        self.assertEqual(self.files(), ["f.mp3"])
        self.run_prepare(self.lossless_server(flac), cfg)
        self.assertEqual(self.files(), ["f.m4a"])
        self.assertEqual(self.manifest()["tracks"][0]["encoding"], "alac 16")
        self.run_prepare(self.lossless_server(flac, comment="#ipod"), cfg)
        self.assertEqual(self.files(), ["f.mp3"])

    def test_lossless_tag_in_a_playlist_name(self):
        flac = song("f", "flac")
        server = FakeServer(songs=[flac], playlists={"L": ("Lossless #lossless", [flac])})
        cfg = self.lossless_config()
        cfg["sync"]["targets"] = ["starred"]
        self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["f.m4a"])
        self.assertEqual([p["name"] for p in self.manifest()["playlists"]], ["Favorites"])

    def test_unsynced_lossless_playlist_flags_but_adds_nothing(self):
        wanted, other = song("f", "flac"), song("x", "flac")
        server = FakeServer(songs=[wanted], playlists={"L": ("Hi-Fi", [wanted, other], "#lossless")})
        cfg = self.lossless_config()
        cfg["sync"]["targets"] = ["starred"]
        self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["f.m4a"])

    def test_unsynced_lossless_playlist_follows_a_merged_recording(self):
        kept = song("album", "flac", musicBrainzId="R", albumId="A")
        single = song("single", "flac", musicBrainzId="R", albumId="S")
        server = FakeServer(songs=[kept, single],
                            album_meta={"A": {"releaseTypes": ["album"]},
                                        "S": {"releaseTypes": ["single"]}},
                            playlists={"L": ("Hi-Fi", [single], "#lossless")})
        cfg = self.lossless_config()
        cfg["sync"]["targets"] = ["starred"]
        self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["album.m4a"])

    def test_no_ipod_in_the_device_list_means_no_alac(self):
        server, cfg = self.lossless_server(song("f", "flac")), self.lossless_config()
        for kinds in (set(), {"generic"}, {"rockbox"}):
            self.run_prepare(server, cfg, player_kinds=kinds)
            self.assertEqual(self.files(), ["f.mp3"])
        self.run_prepare(server, cfg, player_kinds={"generic", "stock"})
        self.assertEqual(self.files(), ["f.m4a"])
        self.run_prepare(server, cfg, player_kinds={"generic"})    # iPod forgotten
        self.assertEqual(self.files(), ["f.mp3"])

    def test_unreadable_record_keeps_last_runs_formats(self):
        server, cfg = self.lossless_server(song("f", "flac")), self.lossless_config()
        self.run_prepare(server, cfg, player_kinds=None)
        self.assertEqual(self.files(), ["f.mp3"])
        self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["f.m4a"])
        self.assertEqual(self.run_prepare(server, cfg, player_kinds=None)["added"], 0)
        self.assertEqual(self.files(), ["f.m4a"])

    def test_lossless_off_means_mp3(self):
        cfg = self.lossless_config()
        cfg["sync"]["lossless_tag"] = ""
        self.run_prepare(self.lossless_server(song("f", "flac")), cfg)
        self.assertEqual(self.files(), ["f.mp3"])

    def test_lossless_is_a_second_run_no_op(self):
        server = self.lossless_server(song("f", "flac"))
        self.run_prepare(server, self.lossless_config())
        summary = self.run_prepare(server, self.lossless_config())
        self.assertEqual((summary["added"], summary["removed"]), (0, 0))

    def test_empty_listing_keeps_lossless_formats(self):
        server = self.lossless_server(song("f", "flac"))
        cfg = self.lossless_config()
        cfg["sync"]["targets"] = ["starred"]
        server.songs = [song("f", "flac")]
        self.run_prepare(server, cfg)
        cfg["sync"]["playlist_tag"] = ""        # only the lossless check sees the listing
        server.playlists = {}
        with self.assertRaisesRegex(dock_prepare.PrepareError, "format"):
            self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["f.m4a"])

    def test_unreadable_lossless_playlist_stops_the_run(self):
        server = FakeServer(songs=[song("f", "flac")], playlists={"L": ("Hi-Fi", [], "#lossless")})
        real = server.call

        def call(endpoint, **params):
            if endpoint == "getPlaylist":
                raise SubsonicError("getPlaylist: HTTP 500")
            return real(endpoint, **params)
        server.call = call
        cfg = self.lossless_config()
        cfg["sync"]["targets"] = ["starred"]
        with self.assertRaisesRegex(dock_prepare.PrepareError, "Hi-Fi"):
            self.run_prepare(server, cfg)

    def test_held_mp3_is_not_held_once_flagged(self):
        flac = song("f", "flac")
        self.run_prepare(self.lossless_server(flac), self.lossless_config(),
                         on_player={"f": {"mp3 v0"}})
        self.assertEqual(self.files(), ["f.m4a"])

    def test_rockbox_keeps_flac_for_lossless_songs_even_with_flac_off(self):
        songs = [song("f", "flac"), song("g", "flac")]
        server = FakeServer(songs=songs, playlists={"L": ("Hi-Fi", songs[:1], "#lossless")})
        cfg = self.lossless_config("rockbox", flac=False)
        cfg["sync"]["targets"] = ["starred"]
        self.run_prepare(server, cfg, player_kinds={"generic"})
        self.assertEqual(self.files(), ["f.mp3", "g.mp3"])
        self.run_prepare(server, cfg, player_kinds={"rockbox"})
        self.assertEqual(self.files(), ["f.flac", "g.mp3"])

    def test_alac_dock_never_upgrades_lossy_sources(self):
        songs = [song("f", "flac"), song("o", "ogg")]
        server = FakeServer(songs=songs)
        self.run_prepare(server, config(convert_to="alac"))
        self.assertEqual(self.files(), ["f.m4a", "o.mp3"])
        summary = self.run_prepare(server, config(convert_to="alac"))
        self.assertEqual(summary["added"], 0)     # OGG isn't "stale" every run

    def test_old_alac_files_are_redone_at_16_bit(self):
        flac = song("f", "flac", samplingRate=96000)
        server = FakeServer(songs=[flac])
        self.run_prepare(server, config(convert_to="alac"))
        path = os.path.join(self.cache, "manifest.json")
        with open(path) as f:
            manifest = json.load(f)
        manifest["tracks"][0]["encoding"] = "alac"
        with open(path, "w") as f:
            json.dump(manifest, f)
        self.assertEqual(self.run_prepare(server, config(convert_to="alac"))["added"], 1)
        with open(os.path.join(self.cache, "tracks", "f.m4a"), "rb") as f:
            self.assertIn(b"aresample=48000:osf=s16p", f.read())

    def test_a_server_without_sample_rates_gets_the_files_own(self):
        # Aurral sends no samplingRate: a 48 kHz FLAC was turned into 44.1 kHz ALAC.
        server = FakeServer(songs=[song("f", "flac"), song("k", "flac", samplingRate=44100)])
        probed = []

        def probe(path):
            probed.append(os.path.basename(path))
            return {"samplingRate": 48000, "bitDepth": 24}
        self.run_prepare(server, config(convert_to="alac"), probe_fn=probe)
        self.assertEqual(len(probed), 1)                     # only where the server didn't say
        with open(os.path.join(self.cache, "tracks", "f.m4a"), "rb") as f:
            self.assertIn(b"aresample=48000:osf=s16p", f.read())
        with open(os.path.join(self.cache, "tracks", "k.m4a"), "rb") as f:
            self.assertIn(b"aresample=44100:osf=s16p", f.read())

    def test_hires_alac_source_is_brought_down_and_aac_is_left_alone(self):
        hires = [song("d", "m4a", bitDepth=24, samplingRate=44100),
                 song("r", "m4a", bitDepth=16, samplingRate=96000, bitRate=1800)]
        keep = [song("c", "m4a", bitDepth=16, samplingRate=44100, bitRate=900),
                song("a", "m4a", bitDepth=16, samplingRate=96000, bitRate=256),
                song("n", "m4a")]
        server = FakeServer(songs=hires + keep)
        self.run_prepare(server)
        made = {t["id"]: t["encoding"] for t in self.manifest()["tracks"]}
        self.assertEqual(made, {"d": "alac 16", "r": "alac 16", "c": "original",
                                "a": "original", "n": "original"})
        self.assertEqual(self.run_prepare(server)["added"], 0)

    def test_hires_alac_already_cached_is_redone(self):
        hires = song("d", "m4a", bitDepth=24, samplingRate=96000)
        path = os.path.join(self.cache, "manifest.json")
        self.run_prepare(FakeServer(songs=[hires]))
        with open(path) as f:
            manifest = json.load(f)
        manifest["tracks"][0]["encoding"] = "original"       # as an older dock copied it
        with open(path, "w") as f:
            json.dump(manifest, f)
        self.assertEqual(self.run_prepare(FakeServer(songs=[hires]))["added"], 1)
        self.assertEqual(self.manifest()["tracks"][0]["encoding"], "alac 16")

    def test_rockbox_keeps_hires_alac(self):
        self.run_prepare(FakeServer(songs=[song("d", "m4a", bitDepth=24)]), config("rockbox"))
        self.assertEqual(self.manifest()["tracks"][0]["encoding"], "original")

    def test_alac_sample_rates(self):
        for rate, want in ((None, 44100), (22050, 22050), (44100, 44100), (48000, 48000),
                           (88200, 44100), (176400, 44100), (96000, 48000), (192000, 48000)):
            self.assertEqual(dock_prepare.alac_rate({"samplingRate": rate}), want)

    def test_changing_format_reconverts_old_files(self):
        # Switching from AAC to MP3: old .m4a conversions are replaced.
        server = FakeServer(songs=[song("f", "flac")])
        self.run_prepare(server, config(convert_to="aac"))
        self.assertEqual(self.files(), ["f.m4a"])
        summary = self.run_prepare(server, config(convert_to="mp3"))
        self.assertEqual(self.files(), ["f.mp3"])
        self.assertEqual((summary["added"], summary["removed"]), (1, 1))

    def test_rockbox_keeps_flac(self):
        self.assertFalse(needs_conversion("flac", "rockbox"))
        self.run_prepare(FakeServer(songs=[song("f", "flac")]), config("rockbox"))
        self.assertEqual(self.files(), ["f.flac"])

    def test_rockbox_without_flac_converts_only_flac(self):
        songs = [song("f", "flac"), song("o", "opus"), song("m", "mp3")]
        self.run_prepare(FakeServer(songs=songs), config("rockbox", flac=False))
        self.assertEqual(self.files(), ["f.mp3", "m.mp3", "o.opus"])
        # Turning FLAC back on swaps the conversion for the original.
        summary = self.run_prepare(FakeServer(songs=songs), config("rockbox"))
        self.assertEqual(self.files(), ["f.flac", "m.mp3", "o.opus"])
        self.assertEqual((summary["added"], summary["removed"]), (1, 1))

    def test_flac_setting_only_matters_on_a_rockbox_only_dock(self):
        self.run_prepare(FakeServer(songs=[song("f", "flac")]), config(flac=True))
        self.assertEqual(self.files(), ["f.mp3"])

    def test_second_run_downloads_nothing_new(self):
        server = FakeServer(songs=[song("a"), song("b")])
        self.run_prepare(server)
        server.downloads.clear()
        summary = self.run_prepare(server)
        self.assertEqual(server.downloads, [])
        self.assertEqual(summary["added"], 0)

    def test_unchanged_plan_not_rewritten(self):
        server = FakeServer(songs=[song("a")])
        self.run_prepare(server)
        path = os.path.join(self.cache, "manifest.json")
        before = (os.stat(path).st_mtime_ns, self.manifest()["generated"])
        os.utime(path, ns=(1, 1))                       # mark the file
        self.run_prepare(server)                        # nothing changed
        self.assertEqual(os.stat(path).st_mtime_ns, 1)  # not rewritten
        self.assertEqual(self.manifest()["generated"], before[1])
        server.songs.append(song("b"))
        self.run_prepare(server)                        # something changed
        self.assertNotEqual(os.stat(path).st_mtime_ns, 1)
        self.assertEqual(len(self.manifest()["tracks"]), 2)

    def test_playlist_read_time_doesnt_rewrite_the_plan(self):
        # Smart playlists report a new "changed" time on every read; only a
        # change in songs should rewrite manifest.json (SD card wear).
        server = FakeServer(playlists={"p1": ("Mix", [song("a")], "#ipod")})
        cfg = config()
        cfg["sync"]["playlist_tag"] = "#ipod"
        self.run_prepare(server, cfg)
        self.assertEqual([p["name"] for p in self.manifest()["playlists"]],
                         ["Favorites", "Mix"])
        path = os.path.join(self.cache, "manifest.json")
        os.utime(path, ns=(1, 1))
        self.run_prepare(server, cfg)
        self.assertEqual(os.stat(path).st_mtime_ns, 1)

    def test_unstarred_tracks_are_pruned(self):
        server = FakeServer(songs=[song("a"), song("b")])
        cfg = config()
        cfg["sync"]["removal_grace_days"] = 0             # no grace: delete at once
        self.run_prepare(server, cfg)
        server.songs = [song("a")]
        summary = self.run_prepare(server, cfg)
        self.assertEqual(self.files(), ["a.mp3"])
        self.assertEqual(summary["removed"], 1)
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["a"])

    def grace_run(self, server, days=7, now=0, **kw):
        cfg = config()
        cfg["sync"]["removal_grace_days"] = days
        return self.run_prepare(server, cfg, clock=lambda: now * dock_prepare.DAY, **kw)

    def test_removed_track_kept_for_grace_period_and_reused(self):
        server = FakeServer(songs=[song("a"), song("b")])
        self.grace_run(server, now=0)
        server.songs = [song("a")]                       # b unstarred
        summary = self.grace_run(server, now=1)
        self.assertEqual(summary["removed"], 1)
        self.assertEqual(self.files(), ["a.mp3", "b.mp3"])           # b still cached
        self.assertEqual([t["id"] for t in self.manifest()["tracks"]], ["a"])  # not planned
        self.assertEqual(self.manifest()["kept_after_removal"], 1)
        self.assertEqual(self.grace_run(server, now=2)["removed"], 0)  # not re-counted
        server.songs = [song("a"), song("b")]           # re-starred on day 3
        server.downloads.clear()
        self.grace_run(server, now=3)
        self.assertEqual(server.downloads, [])                         # reused, no download
        self.assertEqual(sorted(t["id"] for t in self.manifest()["tracks"]), ["a", "b"])

    def test_kept_track_deleted_after_grace_period(self):
        server = FakeServer(songs=[song("a"), song("b")])
        self.grace_run(server, now=0)
        server.songs = [song("a")]
        self.grace_run(server, days=7, now=1)
        self.grace_run(server, days=7, now=7.9)
        self.assertIn("b.mp3", self.files())
        self.grace_run(server, days=7, now=8.1)
        self.assertEqual(self.files(), ["a.mp3"])

    def test_low_disk_deletes_oldest_kept_first(self):
        server = FakeServer(songs=[song("a"), song("b"), song("c")])
        self.grace_run(server, now=0)
        server.songs = [song("a"), song("c")]           # b leaves on day 1
        self.grace_run(server, now=1)
        server.songs = [song("a")]                      # c leaves on day 2
        self.grace_run(server, now=2)
        usage = {"calls": 0}

        def disk(path):
            usage["calls"] += 1
            free = 0.20 if usage["calls"] == 1 else 0.30
            return Usage(100e9, 100e9 * (1 - free), 100e9 * free)
        self.grace_run(server, now=3, disk_usage=disk)
        self.assertEqual(self.files(), ["a.mp3", "c.mp3"])   # oldest (b) went first

    def test_kept_tracks_make_room_for_new_music(self):
        server = FakeServer(songs=[song("a")])
        self.grace_run(server, now=0)
        with open(os.path.join(self.cache, "tracks", "a.mp3"), "ab") as f:
            f.write(b"x" * 10_000)                       # a really takes space
        server.songs = [song("b", size=10)]             # a leaves, b arrives
        cfg = config(max_gb=0.000005)                    # 5 KB cache limit
        cfg["sync"]["removal_grace_days"] = 7
        summary = self.run_prepare(server, cfg, clock=lambda: dock_prepare.DAY)
        self.assertEqual(summary["added"], 1)
        self.assertEqual(self.files(), ["b.mp3"])

    def test_server_dropping_out_stops_the_batch(self):
        server = FakeServer(songs=[song(f"t{i}") for i in range(6)])
        server.offline_from = {f"t{i}" for i in range(2, 6)}   # Wi-Fi drops at t2
        cfg = config()
        cfg["sync"]["workers"] = 1
        summary = self.run_prepare(server, cfg)
        self.assertEqual(summary["added"], 2)
        self.assertLessEqual(len(server.downloads), 4)          # didn't try all 6
        self.assertTrue(all(not s["error"] for s in summary["skipped"]))  # not errors
        self.assertEqual(len(summary["skipped"]), 4)
        server.offline_from = set()                              # back online
        self.assertEqual(self.run_prepare(server, cfg)["added"], 4)

    def test_one_failed_track_doesnt_block_others(self):
        server = FakeServer(songs=[song("a"), song("bad"), song("c")],
                            fail_download={"bad"})
        summary = self.run_prepare(server)
        self.assertEqual(self.files(), ["a.mp3", "c.mp3"])
        self.assertEqual([s["id"] for s in summary["skipped"]], ["bad"])
        self.assertTrue(summary["skipped"][0]["error"])
        self.assertNotIn("bad", [t["id"] for t in self.manifest()["tracks"]])

    def test_leftover_partial_files_are_never_queued(self):
        # Simulate a run cut off mid-conversion.
        os.makedirs(os.path.join(self.cache, "tmp"))
        with open(os.path.join(self.cache, "tmp", "a.mp3"), "wb") as f:
            f.write(b"half")
        self.run_prepare(FakeServer(songs=[song("a")]))
        self.assertFalse(os.path.exists(os.path.join(self.cache, "tmp")))
        with open(os.path.join(self.cache, "tracks", "a.mp3"), "rb") as f:
            self.assertTrue(f.read().endswith(b":audio-a"))

    def test_stops_when_sd_card_would_pass_80_percent(self):
        nearly_full = lambda path: Usage(100e9, 79.9999e9, 20e9)   # noqa: E731
        server = FakeServer(songs=[song("a", size=10_000_000)])
        summary = self.run_prepare(server, disk_usage=nearly_full)
        self.assertEqual(server.downloads, [])
        self.assertFalse(summary["skipped"][0]["error"])   # a limit, not an error

    # A full cache and a player bigger than it: songs confirmed on the player
    # give up their cache files (cache limit here: 12,000 bytes).
    SMALL = 0.000012

    def cached(self, name, size):
        os.makedirs(os.path.join(self.cache, "tracks"), exist_ok=True)
        with open(os.path.join(self.cache, "tracks", name), "wb") as f:
            f.write(b"x" * size)

    def test_full_cache_drops_largest_track_on_the_player_for_a_new_one(self):
        self.cached("a.mp3", 6000)
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a"), song("b"), song("c", size=1500)])
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL),
                                   on_player={"a": {"mp3 v0"}, "b": {"mp3 v0"}})
        self.assertEqual(server.downloads, ["c"])
        self.assertEqual(self.files(), ["b.mp3", "c.mp3"])          # a: largest
        m = self.manifest()
        self.assertEqual([t["id"] for t in m["on_player"]], ["a"])
        self.assertEqual(m["on_player"][0]["encoding"], "mp3 v0")
        self.assertEqual(m["skipped"], [])
        self.assertEqual((summary["ready"], summary["evicted"]), (3, 1))

    def test_full_cache_never_drops_a_track_the_player_lacks(self):
        self.cached("a.mp3", 6000)
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a"), song("b"), song("c", size=1500)])
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL),
                                   on_player={"a": {"mp3 v0"}})
        self.assertEqual(summary["evicted"], 1)                      # only a can go
        self.assertIn("b.mp3", self.files())
        self.cached("d.mp3", 6000)                                    # full again
        server.songs.append(song("e", size=1500))
        server.songs.append(song("d"))
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL),
                                   on_player={"a": {"mp3 v0"}})
        self.assertEqual(summary["evicted"], 0)
        self.assertEqual([s["id"] for s in summary["skipped"]], ["e"])
        self.assertNotIn("e", server.downloads[1:])

    def test_full_cache_drops_songs_not_played_lately_before_larger_ones(self):
        now = 1_800_000_000
        self.cached("a.mp3", 6000)                      # largest, but played last week
        self.cached("b.mp3", 5000)                      # not played in 4 months
        server = FakeServer(songs=[song("a"), song("b"), song("c", size=1500)])
        held = {"a": {"mp3 v0"}, "b": {"mp3 v0"}}
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL), on_player=held,
                                   clock=lambda: now,
                                   plays={"a": now - 7 * 86400, "b": now - 120 * 86400})
        self.assertEqual(summary["evicted"], 1)
        self.assertEqual(self.files(), ["a.mp3", "c.mp3"])

    def test_nothing_dropped_for_songs_no_player_has_room_for(self):
        self.cached("a.mp3", 6000)
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a"), song("b"), song("c", size=1500)])
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL),
                                   on_player={"a": {"mp3 v0"}, "b": {"mp3 v0"}},
                                   players_full=True)
        self.assertEqual(summary["evicted"], 0)
        self.assertEqual(self.files(), ["a.mp3", "b.mp3"])
        self.assertNotIn("c", server.downloads)
        self.assertEqual([s["id"] for s in summary["skipped"]], ["c"])

    def test_songs_waiting_for_a_full_player_dont_ask_for_a_sync(self):
        def args(remove=0, full=1):
            return ["idle", "--pending-add", "1752", "--pending-remove", str(remove),
                    "--pending-lossless", "0", "--pending-format", "0",
                    "--player-full", str(full)]
        self.assertFalse(dock_prepare.has_pending(args()))
        self.assertTrue(dock_prepare.has_pending(args(remove=3)))     # removals make room
        self.assertTrue(dock_prepare.has_pending(args(full=0)))

    def test_navidromes_play_date_counts_and_never_played_goes_first(self):
        now = datetime(2026, 10, 30, tzinfo=timezone.utc).timestamp()
        self.cached("a.mp3", 6000)
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a", played="2026-10-01T10:00:00Z"), song("b"),
                                   song("c", size=1500)])
        self.run_prepare(server, cfg=config(max_gb=self.SMALL), clock=lambda: now,
                         on_player={"a": {"mp3 v0"}, "b": {"mp3 v0"}})
        self.assertEqual(self.files(), ["a.mp3", "c.mp3"])

    def test_recent_play_months_zero_goes_by_size_alone(self):
        now = 1_800_000_000
        self.cached("a.mp3", 6000)
        self.cached("b.mp3", 5000)
        cfg = config(max_gb=self.SMALL)
        cfg["sync"]["recent_play_months"] = 0
        self.run_prepare(FakeServer(songs=[song("a"), song("b"), song("c", size=1500)]), cfg,
                         on_player={"a": {"mp3 v0"}, "b": {"mp3 v0"}}, clock=lambda: now,
                         plays={"a": now})
        self.assertEqual(self.files(), ["b.mp3", "c.mp3"])

    def test_bad_play_date_is_ignored(self):
        self.assertEqual(dock_prepare.last_played_at(song("a", played="bad"), {"a": 5}), 5)

    def test_held_tracks_dont_push_each_other_out(self):
        # The player has both; only b fits. No churn: a stays uncached.
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a", size=5000), song("b")])
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL),
                                   on_player={"a": {"mp3 v0"}, "b": {"mp3 v0"}})
        self.assertEqual(server.downloads, [])
        self.assertEqual(self.files(), ["b.mp3"])
        self.assertEqual([t["id"] for t in self.manifest()["on_player"]], ["a"])
        self.assertEqual((summary["skipped"], summary["ready"]), ([], 2))

    def test_progress_counts_what_the_players_lack(self):
        # 2026-11-11: "Converting 3/1,026" while 657 of them were on the iPod and never
        # fetched (the cache was full)
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a", size=5000), song("b"), song("c", size=1000)])
        seen = []
        self.run_prepare(server, cfg=config(max_gb=self.SMALL),
                         on_player={"a": {"mp3 v0"}, "b": {"mp3 v0"}},
                         on_progress=lambda done, total, *rest: seen.append(total))
        self.assertEqual(server.downloads, ["c"])
        self.assertEqual(seen, [1])

    def test_a_dropped_track_isnt_fetched_back_when_room_frees_up(self):
        # 2026-12-18: dropped for a new song, fetched back when room freed up, dropped
        # again for the next one: the same files rewritten on the SD card all week.
        self.cached("a.mp3", 6000)
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a"), song("b"), song("c", size=1500)])
        held = {"a": {"mp3 v0"}, "b": {"mp3 v0"}}
        self.run_prepare(server, cfg=config(max_gb=self.SMALL), on_player=held)
        self.assertEqual(self.files(), ["b.mp3", "c.mp3"])            # a dropped
        server.songs = [song("a"), song("b")]                          # c leaves: room
        cfg = config(max_gb=self.SMALL)
        cfg["sync"]["removal_grace_days"] = 0
        summary = self.run_prepare(server, cfg=cfg, on_player=held)
        self.assertEqual(server.downloads, ["c"])                      # a not again
        self.assertEqual(self.files(), ["b.mp3"])
        self.assertEqual([t["id"] for t in self.manifest()["on_player"]], ["a"])
        self.assertEqual(summary["ready"], 2)
        # A player that lacks it gets it back.
        self.run_prepare(server, cfg=cfg, on_player={"b": {"mp3 v0"}})
        self.assertEqual(server.downloads, ["c", "a"])

    def test_held_tracks_are_still_cached_while_there_is_room(self):
        server = FakeServer(songs=[song("a")])
        self.run_prepare(server, on_player={"a": {"mp3 v0"}})
        self.assertEqual(self.files(), ["a.mp3"])
        self.assertEqual(self.manifest()["on_player"], [])

    def test_track_on_the_player_in_an_old_encoding_isnt_held(self):
        # It needs the new file to be replaced, so it's never dropped.
        self.cached("a.mp3", 6000)
        self.cached("b.mp3", 5000)
        server = FakeServer(songs=[song("a"), song("b"), song("c", size=1500)])
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL),
                                   on_player={"a": {"mp3 v2"}, "b": {"mp3 v0", None}})
        self.assertEqual(self.files(), ["a.mp3", "c.mp3"])            # b went, not a
        self.assertEqual(summary["evicted"], 1)

    # A Rockbox-only dock that also serves a basic music player.
    def rockbox_formats(self, kinds, device="rockbox"):
        songs = [song("o", "ogg"), song("f", "flac"), song("m", "mp3"), song("a", "m4a")]
        self.run_prepare(FakeServer(songs=songs), config(device), player_kinds=kinds)
        return self.files()

    def test_rockbox_dock_keeps_server_formats_with_only_rockbox_players(self):
        self.assertEqual(self.rockbox_formats({"rockbox"}), ["a.m4a", "f.flac", "m.mp3", "o.ogg"])

    def test_rockbox_dock_keeps_server_formats_before_any_player_synced(self):
        self.assertEqual(self.rockbox_formats(set()), ["a.m4a", "f.flac", "m.mp3", "o.ogg"])

    def test_basic_player_on_a_rockbox_dock_gets_files_it_can_play(self):
        self.assertEqual(self.rockbox_formats({"rockbox", "generic"}),
                         ["a.m4a", "f.mp3", "m.mp3", "o.mp3"])
        self.assertEqual({t["id"]: t["encoding"] for t in self.manifest()["tracks"]},
                         {"o": "mp3 v0", "f": "mp3 v0", "m": "original", "a": "original"})

    def test_formats_follow_the_player_list_both_ways(self):
        self.rockbox_formats({"rockbox"})
        self.assertEqual(self.rockbox_formats({"rockbox", "generic"}),
                         ["a.m4a", "f.mp3", "m.mp3", "o.mp3"])
        self.assertEqual(self.rockbox_formats({"rockbox"}), ["a.m4a", "f.flac", "m.mp3", "o.ogg"])

    def test_unreadable_record_keeps_last_runs_formats(self):
        self.rockbox_formats({"generic"})
        self.assertEqual(self.rockbox_formats(None), ["a.m4a", "f.mp3", "m.mp3", "o.mp3"])

    def test_stock_dock_is_unaffected_by_a_basic_player(self):
        self.assertEqual(serves("stock_ipod", {"stock", "generic"}), "stock_ipod")

    def test_alac_setting_still_gives_a_basic_player_mp3(self):
        self.assertEqual(dock_prepare.song_format(song("f"), "rockbox_basic", "alac"), "mp3")

    def test_lossless_tag_on_a_mixed_rockbox_dock_keeps_flac_for_rockbox_only(self):
        flac = song("f", "flac")
        cfg = self.lossless_config("rockbox", flac=False)
        self.run_prepare(self.lossless_server(flac), cfg, player_kinds={"rockbox", "generic"})
        self.assertEqual(self.files(), ["f.flac"])
        self.run_prepare(self.lossless_server(flac), cfg, player_kinds={"generic"})
        self.assertEqual(self.files(), ["f.mp3"])

    def test_favorite_rating_reaches_the_plan_and_zero_turns_it_off(self):
        server = FakeServer(songs=[song("a")])
        self.run_prepare(server)
        self.assertEqual(self.manifest()["favorite_rating"], 4)
        cfg = config()
        cfg["sync"]["favorite_rating"] = 0
        self.run_prepare(server, cfg)
        self.assertNotIn("favorite_rating", self.manifest())

    def test_an_album_gets_one_album_artist(self):
        songs = [song("a", albumId="x", albumArtist="Band", track=1),
                 song("b", albumId="x", albumArtist="Band & Guest", track=2),
                 song("c", albumId="x", albumArtist="Band", track=3),
                 song("d", albumId="y", album="Other", artist="Solo")]   # none: its artist
        self.run_prepare(FakeServer(songs=songs))
        artists = {t["id"]: t["album_artist"] for t in self.manifest()["tracks"]}
        self.assertEqual(artists, {"a": "Band", "b": "Band", "c": "Band", "d": "Solo"})

    def test_singles_grouped_once_with_lookups_remembered(self):
        songs = [song(f"s{i}", albumId=f"al{i}", album=f"Al {i}") for i in range(4)]
        calls = []

        class Server(FakeServer):
            def call(self, method, **kw):
                if method == "getAlbum":
                    calls.append(kw["id"])
                    return {"album": {"id": kw["id"], "name": "x", "songCount": 1, "song": []}}
                return super().call(method, **kw)
        server = Server(songs=songs)
        self.run_prepare(server)
        tracks = self.manifest()["tracks"]
        self.assertEqual({t["album"] for t in tracks}, {"Artist Singles"})
        self.assertEqual({t["album_artist"] for t in tracks}, {"Artist"})   # one album
        self.assertEqual(sorted(t["folder_album"] for t in tracks), [f"Al {i}" for i in range(4)])
        made = len(calls)
        generated = self.manifest().get("generated")
        self.run_prepare(Server(songs=[dict(s) for s in songs]))
        self.assertEqual(len(calls), made)                    # remembered
        self.assertEqual(self.manifest().get("generated"), generated)   # plan unchanged

    def test_release_types_come_from_musicbrainz_when_the_server_sends_none(self):
        # Aurral (2026-11-25) sends no releaseTypes: a 2-song single (two different
        # titles) and a 1-song album were told apart only by track counts. MusicBrainz
        # names them, asked once per release group; the answers stay in the plan.
        rg = "album:release-group:%s-0000-0000-0000-000000000000"
        songs = ([song(f"s{i}", albumId=rg % f"0000000{i}", album=f"Single {i}")
                  for i in range(3)]
                 + [song("t1", albumId=rg % "00000003", album="Single 3", title="One"),
                    song("t2", albumId=rg % "00000003", album="Single 3", title="Two"),
                    song("lp", albumId=rg % "00000004", album="Album")])

        class Server(FakeServer):
            def call(self, method, **kw):
                if method == "getAlbum":
                    n = sum(s["albumId"] == kw["id"] for s in songs)
                    return {"album": {"id": kw["id"], "name": "x", "songCount": n,
                                      "song": [{"title": s["title"]} for s in songs
                                               if s["albumId"] == kw["id"]]}}
                return super().call(method, **kw)
        asked = []

        def fetch(url):
            asked.append(url)
            return {"primary-type": "Album" if "00000004" in url else "Single"}
        cfg = config()
        cfg["sync"]["genre_lookup"] = True
        self.run_prepare(Server(songs=songs), cfg, genre_fetch=fetch)
        albums = {t["id"]: t["album"] for t in self.manifest()["tracks"]}
        self.assertEqual(albums["t1"], "Artist Singles")      # two titles, but a single
        self.assertEqual(albums["t2"], "Artist Singles")
        self.assertEqual(albums["lp"], "Album")               # one song, but an album
        self.assertEqual(len([u for u in asked if "release-group/" in u]), 5)
        self.assertTrue(all(sh.get("asked") for sh in
                            self.manifest()["release_shapes"].values()))
        asked.clear()
        self.run_prepare(Server(songs=[dict(s) for s in songs]), cfg, genre_fetch=fetch)
        self.assertFalse([u for u in asked if "release-group/" in u])   # remembered

    def test_a_singles_playlist_gathers_lone_songs_until_their_album_comes(self):
        loose = [song("x1", albumId="ax", album="X Album", artist="Xa"),
                 song("y1", albumId="ay", album="Y Album", artist="Ya")]
        server = FakeServer(playlists={"p1": ("Discovery", loose, "new finds #Singles")})
        self.run_prepare(server, self.singles_config())
        albums = {t["id"]: (t["album"], t["album_artist"]) for t in self.manifest()["tracks"]}
        self.assertEqual(albums, {"x1": ("Discovery Singles", "Various Artists"),
                                  "y1": ("Discovery Singles", "Various Artists")})
        # The rest of X Album gets starred: x1 goes back to its album
        server = FakeServer(songs=[song("x2", albumId="ax", album="X Album", artist="Xa")],
                            playlists={"p1": ("Discovery", [   # fresh, as a server sends
                                song("x1", albumId="ax", album="X Album", artist="Xa"),
                                song("y1", albumId="ay", album="Y Album", artist="Ya")],
                                "new finds #Singles")})
        self.run_prepare(server, self.singles_config())
        albums = {t["id"]: t["album"] for t in self.manifest()["tracks"]}
        self.assertEqual(albums, {"x1": "X Album", "x2": "X Album", "y1": "Discovery Singles"})

    def test_every_synced_playlist_gathers_lone_songs_by_default(self):
        """playlist_singles (user, 2026-11-25): no #singles tag needed. Favorites
        (starred) is never a singles list."""
        def server():                                   # fresh dicts, as a server sends
            return FakeServer(
                songs=[song("s1", albumId="as", album="S Album", artist="Sa")],
                playlists={"p1": ("Road Trip #ipod",
                                  [song("x1", albumId="ax", album="X Album", artist="Xa")])})
        cfg = config()
        cfg["sync"].update(playlist_tag="#ipod", singles_tag="#singles",
                           playlist_singles=True)
        self.run_prepare(server(), cfg)
        albums = {t["id"]: t["album"] for t in self.manifest()["tracks"]}
        self.assertEqual(albums, {"x1": "Road Trip Singles", "s1": "S Album"})
        cfg["sync"]["playlist_singles"] = False             # back to tagged only
        self.run_prepare(server(), cfg)
        albums = {t["id"]: t["album"] for t in self.manifest()["tracks"]}
        self.assertEqual(albums, {"x1": "X Album", "s1": "S Album"})

    def test_playlist_singles_with_songs_that_have_no_album_id(self):
        """Some Aurral songs come without albumId (2026-11-25): such a song is the
        only song of its album, and the run doesn't stop."""
        bare = song("x1", album="Loose", artist="Xa")
        bare.pop("albumId", None)
        server = FakeServer(playlists={"p1": ("Road Trip #ipod", [bare])})
        cfg = config()
        cfg["sync"].update(playlist_tag="#ipod", playlist_singles=True)
        self.run_prepare(server, cfg)
        albums = {t["id"]: t["album"] for t in self.manifest()["tracks"]}
        self.assertEqual(albums, {"x1": "Road Trip Singles"})

    def test_a_tools_prefix_comes_off_playlist_names_on_the_player(self):
        name = __import__("dock_prepare").player_playlist_name
        self.assertEqual(name("MixSync: Discovery", ["MixSync:"]), "Discovery")
        self.assertEqual(name("mixsync:M: Top Songs", ["MixSync:"]), "M: Top Songs")
        self.assertEqual(name("M: Top Songs", ["MixSync:"]), "M: Top Songs")
        self.assertEqual(name("MixSync:", ["MixSync:"]), "MixSync:")       # nothing left
        loose = [song("x1", albumId="ax", album="X Album")]
        server = FakeServer(playlists={"p1": ("MixSync: Discovery", loose, "#singles")})
        cfg = self.singles_config()
        cfg["sync"]["playlist_prefixes"] = ["MixSync:"]
        self.run_prepare(server, cfg)
        plan = self.manifest()
        self.assertEqual([(p["name"], p["target"]) for p in plan["playlists"]
                          if p["target"] != "starred"],
                         [("Discovery", "playlist:MixSync: Discovery")])
        self.assertEqual(plan["tracks"][0]["album"], "Discovery Singles")

    def test_two_playlists_of_one_name_both_reach_the_player(self):
        # 2026-11-10: two "MixSync: Discovery" shared one key, so the player kept one,
        # overwritten by the other's songs at every sync
        server = FakeServer(playlists={"p1": ("Discovery", [song("a")], "#ipod"),
                                       "p2": ("Discovery", [song("b")], "#ipod")})
        self.run_prepare(server, config(targets=()) | {"sync": {**config()["sync"],
                                                                 "targets": [],
                                                                 "playlist_tag": "#ipod"}})
        lists = [(p["name"], p["target"], p["song_ids"]) for p in self.manifest()["playlists"]]
        self.assertEqual(lists, [("Discovery", "playlist:Discovery", ["a"]),
                                 ("Discovery (2)", "playlist:Discovery [p2]", ["b"])])

    def singles_config(self):
        cfg = config()
        cfg["sync"]["singles_tag"] = "#singles"
        return cfg

    def test_label_compilations_listed_as_one_artist_looked_up_once(self):
        # 2026-11-10: Chillhop releases beyond "Chillhop Essentials"
        songs = [song("c1", artist="Aso", albumId="ch1", album="Lofi Fall",
                      displayAlbumArtist="Various Artists"),
                 song("c2", artist="Psalm Trees", albumId="ch2", album="Fireside",
                      displayAlbumArtist="Psalm Trees"),
                 song("c3", artist="Nymano", albumId="ch3", album="Summer 2020",
                      displayAlbumArtist="Chillhop Music")]
        meta = {"ch1": {"recordLabels": [{"name": "Chillhop Music"}], "isCompilation": True},
                "ch2": {"recordLabels": [{"name": "Chillhop Music"}]},     # one artist's album
                "ch3": {}}                                           # no label tag at all
        calls = []

        class Server(FakeServer):
            def call(self, method, **kw):
                if method == "getAlbum":
                    calls.append(kw["id"])
                    return {"album": {"id": kw["id"], "name": "x", "song": [],
                                      **meta[kw["id"]]}}
                return super().call(method, **kw)
        cfg = config()
        cfg["sync"]["compilation_albums"] = ["label:Chillhop = Chillhop Releases"]
        self.run_prepare(Server(songs=songs), cfg)
        names = {t["id"]: (t["artist"], t["title"]) for t in self.manifest()["tracks"]}
        self.assertEqual(names, {"c1": ("Chillhop Releases", "Song c1 (feat. Aso)"),
                                 "c2": ("Psalm Trees", "Song c2"),
                                 "c3": ("Chillhop Releases", "Song c3 (feat. Nymano)")})
        self.assertEqual(sorted(calls), ["ch1", "ch2", "ch3"])
        calls.clear()
        self.run_prepare(Server(songs=[dict(s) for s in songs]), cfg)
        self.assertEqual(calls, [])                                   # remembered in the plan

    def test_making_room_on_players_is_off_unless_turned_on(self):
        server = FakeServer(songs=[song("a")])
        self.run_prepare(server)
        self.assertNotIn("make_room_months", self.manifest())
        self.assertNotIn("make_room_albums", self.manifest())
        cfg = config()
        cfg["sync"]["make_room"] = True
        self.run_prepare(server, cfg)
        self.assertEqual(self.manifest()["make_room_months"], 3)
        self.assertIs(self.manifest()["make_room_albums"], True)       # by album by default
        cfg["sync"]["make_room_albums"] = False
        self.run_prepare(server, cfg)
        self.assertNotIn("make_room_albums", self.manifest())

    # Lossless songs and a full cache.
    def test_dropped_alac_keeps_its_size_and_isnt_fetched_again(self):
        server = FakeServer(songs=[song("c", size=1500), song("d")],
                            playlists={"L": ("Hi-Fi", [song("a", size=5000)], "#ipod #lossless")})
        cfg = self.lossless_config(max_gb=self.SMALL)
        cfg["sync"]["targets"] = ["starred"]
        self.cached("a.m4a", 6000)
        self.cached("d.mp3", 5000)
        held = {"a": {"alac 16"}}
        self.run_prepare(server, cfg, on_player=held)
        self.assertEqual(self.files(), ["c.mp3", "d.mp3"])
        entries = [(t["id"], t["size"], t["encoding"]) for t in self.manifest()["on_player"]]
        self.assertEqual(entries, [("a", 6000, "alac 16")])
        before = list(server.downloads)
        self.run_prepare(server, cfg, on_player=held)
        self.assertEqual(server.downloads, before)
        self.assertEqual(self.manifest()["on_player"][0]["size"], 6000)

    def test_song_dropped_as_mp3_then_tagged_lossless_stays_until_its_alac_is_ready(self):
        server = FakeServer(songs=[song("x")],
                            playlists={"L": ("Hi-Fi", [song("a", size=5000)], "#ipod #lossless")})
        cfg = self.lossless_config(max_gb=self.SMALL)
        cfg["sync"]["targets"] = ["starred"]
        self.cached("x.mp3", 11000)                   # the player lacks it: can't be dropped
        self.run_prepare(server, cfg, on_player={"a": {"mp3 v0"}})
        m = self.manifest()
        self.assertEqual(m["on_player"], [])
        self.assertEqual([(s["id"], s["encoding"]) for s in m["skipped"]], [("a", "alac 16")])
        self.assertGreater(m["skipped"][0]["estimate"], 0)

    def test_estimated_sizes(self):
        device = config()["device"]
        cd = song("a", size=30_000_000)
        hires = dict(cd, size=112_000_000, bitDepth=24, samplingRate=96000)
        self.assertEqual(dock_prepare.estimated_size(cd, None, device), 30_000_000)
        self.assertEqual(dock_prepare.estimated_size(cd, "alac", device), 30_000_000)
        self.assertAlmostEqual(dock_prepare.estimated_size(hires, "alac", device) / 1e6, 37.3, 0)
        self.assertEqual(dock_prepare.estimated_size(cd, "mp3", device), 200 * 245 * 125)
        self.assertEqual(dock_prepare.estimated_size(cd, "mp3", dict(device, mp3_quality="320k")),
                         200 * 320 * 125)

    # Concurrent batches: the plan is handed over mid-run.
    def batch_run(self, batch, cores, n=4):
        cfg = config()
        cfg["sync"].update(workers=1, sync_batch_size=batch)   # 2 in flight at a time
        server = FakeServer(songs=[song(f"b{i}") for i in range(n)])
        handed = []

        def on_batch(manifest):
            with open(os.path.join(self.cache, "manifest.json")) as f:
                self.assertEqual(json.load(f), manifest)              # on disk first
            handed.append(manifest)
        summary = self.run_prepare(server, cfg=cfg, on_batch=on_batch, cpu_count=cores)
        return summary, handed

    def test_batches_hand_over_every_song_ready_or_waiting(self):
        summary, handed = self.batch_run(batch=1, cores=4)
        self.assertGreaterEqual(len(handed), 1)
        self.assertEqual(summary["batches"], len(handed))
        everyone = {f"b{i}" for i in range(4)}
        for m in handed:
            ready = {t["id"] for t in m["tracks"]}
            waiting = {s["id"] for s in m["skipped"]}
            self.assertEqual(ready | waiting, everyone)      # nothing can be removed
            self.assertFalse(ready & waiting)
            self.assertTrue(all(s["reason"] == "waiting to be prepared" and not s["error"]
                                for s in m["skipped"]))
            self.assertTrue(m["interim"])                     # a sync stays on for more
        self.assertLess(len(handed[0]["tracks"]), 4)
        final = self.manifest()                               # the real plan replaces it
        self.assertEqual(({t["id"] for t in final["tracks"]}, final["skipped"]),
                         (everyone, []))
        self.assertNotIn("interim", final)

    def test_auto_batches_are_a_twentieth_of_the_run_within_25_to_500(self):
        size = dock_prepare.batch_size
        self.assertEqual([size("auto", n, 4) for n in (0, 10, 81, 500, 1000, 1001, 10000, 40000)],
                         [25, 25, 25, 25, 50, 51, 500, 500])
        self.assertEqual(size(40, 1000, 4), 40)              # a number is used as is
        self.assertEqual(size(0, 1000, 4), 0)                # off
        self.assertEqual(size("auto", 1000, 1), 0)           # one core: never

    def test_no_batches_on_one_core_or_when_off(self):
        self.assertEqual(self.batch_run(batch=1, cores=1)[1], [])
        self.tmp.cleanup()
        os.makedirs(self.cache)
        self.assertEqual(self.batch_run(batch=0, cores=4)[1], [])

    def test_stops_at_cache_limit(self):
        self.cached("a.mp3", 9000)                    # already cached, not on a player
        server = FakeServer(songs=[song("a"), song("b", size=2000)])
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL))
        self.assertEqual(summary["ready"], 1)
        self.assertIn("max_cache_gb", summary["skipped"][0]["reason"])

    # A song bigger than half the room the cache can ever have would stop
    # every run at it (a tiny SD card, a long mix as FLAC): skipped instead.
    def test_a_song_too_big_for_the_cache_is_skipped_and_the_rest_still_come(self):
        server = FakeServer(songs=[song("big", size=7000), song("c", size=1000)])
        summary = self.run_prepare(server, cfg=config(max_gb=self.SMALL))   # 12 KB of room
        self.assertEqual(self.files(), ["c.mp3"])
        self.assertEqual([s["id"] for s in summary["skipped"]], ["big"])
        self.assertIn("too big", summary["skipped"][0]["reason"])
        self.assertFalse(summary["skipped"][0]["error"])
        self.assertEqual([s["id"] for s in self.manifest()["skipped"]], ["big"])  # kept on players

    def test_room_counts_what_else_is_on_the_sd_card(self):
        # 80% of a 100 KB card, 70 KB of it taken by other things: 10 KB of room.
        card = lambda path: Usage(100_000, 70_000, 30_000)   # noqa: E731
        server = FakeServer(songs=[song("big", size=6000), song("c", size=1000)])
        summary = self.run_prepare(server, disk_usage=card)
        self.assertEqual([s["id"] for s in summary["skipped"]], ["big"])
        self.assertEqual(self.files(), ["c.mp3"])

    def test_cache_room_is_the_smaller_limit(self):
        os.makedirs(os.path.join(self.cache, "tracks"))
        self.cached("x.mp3", 5000)
        card = lambda path: Usage(100_000, 25_000, 75_000)   # noqa: E731
        # the card leaves 80,000 - (25,000 - 5,000 cached) = 60,000
        self.assertEqual(dock_prepare.cache_room(self.cache, 1e9, card), 60_000)
        self.assertEqual(dock_prepare.cache_room(self.cache, 40_000, card), 40_000)

    def test_queued_tracks_dont_count_against_the_cache_limit(self):
        # Each FLAC reserves 2x 300 KB while it's being prepared. Ten of them
        # reserved at once (6 MB) would pass the 2 MB limit, but only the
        # ones in progress hold space, and the finished files are tiny.
        server = FakeServer(songs=[song(f"t{i}", size=300_000) for i in range(10)])
        cfg = config(max_gb=0.002)
        cfg["sync"]["workers"] = 1
        summary = self.run_prepare(server, cfg)
        self.assertEqual(summary["skipped"], [])
        self.assertEqual(summary["added"], 10)

    def test_dry_run_touches_nothing(self):
        server = FakeServer(songs=[song("a")])
        self.run_prepare(server, dry_run=True)
        self.assertEqual(server.downloads, [])
        self.assertEqual(os.listdir(self.cache), [])

    def test_progress_screen_names_the_track(self):
        shown = []
        self.run_prepare(FakeServer(songs=[song("a")]),
                         show=lambda *a: shown.append(a))
        self.assertEqual(shown[0][:5], ("preparing", "--done", "0", "--total", "1"))
        self.assertIn("Converting: Artist - Song a", shown[0])


try:
    import io
    from PIL import Image, ImageDraw
    from mutagen.id3 import APIC, ID3
    HAVE_COVER_TOOLS = True
except ImportError:
    HAVE_COVER_TOOLS = False


@unittest.skipUnless(HAVE_COVER_TOOLS, "needs Pillow and mutagen (the Pi venv)")
class ShrinkCoverTests(unittest.TestCase):
    AUDIO = b"\xff\xfb\x90\x00" * 5000          # stands in for MP3 frames

    def make_mp3(self, size_px, fmt="JPEG"):
        f = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        f.write(self.AUDIO)
        f.close()
        self.addCleanup(os.remove, f.name)
        buf = io.BytesIO()
        Image.new("RGB", (size_px, size_px), (200, 30, 90)).save(buf, fmt)
        tags = ID3()
        tags.add(APIC(encoding=3, mime=f"image/{fmt.lower()}", type=3, desc="", data=buf.getvalue()))
        tags.save(f.name, v2_version=3)
        return f.name

    def audio_bytes(self, path):
        with open(path, "rb") as f:
            data = f.read()
        return data[data.index(self.AUDIO[:4]):]

    def cover(self, path):
        pic = ID3(path).getall("APIC")[0]
        return Image.open(io.BytesIO(pic.data)), pic

    def test_big_cover_shrunk_audio_untouched(self):
        path = self.make_mp3(2000)
        before = self.audio_bytes(path)
        self.assertEqual(dock_prepare.shrink_cover(path), "shrunk")
        im, pic = self.cover(path)
        self.assertEqual(im.size, (600, 600))
        self.assertEqual(pic.mime, "image/jpeg")
        self.assertEqual(self.audio_bytes(path), before)
        self.assertEqual(ID3(path).version[1], 3)          # still ID3v2.3

    def test_small_jpeg_kept(self):
        path = self.make_mp3(500)
        self.assertEqual(dock_prepare.shrink_cover(path), "kept")

    def test_png_cover_becomes_jpeg(self):
        path = self.make_mp3(500, fmt="PNG")
        self.assertEqual(dock_prepare.shrink_cover(path), "shrunk")
        self.assertEqual(self.cover(path)[0].format, "JPEG")

    # A cover too big to decode in the Pi's memory is removed, not decoded:
    # the file then gets Navidrome's 600 px cover instead.
    def test_cover_too_big_to_decode_is_removed(self):
        path = self.make_mp3(2000, fmt="PNG")                   # 4 MP, limit 1 MP
        before = self.audio_bytes(path)
        with mock.patch.object(prepare_covers, "max_cover_pixels", return_value=1_000_000), \
                mock.patch("PIL.Image.Image.convert", side_effect=AssertionError("decoded")):
            self.assertEqual(dock_prepare.shrink_cover(path), "none")
        self.assertEqual(ID3(path).getall("APIC"), [])
        self.assertEqual(self.audio_bytes(path), before)
        server = self.CoverServer(self.png(1000))
        t = {"id": "s1", "albumId": "alb"}
        self.assertEqual(dock_prepare.add_server_cover(path, t, server, {}), "navidrome")
        self.assertEqual(self.cover(path)[0].size, (600, 600))

    def test_big_jpeg_is_decoded_at_reduced_scale_not_removed(self):
        path = self.make_mp3(2000)                              # JPEG: draft -> 1000 px
        with mock.patch.object(prepare_covers, "max_cover_pixels", return_value=1_100_000):
            self.assertEqual(dock_prepare.shrink_cover(path), "shrunk")
        self.assertEqual(self.cover(path)[0].size, (600, 600))

    def test_cover_limit_follows_the_memory(self):
        with mock.patch.object(dock_prepare.os, "sysconf",
                               side_effect=lambda k: 4096 if k == "SC_PAGE_SIZE" else 101_376):
            self.assertEqual(dock_prepare.max_cover_pixels(), int(415_236_096 * 0.25 / 10))

    def test_album_cover_decoded_once(self):
        a, b = self.make_mp3(2000), self.make_mp3(2000)
        cache = {}
        dock_prepare.shrink_cover(a, cache)
        dock_prepare.shrink_cover(b, cache)
        self.assertEqual(len(cache), 1)

    def test_no_tag_or_cover(self):
        f = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        f.write(self.AUDIO)
        f.close()
        self.addCleanup(os.remove, f.name)
        self.assertEqual(dock_prepare.shrink_cover(f.name), "none")

    # Navidrome's cover for files without one (e.g. art in a folder cover.jpg).
    def bare_mp3(self):
        f = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        f.write(self.AUDIO)
        f.close()
        self.addCleanup(os.remove, f.name)
        return f.name

    class CoverServer:
        def __init__(self, image=None, network=False):
            self.image, self.network, self.fetches = image, network, []

        def cover_art(self, cover_id, size=None):
            self.fetches.append((cover_id, size))
            if self.network:
                raise SubsonicError("getCoverArt: can't reach server", network=True)
            if self.image is None:
                raise SubsonicError("getCoverArt: not found (code 70)", code=70)
            return self.image

    def png(self, px, color=(10, 200, 90)):
        buf = io.BytesIO()
        Image.new("RGB", (px, px), color).save(buf, "PNG")
        return buf.getvalue()

    def test_same_picture_tells_a_resend_from_a_new_cover(self):
        from prepare_covers import same_picture

        def art(px, title=(255, 255, 255), frame=(20, 200, 190), q=90):
            im = Image.new("RGB", (px, px), (240, 240, 240))
            d = ImageDraw.Draw(im)
            d.rectangle([px // 8, px // 8, px * 7 // 8, px * 7 // 8], fill=frame)
            d.rectangle([px // 4, px // 4, px * 3 // 4, px * 3 // 4], fill=(0, 0, 0))
            d.ellipse([px * 3 // 8, px * 3 // 8, px * 5 // 8, px * 5 // 8], fill=title)
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=q)
            return buf.getvalue()
        self.assertTrue(same_picture(art(512), art(500, q=70)))       # resized, recompressed
        self.assertFalse(same_picture(art(512), art(512, frame=(150, 150, 150))))  # colour
        self.assertFalse(same_picture(art(512), art(512, title=(250, 30, 30))))
        self.assertFalse(same_picture(art(512), b"not an image"))

    def test_a_webp_cover_from_the_server_goes_in_as_jpeg(self):
        # Aurral sends covers as WebP; the iPod reads only JPEG (and PNG).
        from PIL import features
        if not features.check("webp"):
            self.skipTest("Pillow without WebP")
        buf = io.BytesIO()
        Image.new("RGB", (300, 300), (200, 20, 90)).save(buf, "WEBP")
        path = self.bare_mp3()
        t = {"id": "s1", "coverArt": "al-1", "albumId": "alb"}
        self.assertEqual(dock_prepare.add_server_cover(path, t, self.CoverServer(buf.getvalue()),
                                                       {}), "navidrome")
        im, pic = self.cover(path)
        self.assertEqual((im.format, pic.mime, im.size), ("JPEG", "image/jpeg", (300, 300)))

    def test_server_cover_embedded_as_600px_jpeg(self):
        path = self.bare_mp3()
        server = self.CoverServer(self.png(1000))
        t = {"id": "s1", "coverArt": "dc-alb:1_0", "albumId": "alb"}
        self.assertEqual(dock_prepare.add_server_cover(path, t, server, {}), "navidrome")
        im, pic = self.cover(path)
        self.assertEqual((im.format, im.size, pic.mime), ("JPEG", (600, 600), "image/jpeg"))
        self.assertEqual(self.audio_bytes(path), self.AUDIO)
        self.assertEqual(server.fetches, [("dc-alb:1_0", 600)])   # the song's own ID

    def test_server_cover_fetched_once_per_album(self):
        server, images = self.CoverServer(self.png(300)), {}
        t = {"id": "s1", "albumId": "alb"}
        for _ in range(3):
            dock_prepare.add_server_cover(self.bare_mp3(), t, server, images)
        self.assertEqual(server.fetches, [("alb", 600)])

    def test_server_without_cover(self):
        path = self.bare_mp3()
        result = dock_prepare.add_server_cover(path, {"id": "s1", "albumId": "alb"},
                                               self.CoverServer(None), {})
        self.assertEqual(result, "missing")
        self.assertEqual(dock_prepare.shrink_cover(path), "none")

    def test_prepare_rechecks_cached_tracks_without_covers(self):
        with tempfile.TemporaryDirectory() as cache:
            server = FakeServer(songs=[song("a1", suffix="mp3", coverArt="dc-x"),
                                       song("b1", suffix="mp3", albumId="nope")])
            mpath = os.path.join(cache, "manifest.json")

            def run():
                prepare(server, config(), cache, convert_fn=fake_convert, disk_usage=ROOMY,
                        lower_fn=None)
                with open(mpath) as f:
                    return json.load(f)

            covers = {t["id"]: t["cover"] for t in run()["tracks"]}
            self.assertEqual(covers, {"a1": "missing", "b1": "missing"})
            server.cover_fetches = []
            run()                               # "missing" isn't asked again
            self.assertEqual(server.cover_fetches, [])
            # A track from before this change ("none"): asked once more.
            with open(mpath) as f:
                m = json.load(f)
            for t in m["tracks"]:
                t["cover"] = "none"
            with open(mpath, "w") as f:
                json.dump(m, f)
            server.covers = {"dc-x": self.png(800)}
            covers = {t["id"]: t["cover"] for t in run()["tracks"]}
            self.assertEqual(covers, {"a1": "navidrome", "b1": "missing"})
            self.assertEqual(self.cover(os.path.join(cache, "tracks", "a1.mp3"))[0].size,
                             (600, 600))

    def test_server_unreachable_raises(self):
        with self.assertRaises(SubsonicError):
            dock_prepare.add_server_cover(self.bare_mp3(), {"id": "s1", "albumId": "a"},
                                          self.CoverServer(network=True), {})


    def test_album_cover_from_the_server_wins_and_follows_changes(self):
        # Aurral (2026-11-25): RAVEPOP's files carried other singles' covers; every song
        # names its album's coverArt, the cover a person picks there.
        with tempfile.TemporaryDirectory() as cache:
            server = FakeServer(songs=[
                song("a1", suffix="mp3", albumId="alb", coverArt="alb"),
                song("a2", suffix="mp3", albumId="alb", coverArt="alb"),
                song("own", suffix="mp3", albumId="nav", coverArt="mf-own_1")])  # its own
            server.covers = {"alb": self.png(800), "mf-own_1": self.png(300)}

            def run():
                prepare(server, config(), cache, convert_fn=fake_convert, disk_usage=ROOMY,
                        lower_fn=None)
                with open(os.path.join(cache, "manifest.json")) as f:
                    return {t["id"]: t for t in json.load(f)["tracks"]}

            def shown(nid):
                return self.cover(os.path.join(cache, "tracks", f"{nid}.mp3"))[1].data
            tracks = run()
            art = tracks["a1"]["art"]
            self.assertEqual(tracks["a2"]["art"], art)
            self.assertNotIn("art", tracks["own"])             # Navidrome-style: as before
            with open(os.path.join(cache, "covers", art + ".jpg"), "rb") as f:
                self.assertEqual(shown("a1"), f.read())
            self.assertEqual(shown("a1"), shown("a2"))
            self.assertEqual(os.listdir(os.path.join(cache, "covers")), [art + ".jpg"])

            server.cover_fetches = []
            server.covers["alb"] = self.png(500)              # same picture, smaller
            tracks = run()                                    # stalest covers re-read
            self.assertIn("alb", server.cover_fetches)
            self.assertEqual(tracks["a1"]["art"], art)        # 2026-12-14: no flip
            self.assertEqual(os.listdir(os.path.join(cache, "covers")), [art + ".jpg"])

            server.cover_fetches = []
            server.covers["alb"] = self.png(500, (200, 40, 160))   # a new variant picked
            tracks = run()
            self.assertIn("alb", server.cover_fetches)
            self.assertNotEqual(tracks["a1"]["art"], art)
            self.assertEqual(shown("a1"), shown("a2"))
            self.assertEqual(os.listdir(os.path.join(cache, "covers")),
                             [tracks["a1"]["art"] + ".jpg"])  # the old one is gone


    # Putting covers in rewrites a whole file (SD card wear): once per file and cover,
    # never again on later checks (user, 2026-11-26).
    def cover_server(self):
        server = FakeServer(songs=[song(f"a{i}", suffix="mp3", albumId="alb", coverArt="alb")
                                   for i in range(3)])
        server.covers = {"alb": self.png(400)}
        return server

    def cover_runs(self, cache, server, n):
        for _ in range(n):
            prepare(server, config(), cache, convert_fn=fake_convert, disk_usage=ROOMY,
                    lower_fn=None)

    def test_covers_go_in_once_and_never_again(self):
        with tempfile.TemporaryDirectory() as cache:
            server = self.cover_server()
            self.cover_runs(cache, server, 1)
            path = os.path.join(cache, "tracks", "a0.mp3")
            first = (os.stat(path).st_ino, os.stat(path).st_mtime_ns)
            server.cover_fetches = []
            with mock.patch.object(prepare_covers, "embed_cover",
                                   side_effect=AssertionError("rewritten again")):
                self.cover_runs(cache, server, 5)
            self.assertIn("alb", server.cover_fetches)         # re-checked: same picture
            self.assertEqual((os.stat(path).st_ino, os.stat(path).st_mtime_ns), first)

    def test_a_check_cut_off_after_covers_went_in_doesnt_redo_them(self):
        with tempfile.TemporaryDirectory() as cache:
            server = self.cover_server()
            self.cover_runs(cache, server, 1)
            path = os.path.join(cache, "manifest.json")
            with open(path) as f:
                plan = json.load(f)
            for t in plan["tracks"]:                   # as if the check was killed
                t.pop("art", None)
            with open(path, "w") as f:
                json.dump(plan, f)
            with mock.patch.object(prepare_covers, "embed_cover",
                                   side_effect=AssertionError("rewritten again")):
                self.cover_runs(cache, server, 1)
            with open(path) as f:
                self.assertTrue(all(t.get("art") for t in json.load(f)["tracks"]))

    def test_a_file_that_fails_is_tried_once_per_cover(self):
        with tempfile.TemporaryDirectory() as cache:
            server = self.cover_server()
            server.covers = {}                                  # no cover yet
            self.cover_runs(cache, server, 1)
            server.covers = {"alb": self.png(400)}
            tries = []

            def fails(path, jpeg):
                tries.append(os.path.basename(path))
                raise OSError("bad file")
            with mock.patch.object(prepare_covers, "embed_cover", side_effect=fails):
                self.cover_runs(cache, server, 4)
            self.assertEqual(sorted(tries), ["art-a0.mp3", "art-a1.mp3", "art-a2.mp3"])
            with open(os.path.join(cache, "manifest.json")) as f:
                skipped = {t.get("art_skipped") for t in json.load(f)["tracks"]}
            self.assertEqual(len(skipped), 1)
            self.assertNotIn(None, skipped)
            server.covers = {"alb": self.png(300, (200, 40, 160))}   # the cover changes
            self.cover_runs(cache, server, 1)
            with open(os.path.join(cache, "manifest.json")) as f:
                self.assertTrue(all(t.get("art") for t in json.load(f)["tracks"]))

    def test_a_format_with_no_cover_tag_is_never_copied(self):
        with tempfile.TemporaryDirectory() as cache:
            server = self.cover_server()
            server.covers = {}
            self.cover_runs(cache, server, 1)
            server.covers = {"alb": self.png(400)}
            copies = []
            real_copy = dock_prepare.shutil.copy2

            def counting_copy(src, dst, *a, **kw):
                copies.append(os.path.basename(dst))
                return real_copy(src, dst, *a, **kw)
            with mock.patch.object(prepare_covers, "COVER_EXTENSIONS", (".flac",)), \
                    mock.patch.object(dock_prepare.shutil, "copy2", counting_copy):
                self.cover_runs(cache, server, 3)
            self.assertEqual([c for c in copies if c.startswith("art-")], [])


class WorkerTests(unittest.TestCase):
    def test_worker_count(self):
        rw = dock_prepare.resolve_workers
        self.assertEqual(rw("auto", cpu_count=1), 1)     # Pi Zero W
        self.assertEqual(rw("auto", cpu_count=4), 3)     # Pi Zero 2 W
        self.assertEqual(rw(2, cpu_count=4), 2)

    def run_slots(self, limit, temp, jobs=6):
        import threading
        import time as _time
        slots = dock_prepare.ConversionSlots(limit, temp=temp, recheck=0.01)
        peak = {"now": 0, "max": 0}
        guard = threading.Lock()

        def job():
            with slots:
                with guard:
                    peak["now"] += 1
                    peak["max"] = max(peak["max"], peak["now"])
                _time.sleep(0.05)
                with guard:
                    peak["now"] -= 1
        threads = [threading.Thread(target=job) for _ in range(jobs)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return peak["max"]

    def test_slots_cap_parallel_conversions(self):
        self.assertEqual(self.run_slots(3, temp=lambda: 50.0), 3)

    def test_hot_pi_converts_one_at_a_time(self):
        self.assertEqual(self.run_slots(3, temp=lambda: 80.0), 1)

    def test_parallel_run_matches_sequential(self):
        songs = [song(f"t{i:02d}", track=i) for i in range(12)]
        results = []
        for workers in (1, 4):
            with tempfile.TemporaryDirectory() as cache:
                cfg = config()
                cfg["sync"]["workers"] = workers
                server = FakeServer(songs=songs)
                summary = prepare(server, cfg, cache, convert_fn=fake_convert, lower_fn=None,
                                  disk_usage=ROOMY)
                with open(os.path.join(cache, "manifest.json")) as f:
                    ids = [t["id"] for t in json.load(f)["tracks"]]
                results.append((summary["added"], sorted(os.listdir(
                    os.path.join(cache, "tracks"))), ids))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1][0], 12)


class ResyncComingTests(unittest.TestCase):
    """The end of a run doesn't ask for a sync that's already on its way."""

    def test_request_waiting_or_resync_running(self):
        import dock_resync
        from unittest import mock
        with tempfile.TemporaryDirectory() as d:
            req = os.path.join(d, "resync.request")
            idle = mock.Mock(stdout="inactive\n")
            with mock.patch.object(dock_resync, "REQUEST", req), \
                    mock.patch.object(dock_prepare.subprocess, "run", return_value=idle):
                self.assertFalse(dock_prepare.resync_coming())
                open(req, "w").close()
                self.assertTrue(dock_prepare.resync_coming())          # asked, not started
                os.remove(req)
                idle.stdout = "activating\n"
                self.assertTrue(dock_prepare.resync_coming())          # re-plugging now


class SyncFirstTests(unittest.TestCase):
    def test_waits_while_a_sync_runs(self):
        states = iter([True, True, False])          # sync busy for two checks
        slept = []
        waited = dock_prepare.wait_for_syncs(check=lambda: next(states),
                                             sleep=slept.append, poll=15)
        self.assertEqual((waited, slept), (30, [15, 15]))

    def test_no_wait_when_idle(self):
        self.assertEqual(dock_prepare.wait_for_syncs(check=lambda: False,
                                                     sleep=self.fail), 0)


class ConfigTests(unittest.TestCase):
    def write(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False)
        f.write(text)
        f.close()
        os.chmod(f.name, 0o600)
        self.addCleanup(os.remove, f.name)
        return f.name

    def test_defaults_fill_in(self):
        cfg = dock_config.load(self.write(
            '[server]\nurl="https://x"\nusername="u"\npassword="p"\n'))
        self.assertEqual(cfg["device"]["aac_bitrate"], "256k")
        self.assertFalse(cfg["sync"]["cache_dir"].startswith("~"))

    def test_unknown_format_rejected(self):
        path = self.write('[server]\nurl="https://x"\nusername="u"\npassword="p"\n'
                          '[device]\nconvert_to="ogg"\n')
        with self.assertRaisesRegex(dock_config.ConfigError, "convert_to"):
            dock_config.load(path)

    def test_recent_play_months_may_be_a_fraction(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n[sync]\n'
        cfg = dock_config.load(self.write(base + "recent_play_months = 0.25\n"))
        self.assertEqual(cfg["sync"]["recent_play_months"], 0.25)       # about a week
        for bad in ("-1", "121", '"3"', "true"):
            with self.assertRaisesRegex(dock_config.ConfigError, "recent_play_months"):
                dock_config.load(self.write(base + f"recent_play_months = {bad}\n"))

    def test_old_single_target_still_works(self):
        cfg = dock_config.load(self.write('[server]\nurl="https://x"\nusername="u"\n'
                                          'password="p"\n[sync]\ntarget="starred"\n'))
        self.assertEqual(cfg["sync"]["targets"], ["starred"])

    def test_server_url_can_list_addresses(self):
        base = '[server]\nusername="u"\npassword="p"\n'
        cfg = dock_config.load(self.write(base + 'url=["http://10.0.0.2:4533", "https://x"]\n'))
        self.assertEqual(cfg["server"]["url"], ["http://10.0.0.2:4533", "https://x"])
        for bad in ('url=[]', 'url="music.example.com"', 'url=["https://x", 5]'):
            with self.assertRaisesRegex(dock_config.ConfigError, "url"):
                dock_config.load(self.write(base + bad + "\n"))

    def test_bad_targets_rejected(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n[sync]\n'
        for bad in ('targets="starred"', 'targets=["favorites"]', 'targets=["playlist:"]',
                    'targets=[]\nplaylist_tag=""'):
            with self.assertRaisesRegex(dock_config.ConfigError, "targets"):
                dock_config.load(self.write(base + bad + "\n"))
        # Playlists only: no fixed targets, just the tag.
        cfg = dock_config.load(self.write(base + 'targets=[]\nplaylist_tag="#car"\n'))
        self.assertEqual((cfg["sync"]["targets"], cfg["sync"]["playlist_tag"]), ([], "#car"))
        with self.assertRaisesRegex(dock_config.ConfigError, "one word"):
            dock_config.load(self.write(base + 'playlist_tag="#my car"\n'))

    def test_theme_and_check_interval_validated(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n'
        cfg = dock_config.load(self.write(base))
        self.assertEqual((cfg["display"]["theme"], cfg["sync"]["check_interval_minutes"]),
                         ("", 5))
        cfg = dock_config.load(self.write(base + '[sync]\ncheck_interval_minutes = 15\n'
                                          '[display]\ntheme = "dark"\n'))
        self.assertEqual((cfg["display"]["theme"], cfg["sync"]["check_interval_minutes"]),
                         ("dark", 15))
        self.assertEqual(cfg["sync"]["sync_batch_size"], "auto")
        cfg = dock_config.load(self.write(base + '[sync]\nsync_batch_size = 40\n'))
        self.assertEqual(cfg["sync"]["sync_batch_size"], 40)
        for bad, why in (('[sync]\nsync_batch_size = -1', "sync_batch_size"),
                         ('[sync]\nsync_batch_size = 2.5', "sync_batch_size"),
                         ('[sync]\nsync_batch_size = "big"', "sync_batch_size"),
                         ('[display]\ntheme = "blue"', "theme"),
                         ('[sync]\ncheck_interval_minutes = 0', "check_interval"),
                         ('[sync]\ncheck_interval_minutes = 2000', "check_interval"),
                         ('[sync]\ncheck_interval_minutes = "5"', "check_interval")):
            with self.assertRaisesRegex(dock_config.ConfigError, why):
                dock_config.load(self.write(base + bad + "\n"))

    def test_grace_days_validated(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n[sync]\n'
        self.assertEqual(dock_config.load(self.write(base))["sync"]["removal_grace_days"], 7)
        self.assertEqual(dock_config.load(self.write(base + "removal_grace_days=0\n"))
                         ["sync"]["removal_grace_days"], 0)
        for bad in ("removal_grace_days=31", "removal_grace_days=-1",
                    'removal_grace_days="7"', "removal_grace_days=2.5"):
            with self.assertRaisesRegex(dock_config.ConfigError, "removal_grace_days"):
                dock_config.load(self.write(base + bad + "\n"))

    def test_workers_validated(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n[sync]\n'
        self.assertEqual(dock_config.load(self.write(base + 'workers=3\n'))["sync"]["workers"], 3)
        for bad in ('workers=0', 'workers="many"', 'workers=true'):
            with self.assertRaisesRegex(dock_config.ConfigError, "workers"):
                dock_config.load(self.write(base + bad + "\n"))

    def test_home_expanded_from_config_owner(self):
        path = self.write('[server]\nurl="https://x"\nusername="u"\npassword="p"\n')
        import pwd
        owner_home = pwd.getpwuid(os.stat(path).st_uid).pw_dir
        cfg = dock_config.load(path)
        self.assertEqual(cfg["sync"]["cache_dir"], owner_home + "/musicdock/cache")
        self.assertFalse(cfg["device"]["write"])                 # read-only by default

    def test_write_must_be_boolean(self):
        path = self.write('[server]\nurl="https://x"\nusername="u"\npassword="p"\n'
                          '[device]\nwrite="yes"\n')
        with self.assertRaisesRegex(dock_config.ConfigError, "write"):
            dock_config.load(path)

    def test_auto_resync_defaults_on_and_must_be_boolean(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n'
        self.assertIs(dock_config.load(self.write(base))["device"]["auto_resync"], True)
        with self.assertRaisesRegex(dock_config.ConfigError, "auto_resync"):
            dock_config.load(self.write(base + '[device]\nauto_resync="no"\n'))

    def test_flac_defaults_on_and_must_be_boolean(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n'
        self.assertIs(dock_config.load(self.write(base))["device"]["flac"], True)
        with self.assertRaisesRegex(dock_config.ConfigError, "flac"):
            dock_config.load(self.write(base + '[device]\nflac="no"\n'))

    def test_compilation_albums_are_checked(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n[sync]\n'
        self.assertEqual(dock_config.load(self.write(base + 'compilation_albums=["Mix = M"]\n'))
                         ["sync"]["compilation_albums"], ["Mix = M"])
        for bad in ('"Mix"', '[3]', '["= M"]'):
            with self.assertRaisesRegex(dock_config.ConfigError, "compilation_albums"):
                dock_config.load(self.write(base + f'compilation_albums={bad}\n'))

    def test_lossless_tag_defaults_on_and_is_checked(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n[sync]\n'
        self.assertEqual(dock_config.load(self.write(base))["sync"]["lossless_tag"], "#lossless")
        self.assertEqual(dock_config.load(self.write(base + 'lossless_tag=""\n'))
                         ["sync"]["lossless_tag"], "")
        for bad in ('lossless_tag="two words"\n', 'lossless_tag="#IPOD"\n'):
            with self.assertRaisesRegex(dock_config.ConfigError, "lossless_tag"):
                dock_config.load(self.write(base + bad))

    def test_mp3_quality_validated(self):
        base = '[server]\nurl="https://x"\nusername="u"\npassword="p"\n[device]\n'
        self.assertEqual(dock_config.load(self.write(base + 'mp3_quality="320K"\n'))
                         ["device"]["mp3_quality"], "320K")
        for bad in ("v10", "300k", "high"):
            with self.assertRaisesRegex(dock_config.ConfigError, "mp3_quality"):
                dock_config.load(self.write(base + f'mp3_quality="{bad}"\n'))

    def test_placeholder_password_rejected(self):
        path = self.write('[server]\nurl="https://x"\nusername="u"\n'
                          'password="your-navidrome-password"\n')
        with self.assertRaises(dock_config.ConfigError):
            dock_config.load(path)

    def test_missing_file_explains_where_it_goes(self):
        with self.assertRaisesRegex(dock_config.ConfigError, "chmod 600"):
            dock_config.load("/nonexistent/config.toml")

    def test_example_config_loads_apart_from_password(self):
        example = os.path.join(os.path.dirname(__file__), "..", "config.example.toml")
        with self.assertRaisesRegex(dock_config.ConfigError, "placeholder"):
            dock_config.load(example)


class ClientSecrecyTests(unittest.TestCase):
    def test_repr_hides_password(self):
        from subsonic import Client
        self.assertNotIn("hunter2", repr(Client("https://x", "u", "hunter2")))



class ConvertCommandTests(unittest.TestCase):
    def ffmpeg_args(self, src):
        from unittest import mock
        calls = []

        def run(args, **kw):
            calls.append(args)
            return mock.Mock(returncode=0, stderr="")
        with mock.patch.object(dock_prepare.subprocess, "run", run):
            dock_prepare.convert(src, "out.mp3", ["-c:a", "libmp3lame"])
        args = calls[0]
        return args[args.index("-map_metadata") + 1]

    def test_ogg_and_opus_tags_come_from_the_audio_stream(self):
        self.assertEqual(self.ffmpeg_args("src-x.opus"), "0:s:a:0")
        self.assertEqual(self.ffmpeg_args("src-x.OGG"), "0:s:a:0")
        self.assertEqual(self.ffmpeg_args("src-x.flac"), "0")


def have_mutagen():
    try:
        import mutagen  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(have_mutagen(), "needs mutagen (the Pi venv)")
class MissingTagTests(unittest.TestCase):
    FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413      # one silent MP3 frame

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = self.tmp.name
        self.addCleanup(self.tmp.cleanup)

    def untagged_convert(self, src, dst, options, duration=None):
        with open(dst, "wb") as f:                    # like ffmpeg dropping Ogg tags
            f.write(self.FRAME * 40)

    def tags(self, name):
        from mutagen.id3 import ID3
        t = ID3(os.path.join(self.cache, "tracks", name))
        return {k: str(t[k]) for k in ("TIT2", "TPE1", "TALB", "TRCK") if k in t}, t.version

    def test_fills_only_missing_tags(self):
        from mutagen.id3 import ID3, TIT2
        path = os.path.join(self.cache, "x.mp3")
        with open(path, "wb") as f:
            f.write(self.FRAME * 40)
        tags = ID3()
        tags.add(TIT2(encoding=3, text="File title"))
        tags.save(path, v2_version=3)
        changed = dock_prepare.fill_missing_tags(
            path, {"id": "x", "title": "Navidrome title", "artist": "LEASHES"})
        self.assertTrue(changed)
        t = ID3(path)
        self.assertEqual((str(t["TIT2"]), str(t["TPE1"])), ("File title", "LEASHES"))
        self.assertEqual(t.version[:2], (2, 3))
        self.assertFalse(dock_prepare.fill_missing_tags(path, {"title": "x", "artist": "y"}))

    def test_converted_ogg_gets_navidrome_tags_and_old_ones_are_repaired(self):
        server = FakeServer(songs=[song("f", "ogg", title="FERAL", artist="LEASHES",
                                        album="FERAL", track=3)])
        prepare(server, config(), self.cache, convert_fn=self.untagged_convert, lower_fn=None,
                disk_usage=ROOMY)
        self.assertEqual(self.tags("f.mp3"),
                         ({"TIT2": "FERAL", "TPE1": "LEASHES", "TALB": "FERAL",
                           "TRCK": "3"}, (2, 3, 0)))
        from mutagen.id3 import ID3
        ID3(os.path.join(self.cache, "tracks", "f.mp3")).delete()   # an old untagged copy
        prepare(server, config(), self.cache, convert_fn=self.untagged_convert, lower_fn=None,
                disk_usage=ROOMY)
        self.assertEqual(server.downloads, ["f"])                   # no re-download
        self.assertEqual(self.tags("f.mp3")[0]["TIT2"], "FERAL")


class NoClippingTests(unittest.TestCase):
    """MP3s lowered just enough not to clip, a whole album by the same steps
    (user, 2026-11-04). Peaks and mp3gain are stand-ins: {song id: peak at full
    level}; lowering appends a marker to the fake file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = tmp.name
        self.peaks, self.lowered = {}, []

    @staticmethod
    def song_of(path):
        """tracks/a1.mp3, tmp/gain-a1.mp3, tmp/src-a1.mp3.mp3 -> a1"""
        return re.sub(r"^(gain|src)-", "", os.path.basename(path)).split(".")[0]

    def peak(self, path):
        nid = self.song_of(path)
        steps = self.times_lowered(path)
        return self.peaks[nid] - steps * dock_prepare.GAIN_STEP

    @staticmethod
    def times_lowered(path):
        """How many times the stand-in lower() marked the file."""
        with open(path, "rb") as f:
            return f.read().count(b"|lowered")

    def lower(self, path, steps):
        self.lowered.append((self.song_of(path), steps))
        with open(path, "ab") as f:
            f.write(b"|lowered" * steps)

    def run_prepare(self, server, convert=fake_convert):
        return prepare(server, config(), self.cache, convert_fn=convert, disk_usage=ROOMY,
                       player_kinds={"stock"}, peak_fn=self.peak, lower_fn=self.lower)

    def encodings(self):
        with open(os.path.join(self.cache, "manifest.json")) as f:
            return {t["id"]: t["encoding"] for t in json.load(f)["tracks"]}

    def test_peak_survives_tags_that_are_not_utf8(self):
        """ffmpeg echoes tags byte for byte; one that isn't UTF-8 failed the song
        on every run (Virtual Riot - We're Not Alone, 2026-11-25)."""
        bin_dir = os.path.join(self.cache, "bin")
        os.makedirs(bin_dir)
        fake = os.path.join(bin_dir, "ffmpeg")
        with open(fake, "w") as f:
            f.write("#!/bin/sh\nprintf '    title : We\\222re Not Alone\\n' >&2\n"
                    "printf '[Parsed_astats_1] Peak level dB: -1.25\\n' >&2\n")
        os.chmod(fake, 0o755)
        with mock.patch.dict(os.environ, {"PATH": bin_dir + os.pathsep + os.environ["PATH"]}):
            self.assertEqual(dock_prepare.decoded_peak("song.mp3"), -1.25)

    def test_labels(self):
        self.assertEqual(dock_prepare.steps_needed(-3.0), 0)
        self.assertEqual(dock_prepare.steps_needed(-0.2), 0)
        self.assertEqual(dock_prepare.steps_needed(0.8), 1)       # KID AGAIN
        self.assertEqual(dock_prepare.steps_needed(2.98), 3)      # Chipshop Chewsday
        self.assertEqual(dock_prepare.gain_label("mp3 v0", 2), "mp3 v0 -3.0dB")
        self.assertEqual(dock_prepare.base_label("mp3 v0 -3.0dB"), "mp3 v0")
        self.assertEqual(dock_prepare.label_steps("mp3 v0 -4.5dB"), 3)
        self.assertEqual(dock_prepare.label_steps("alac 16"), 0)

    def test_a_whole_album_goes_down_by_its_loudest_songs_steps(self):
        self.peaks = {"a1": -3.0, "a2": 0.8, "a3": 2.9, "b1": -1.0}
        server = FakeServer(songs=[song("a1", albumId="A"), song("a2", albumId="A"),
                                   song("a3", albumId="A"), song("b1", albumId="B")])
        self.run_prepare(server)
        self.assertEqual(self.encodings(), {"a1": "mp3 v0 -4.5dB", "a2": "mp3 v0 -4.5dB",
                                            "a3": "mp3 v0 -4.5dB", "b1": "mp3 v0"})
        for nid in ("a1", "a2", "a3"):              # every file ends 3 steps down
            path = os.path.join(self.cache, "tracks", f"{nid}.mp3")
            self.assertEqual(self.times_lowered(path), 3)
            self.assertLessEqual(self.peak(path), dock_prepare.CLIP_CEILING)

    def test_mp3s_cached_before_the_check_are_lowered_without_converting_again(self):
        self.peaks = {"a1": 0.8, "a2": -2.0}
        server = FakeServer(songs=[song("a1", albumId="A"), song("a2", albumId="A")])
        prepare(server, config(), self.cache, convert_fn=fake_convert, disk_usage=ROOMY,
                player_kinds={"stock"}, lower_fn=None)          # an older dock
        self.assertEqual(self.encodings(), {"a1": "mp3 v0", "a2": "mp3 v0"})
        converted = []

        def convert(*a, **kw):
            converted.append(a[0])
            fake_convert(*a, **kw)
        summary = self.run_prepare(server, convert)
        self.assertEqual(converted, [])                          # no re-encoding
        self.assertEqual(summary["lowered"], 2)    # what makes the run ask a docked iPod to sync
        self.assertEqual(sorted(self.lowered), [("a1", 1), ("a2", 1)])
        self.assertEqual(self.encodings(), {"a1": "mp3 v0 -1.5dB", "a2": "mp3 v0 -1.5dB"})
        self.lowered = []
        self.run_prepare(server)                                  # measured once
        self.assertEqual(self.lowered, [])

    def test_an_albums_steps_never_go_back_up(self):
        # Its loudest song leaving doesn't make the rest louder again (no swaps,
        # and the album stays even with what's on the players).
        self.peaks = {"a1": 2.9, "a2": -1.0}
        server = FakeServer(songs=[song("a1", albumId="A"), song("a2", albumId="A")])
        self.run_prepare(server)
        server.songs = [song("a2", albumId="A")]
        self.run_prepare(server)
        self.assertEqual(self.encodings(), {"a2": "mp3 v0 -4.5dB"})

    def test_a_louder_song_added_later_lowers_its_album_mates_too(self):
        self.peaks = {"a1": 0.8, "a2": 2.9}
        server = FakeServer(songs=[song("a1", albumId="A")])
        self.run_prepare(server)
        self.assertEqual(self.encodings(), {"a1": "mp3 v0 -1.5dB"})
        server.songs.append(song("a2", albumId="A"))
        self.run_prepare(server)
        self.assertEqual(self.encodings(), {"a1": "mp3 v0 -4.5dB", "a2": "mp3 v0 -4.5dB"})

    def test_lossless_and_other_formats_are_left_alone(self):
        self.peaks = {"m": 2.0, "o": -1.0}
        server = FakeServer(songs=[song("m", suffix="mp3", albumId="A"),
                                   song("o", suffix="m4a", albumId="A")])
        self.run_prepare(server)
        self.assertEqual(self.encodings(), {"m": "original -3.0dB", "o": "original"})

    def test_an_aac_that_clips_becomes_a_lowered_mp3(self):
        # 2026-11-12: Vulpey - Sever, a 256 kbps AAC at +4.2 dBFS, crackled on the iPod.
        self.peaks = {"loud": 4.23, "quiet": -1.0}
        server = FakeServer(songs=[song("loud", suffix="m4a", albumId="A"),
                                   song("quiet", suffix="m4a", albumId="B")])
        self.run_prepare(server)                  # measured as it's downloaded
        self.assertEqual(self.encodings(), {"loud": "original", "quiet": "original"})
        converted = []

        def convert(*a, **kw):
            converted.append(self.song_of(a[0]))
            fake_convert(*a, **kw)
        self.run_prepare(server, convert)
        self.assertEqual(converted, ["loud"])
        self.assertEqual(self.encodings(), {"loud": "mp3 v0 -4.5dB", "quiet": "original"})
        self.assertEqual(sorted(os.listdir(os.path.join(self.cache, "tracks"))),
                         ["loud.mp3", "quiet.m4a"])   # the clipping AAC is gone
        server.downloads.clear()
        self.run_prepare(server, convert)             # settled: nothing more to do
        self.assertEqual((server.downloads, converted), ([], ["loud"]))

    def test_aacs_cached_before_the_check_are_measured(self):
        self.peaks = {"loud": 1.0}
        server = FakeServer(songs=[song("loud", suffix="m4a")])
        prepare(server, config(), self.cache, convert_fn=fake_convert, disk_usage=ROOMY,
                player_kinds={"stock"}, lower_fn=None)          # an older dock
        self.run_prepare(server)
        self.assertEqual(self.encodings(), {"loud": "original"})
        self.run_prepare(server)
        self.assertEqual(self.encodings(), {"loud": "mp3 v0 -1.5dB"})

    def test_a_made_mp3_stays_one(self):
        # Its MP3 may measure a little under the ceiling; it mustn't swap back.
        entries = [{"id": "a", "source_suffix": "m4a", "peak": 0.5, "encoding": "original"},
                   {"id": "b", "source_suffix": "m4a", "peak": -0.5, "encoding": "mp3 v0"},
                   {"id": "c", "source_suffix": "m4a", "peak": -0.5, "encoding": "original"},
                   {"id": "d", "source_suffix": "m4a", "encoding": "original"},
                   {"id": "e", "source_suffix": "mp3", "peak": 2.0, "encoding": "original"}]
        self.assertEqual(dock_prepare.loud_aac(entries), {"a", "b"})

    def test_an_unchecked_mp3_on_the_player_still_needs_a_cache_file(self):
        # With no room, songs on every player stay uncached ("held"), unless they
        # were never checked for clipping: then they wait to be fetched and checked.
        server = FakeServer(songs=[song("a1", albumId="A"), song("b1", albumId="B")])

        def plan(peaks_known):
            if os.path.exists(os.path.join(self.cache, "manifest.json")):
                os.remove(os.path.join(self.cache, "manifest.json"))
            if peaks_known:
                with open(os.path.join(self.cache, "manifest.json"), "w") as f:
                    json.dump({"tracks": [], "on_player": [
                        {"id": "a1", "encoding": "mp3 v0", "peak": -3.0},
                        {"id": "b1", "encoding": "mp3 v0", "peak": -3.0}]}, f)
            prepare(server, config(max_gb=0.0000001), self.cache, convert_fn=fake_convert,
                    disk_usage=ROOMY, player_kinds={"stock"}, peak_fn=self.peak,
                    lower_fn=self.lower, on_player={"a1": {"mp3 v0"}, "b1": {"mp3 v0"}})
            with open(os.path.join(self.cache, "manifest.json")) as f:
                m = json.load(f)
            return ({t["id"] for t in m["on_player"]}, {t["id"] for t in m["skipped"]})
        self.assertEqual(plan(peaks_known=True), ({"a1", "b1"}, set()))
        self.assertEqual(plan(peaks_known=False), (set(), {"a1", "b1"}))

    def test_an_unchecked_aac_on_the_player_still_needs_a_cache_file(self):
        server = FakeServer(songs=[song("o", suffix="m4a")])
        prepare(server, config(max_gb=0.0000001), self.cache, convert_fn=fake_convert,
                disk_usage=ROOMY, player_kinds={"stock"}, peak_fn=self.peak,
                lower_fn=self.lower, on_player={"o": {"original"}})
        with open(os.path.join(self.cache, "manifest.json")) as f:
            m = json.load(f)
        self.assertEqual(([t["id"] for t in m["on_player"]], [t["id"] for t in m["skipped"]]),
                         ([], ["o"]))


class AlbumNameTests(unittest.TestCase):
    def test_albums_differing_only_in_case_get_their_artist(self):
        songs = [{"id": "1", "album": "Home", "artist": "Blackmill", "displayAlbumArtist": "Blackmill"},
                 {"id": "2", "album": "HOME", "artist": "SIAMÉS", "displayAlbumArtist": "SIAMÉS"},
                 {"id": "3", "album": "HOME", "artist": "Guest", "displayAlbumArtist": "SIAMÉS"},
                 {"id": "4", "album": "Other", "artist": "Blackmill"}]
        self.assertEqual(dock_prepare.separate_album_names(songs), 3)
        self.assertEqual([s["album"] for s in songs],
                         ["Home (Blackmill)", "HOME (SIAMÉS)", "HOME (SIAMÉS)", "Other"])

    def test_one_artists_editions_are_left_alone(self):
        songs = [{"id": "1", "album": "Dark Passion Play", "artist": "Nightwish"},
                 {"id": "2", "album": "Dark Passion Play", "artist": "Nightwish"}]
        self.assertEqual(dock_prepare.separate_album_names(songs), 0)


if __name__ == "__main__":
    unittest.main()
