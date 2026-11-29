"""Tests for the stock iPod handler (needs pygpod + mutagen; the Pi venv).

Run: ~/musicdock/venv/bin/python -m unittest discover -s tests -v
"""

import logging
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "songdock"))
import dock_paths  # noqa: E402,F401
sys.path.insert(0, os.path.dirname(__file__))
import isolate_state  # noqa: E402,F401  (before anything reads the dock's state)
sys.path.insert(0, os.path.dirname(__file__))
import dock_room  # noqa: E402
import ipod_fixtures as fx  # noqa: E402
import ipod_handler as h  # noqa: E402
from dock_record import Record  # noqa: E402

logging.disable(logging.CRITICAL)
G = fx.FAKE_GUID


@unittest.skipUnless(fx.have_ipod_tools(), "needs pygpod + mutagen (the Pi venv)")
class HandlerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.mount = os.path.join(self.tmp, "ipod")
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(os.path.join(self.cache, "tracks"))
        src = os.path.join(self.tmp, "src")
        os.makedirs(src)
        fx.make_ipod(self.mount, [], src)                  # empty, signed-DB iPod
        self.rec = Record(os.path.join(self.tmp, "dock.db"))
        self.addCleanup(self.rec.close)

    # ------------------------------------------------------------ helpers ----
    def art(self):
        """{(image_id, format): thumbnail bytes} as stored on the player."""
        import glob
        mgr = self.db().artwork_manager()
        out = {}
        for mhii in mgr._get_or_create_mhli().children:
            for child in mhii.children:
                for mhni in [child] + list(getattr(child, "children", [])):
                    if mhni.magic != b"mhni":
                        continue
                    f = mhni.fields
                    path = glob.glob(os.path.join(self.mount, "iPod_Control", "Artwork",
                                                  f"F{f['format_id']}_1.ithmb"))[0]
                    with open(path, "rb") as fh:
                        fh.seek(f["ithumb_offset"])
                        out[(mhii.fields["image_id"], f["format_id"])] = fh.read(f["image_size"])
        return out

    def ithmb_sizes(self):
        import glob
        return {os.path.basename(p): os.path.getsize(p) for p in
                glob.glob(os.path.join(self.mount, "iPod_Control", "Artwork", "*.ithmb"))}

    def covered(self, n):
        """n songs, each with a cover of its own colour."""
        out = []
        for i in range(n):
            path = os.path.join(self.cache, "tracks", f"c{i}.mp3")
            fx.make_mp3(path, f"Song {i}", album=f"Album {i}", seconds=2,
                        cover=(20 * i % 256, 255 - 25 * i % 256, 90))
            out.append({"id": f"c{i}", "file": f"tracks/c{i}.mp3", "title": f"Song {i}",
                        "artist": "Artist", "album": f"Album {i}", "track": 1,
                        "duration": 2, "encoding": "mp3 v0"})
        return out

    def album(self, name, n, colour, first=0):
        """n tracks of one album sharing one cover colour."""
        out = []
        for i in range(first, first + n):
            nid = f"{name}{i}"
            path = os.path.join(self.cache, "tracks", f"{nid}.mp3")
            fx.make_mp3(path, f"{name} {i}", album=name, track=i + 1, seconds=2, cover=colour)
            out.append({"id": nid, "file": f"tracks/{nid}.mp3", "title": f"{name} {i}",
                        "artist": "Artist", "album": name, "track": i + 1, "duration": 2,
                        "encoding": "mp3 v0"})
        return out

    def links(self):
        return {t.title: t.mhii_link for t in self.db().tracks if t.has_artwork}

    def pictures(self):
        """{track title: its largest thumbnail's bytes}, as the iPod would show it."""
        art = self.art()
        out = {}
        for t in self.db().tracks:
            mine = {fmt: data for (image, fmt), data in art.items() if image == t.mhii_link}
            if mine:
                out[t.title] = mine[max(mine)]
        return out

    def test_an_albums_tracks_share_one_image(self):
        a, b = self.album("Red", 3, (200, 30, 30)), self.album("Blue", 2, (30, 30, 200))
        self.apply(self.manifest(a + b))
        links = self.links()
        self.assertEqual(len(set(links.values())), 2)                     # 5 tracks, 2 images
        self.assertEqual(len({links[f"Red {i}"] for i in range(3)}), 1)
        self.assertNotEqual(links["Red 0"], links["Blue 0"])
        self.assertEqual(len({k[0] for k in self.art()}), 2)
        more = self.album("Red", 1, (200, 30, 30), first=3)                # later sync
        self.apply(self.manifest(a + b + more))
        self.assertEqual(self.links()["Red 3"], links["Red 0"])

    def test_removing_tracks_keeps_the_shared_cover_until_the_last(self):
        a = self.album("Red", 3, (200, 30, 30))
        self.apply(self.manifest(a))
        before = self.pictures()
        owner = next(m for m in self.db().artwork_manager()._get_or_create_mhli().children)
        owner_dbid = owner.fields["song_id"]
        owner_title = next(t.title for t in self.db().tracks if t.dbid == owner_dbid)
        keep = [s for s in a if s["title"] != owner_title]                # remove the owner
        self.apply(self.manifest(keep))
        after = self.pictures()
        self.assertEqual(set(after), {s["title"] for s in keep})
        self.assertTrue(all(after[t] == before[t] for t in after))         # same picture
        mhii = self.db().artwork_manager()._get_or_create_mhli().children[0]
        self.assertIn(mhii.fields["song_id"], {t.dbid for t in self.db().tracks})   # re-owned
        self.apply(self.manifest([]))
        self.assertEqual(self.art(), {})                                   # last one: gone

    def test_existing_per_track_art_is_shared_once(self):
        from unittest import mock as m
        a, b = self.album("Red", 4, (200, 30, 30)), self.album("Blue", 2, (30, 30, 200))
        with m.patch.object(h, "_shares_art", return_value=False):        # the old way
            self.apply(self.manifest(a + b))
        self.assertEqual(len(set(self.links().values())), 6)
        before = self.pictures()
        db = self.db()
        self.assertEqual(h.share_existing_artwork(db), 4)                  # 6 images -> 2
        h.checked_save(db, G)
        self.assertEqual(len(set(self.links().values())), 2)
        self.assertEqual(self.pictures(), before)                          # every cover kept
        images = self.db().artwork_manager()._get_or_create_mhli().children
        dbids = {t.dbid for t in self.db().tracks}
        self.assertTrue(all(i.fields["song_id"] in dbids for i in images))

    @unittest.skipUnless(h.pygpod_saves_art_itself(), "pygpod 0.1+ (transactional art saves)")
    def test_failed_sync_keeps_covers_matching_their_files(self):
        # pygpod 0.1+ commits ArtworkDB and .ithmb files together; restoring the old
        # ArtworkDB over compacted files would mix covers up, so it stays.
        songs = self.covered(8)
        self.apply(self.manifest(songs))
        backups = os.path.join(self.tmp, "backups")
        os.makedirs(backups)
        backup = h.backup_player(self.mount, backups)
        db = self.db()
        for t in list(db.tracks)[:5]:
            db.remove_track(t, delete_file=False)
        h.checked_save(db, G)
        after = self.art()
        h.restore_backup(self.mount, backup)                               # a later failure
        self.assertEqual(self.art(), after)                  # every cover still its own bytes
        self.assertEqual(len(self.db().tracks), 8)           # the old iTunesDB is back

    @unittest.skipIf(h.pygpod_saves_art_itself(), "pygpod 0.0.x's art saves (the dock's own compaction)")
    def test_failed_sync_puts_the_old_art_files_back(self):
        songs = self.covered(8)
        self.apply(self.manifest(songs))
        backups = os.path.join(self.tmp, "backups")
        os.makedirs(backups)
        backup = h.backup_player(self.mount, backups)
        before, sizes = self.art(), self.ithmb_sizes()
        db = self.db()
        for t in list(db.tracks)[:5]:
            db.remove_track(t, delete_file=False)
        h.checked_save(db, G)                                              # compacts
        self.assertNotEqual(self.ithmb_sizes(), sizes)
        self.assertTrue(h._ithmb_leftovers(self.mount, h.BEFORE_COMPACT))
        h.restore_backup(self.mount, backup)                               # ...then fails
        self.assertEqual(self.ithmb_sizes(), sizes)
        self.assertEqual(self.art(), before)

    @unittest.skipIf(h.pygpod_saves_art_itself(), "pygpod 0.0.x's art saves (the dock's own compaction)")
    def test_crash_mid_compaction_keeps_the_matching_files(self):
        songs = self.covered(8)
        self.apply(self.manifest(songs))
        before = self.art()
        db = self.db()
        for t in list(db.tracks)[:5]:
            db.remove_track(t, delete_file=False)
        h.checked_save(db, G)
        compacted = self.art()
        # Crash after the swap, before the sync finished: the new ArtworkDB is
        # on disk and fits the new files, so they stay.
        self.assertEqual(h.recover_compaction(self.mount), "kept compacted art")
        self.assertEqual(self.art(), compacted)
        # Crash before the new ArtworkDB landed: old ArtworkDB, new files.
        self.apply(self.manifest(self.covered(8)))
        artdb = os.path.join(self.mount, "iPod_Control", "Artwork", "ArtworkDB")
        with open(artdb, "rb") as f:
            old_artdb = f.read()
        before = self.art()
        db = self.db()
        for t in list(db.tracks)[:5]:
            db.remove_track(t, delete_file=False)
        h.checked_save(db, G)
        with open(artdb, "wb") as f:
            f.write(old_artdb)
        self.assertEqual(h.recover_compaction(self.mount), "restored art from before compaction")
        self.assertEqual(self.art(), before)

    def test_a_few_removals_leave_the_art_files_alone(self):
        songs = self.covered(8)
        self.apply(self.manifest(songs))
        before, sizes = self.art(), self.ithmb_sizes()
        self.apply(self.manifest(songs[1:]))                     # 1 of 8: 12.5% unused
        after = self.art()
        self.assertEqual(self.ithmb_sizes(), sizes)             # nothing rewritten
        self.assertEqual(len(after), len(before) - len(before) // 8)
        self.assertTrue(all(before[k] == v for k, v in after.items()))

    def test_many_removals_compact_without_mixing_up_covers(self):
        songs = self.covered(8)
        self.apply(self.manifest(songs))
        before, sizes = self.art(), self.ithmb_sizes()
        self.apply(self.manifest(songs[:3]))                    # 5 of 8 gone
        after = self.art()
        self.assertTrue(all(before[k] == v for k, v in after.items()))   # same pictures
        self.assertEqual(len({k[0] for k in after}), 3)
        for name, size in self.ithmb_sizes().items():
            self.assertLess(size, sizes[name])                  # files shrank ...
        used = {}
        for (image, fmt), data in after.items():
            used[fmt] = used.get(fmt, 0) + len(data)
        self.assertEqual(sorted(used.values()), sorted(self.ithmb_sizes().values()))
        self.apply(self.manifest(songs[:3] + self.covered(9)[8:]))   # new art still fits
        self.assertTrue(all(v == self.art()[k] for k, v in after.items()))

    def song(self, nid, title, album="Album", track=1, cover=False):
        path = os.path.join(self.cache, "tracks", f"{nid}.mp3")
        if not os.path.exists(path):
            fx.make_mp3(path, title, album=album, track=track, seconds=2, cover=cover)
        return {"id": nid, "file": f"tracks/{nid}.mp3", "title": title,
                "artist": "Artist", "album": album, "track": track,
                "duration": 2, "encoding": "mp3 v0"}

    def manifest(self, songs, playlists=()):
        return {"tracks": songs, "playlists": [
            {"target": t, "name": n, "song_ids": ids} for t, n, ids in playlists]}

    def db(self):
        """The live player's database as the handler opens it (its own work
        folder each time, so two can be open at once)."""
        return h.open_database(self.mount, tempfile.mkdtemp(dir=self.tmp))

    def apply(self, manifest, **kw):
        db = self.db()
        report = h.reconcile(db, self.rec, G, self.mount, manifest=manifest)
        return h.apply_plan(db, self.rec, G, self.mount, manifest, self.cache,
                            dirty=report["dirty"], pending=report["pending"], **kw)

    def files(self):
        return h.music_files(self.mount)

    # -------------------------------------------------------------- tests ----
    def test_adds_tracks_and_playlists_then_is_idempotent(self):
        a, b, c = self.song("n1", "One"), self.song("n2", "Two"), self.song("n3", "Three")
        m = self.manifest([a, b, c], [("starred", "Favorites", ["n1", "n2"]),
                                      ("playlist:Mel Test", "Mel Test", ["n3", "n1"])])
        summary = self.apply(m)
        self.assertEqual((summary["added"], summary["removed"]), (3, 0))
        db = self.db()
        self.assertEqual(sorted(t.title for t in db.tracks), ["One", "Three", "Two"])
        self.assertEqual({h.navidrome_id_from(t) for t in db.tracks}, {"n1", "n2", "n3"})
        pls = {p.name: [t.title for t in p.tracks] for p in db.playlists if not p.is_master}
        self.assertEqual(pls, {"Favorites": ["One", "Two"], "Mel Test": ["Three", "One"]})
        self.assertEqual(len(self.rec.tracks(G)), 3)
        again = self.apply(m)
        self.assertEqual((again["added"], again["removed"], again["playlists_changed"]),
                         (0, 0, 0))
        self.assertEqual(len(self.files()), 3)

    def test_removed_track_and_its_file_are_gone(self):
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a, b]))
        summary = self.apply(self.manifest([a]))
        self.assertEqual(summary["removed"], 1)
        self.assertEqual([t.title for t in self.db().tracks], ["One"])
        self.assertEqual(len(self.files()), 1)                   # no orphan left
        self.assertEqual(self.rec.tracks(G, "removed")[0]["note"],
                         "no longer in any synced playlist")

    def test_targeted_but_uncached_track_stays_on_player(self):
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a, b]))
        m = self.manifest([a])
        m["skipped"] = [{"id": "n2", "title": "Two", "reason": "cache full", "error": False}]
        summary = self.apply(m)                    # n2 still wanted, just not cached
        self.assertEqual(summary["removed"], 0)
        self.assertEqual(sorted(t.title for t in self.db().tracks), ["One", "Two"])

    def test_track_dropped_from_full_cache_stays_and_gets_renamed(self):
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a, b]))
        os.remove(os.path.join(self.cache, b["file"]))           # cache made room
        m = self.manifest([a])
        m["on_player"] = [{k: v for k, v in dict(b, genre="Chiptune").items()
                           if k not in ("file", "size")}]
        summary = self.apply(m)
        self.assertEqual((summary["removed"], summary["added"]), (0, 0))
        self.assertEqual({t.title: t.genre for t in self.db().tracks}["Two"], "Chiptune")
        self.assertEqual(h.pending_changes(m, ["n1", "n2"]), (0, 0))

    def test_player_bigger_than_cache_fills_over_several_syncs(self):
        # Prepare -> sync cycles with a cache that holds about 2 of 6 tracks:
        # each sync adds what's cached, the next prepare drops those files
        # (now on the player) for the next ones. Nothing is ever removed.
        import json
        import dock_prepare
        from test_dock_prepare import ROOMY, FakeServer, config, song

        def convert(src, dst, options, duration=None):
            fx.make_mp3(dst, os.path.basename(dst), seconds=2)
        sample = fx.make_mp3(os.path.join(self.tmp, "sample.mp3"), "x", seconds=2)
        size = os.path.getsize(sample)
        server = FakeServer(songs=[song(f"s{i}", size=size // 2, track=i) for i in range(6)])
        limit = 2 * size + 6000                    # + the plan file itself
        cfg = config(max_gb=limit / 1e9)
        cfg["sync"]["workers"] = 1
        for cycle in range(6):
            dock_prepare.prepare(server, cfg, self.cache, convert_fn=convert,
                                 disk_usage=ROOMY,
                                 on_player=self.rec.songs_on_every_player())
            self.assertLessEqual(dock_prepare.dir_bytes(self.cache), limit + size)
            with open(os.path.join(self.cache, "manifest.json")) as f:
                summary = self.apply(json.load(f))
            self.assertEqual(summary["removed"], 0)
            if len(self.db().tracks) == 6:
                break
        self.assertEqual(sorted(h.navidrome_id_from(t) for t in self.db().tracks),
                         [f"s{i}" for i in range(6)])
        self.assertGreater(cycle, 1)                       # it really took batches

    def test_crash_mid_sync_resumes_without_copying_again(self):
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(5)]
        real_save, calls = h.checked_save, []

        def crash_on_second_save(db, guid):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("power cut")
            real_save(db, guid)
        with self.assertRaises(RuntimeError):         # save_every=0: a save per track
            self.apply(self.manifest(songs), save_every=0, save=crash_on_second_save)
        self.assertEqual(len(self.db().tracks), 1)              # the first save
        self.assertEqual(len(self.files()), 2)                  # the second file got copied
        self.assertEqual(len(self.rec.copied(G)), 1)            # ... and logged
        from pygpod.device import fileutils
        with mock.patch.object(fileutils, "copy_track_to_ipod",
                               wraps=fileutils.copy_track_to_ipod) as copies:
            summary = self.apply(self.manifest(songs))
        self.assertEqual(summary["added"], 3)                   # only the 3 never copied
        self.assertEqual(copies.call_count, 3)
        self.assertEqual(sorted(t.title for t in self.db().tracks),
                         [f"Song {i}" for i in range(5)])
        self.assertEqual(len(self.files()), 5)
        self.assertEqual(len(self.rec.tracks(G)), 5)
        self.assertEqual(self.rec.copied(G), [])

    def test_logged_file_that_is_gone_is_just_forgotten(self):
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(2)]

        def crash(db, guid):
            raise RuntimeError("power cut")
        with self.assertRaises(RuntimeError):
            self.apply(self.manifest(songs), save=crash)
        for rel in self.files():
            os.remove(os.path.join(self.mount, rel))            # e.g. a restore wiped them
        summary = self.apply(self.manifest(songs))
        self.assertEqual(summary["added"], 2)
        self.assertEqual(len(self.db().tracks), 2)
        self.assertEqual(self.rec.copied(G), [])

    def follow(self, plans, first, save=None, **kw):
        """One sync following a prepare run that hands over `plans` after
        `first` (interim ones marked so); returns (summary, saves)."""
        saves, queue = [], list(plans)

        def counting_save(db, guid):
            saves.append(len(db.tracks))
            (save or h.checked_save)(db, guid)

        def next_plan(plan):
            return queue.pop(0) if queue else None
        db = self.db()
        report = h.reconcile(db, self.rec, G, self.mount, manifest=first)
        summary = h.follow_plans(db, self.rec, G, self.mount, first, self.cache, next_plan,
                                 session=h.new_session(report["pending"]), save=counting_save,
                                 **kw)
        return summary, saves

    def interim(self, ready, waiting, playlists=()):
        plan = self.manifest(ready, playlists)
        plan["skipped"] = [{"id": t["id"], "reason": "waiting to be prepared", "error": False}
                           for t in waiting]
        plan["interim"] = True
        return plan

    def test_one_sync_follows_a_prepare_run_and_saves_once(self):
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(4)]
        favs = [("starred", "Favorites", [s["id"] for s in songs])]
        first = self.interim(songs[:1], songs[1:])
        plans = [self.interim(songs[:3], songs[3:]),
                 self.manifest(songs, favs)]                    # the run's final plan
        summary, saves = self.follow(plans, first)
        self.assertEqual(saves, [4])                            # one save, at the end
        self.assertEqual((summary["added"], summary["plans"]), (4, 3))
        self.assertEqual(sorted(t.title for t in self.db().tracks),
                         [f"Song {i}" for i in range(4)])
        pls = {p.name: [t.title for t in p.tracks] for p in self.db().playlists
               if not p.is_master}
        self.assertEqual(pls, {"Favorites": [f"Song {i}" for i in range(4)]})
        self.assertEqual(len(self.rec.tracks(G)), 4)
        self.assertEqual(self.rec.copied(G), [])

    def test_a_run_that_goes_away_still_ends_with_a_save(self):
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(3)]
        self.apply(self.manifest(songs[2:]))                    # already on the player
        first = self.interim(songs[:2], songs[2:])
        summary, saves = self.follow([], first)                 # no plan ever follows
        self.assertEqual(saves, [3])
        self.assertEqual((summary["added"], summary["removed"]), (2, 0))  # waiting kept
        self.assertEqual(len(self.rec.tracks(G)), 3)

    def test_safe_hours_stop_copying_and_finish_the_sync(self):
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(4)]
        favs = [("starred", "Favorites", [s["id"] for s in songs])]
        checks = []

        def wall():                          # the window opens after two songs
            checks.append(1)
            return 0 if len(checks) <= 2 else 1000
        first = self.interim(songs[:3], songs[3:], favs)
        later = [self.manifest(songs, favs)]           # never reached: safe hours
        summary, saves = self.follow(later, first, deadline=500, wall=wall)
        self.assertTrue(summary["paused"])
        self.assertEqual(summary["added"], 2)
        self.assertEqual(saves, [2])                     # finished properly: one save
        pls = {p.name: len(p.tracks) for p in self.db().playlists if not p.is_master}
        self.assertEqual(pls, {"Favorites": 2})
        self.assertEqual(len(self.rec.tracks(G)), 2)
        self.assertEqual(self.rec.copied(G), [])
        self.assertEqual(self.apply(self.manifest(songs, favs))["added"], 2)   # after

    def test_no_more_than_the_stock_limit_is_added(self):
        import dock_limits
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(5)]
        with mock.patch.object(dock_limits, "STOCK_LIMIT", 3):
            summary = self.apply(self.manifest(songs))
        self.assertEqual((summary["added"], summary["not_added_limit"]), (3, 2))
        self.assertEqual(len(self.db().tracks), 3)

    def test_the_limit_follows_the_ipods_model(self):
        import dock_limits
        self.rec.upsert_player(G, model="xA002")
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(5)]
        with mock.patch.dict(dock_limits.MODEL_SONGS, {"A002": 3}):   # stops at 3 x 0.94
            summary = self.apply(self.manifest(songs))
        self.assertEqual((summary["added"], summary["not_added_limit"]), (3, 2))

    def test_unsaved_tracks_are_capped(self):
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(5)]
        with mock.patch.object(h, "SAVE_AFTER", 2):
            _, saves = self.follow([], self.manifest(songs))
        self.assertEqual(saves, [2, 4, 5])

    def test_database_saved_once_unless_an_hour_passes(self):
        songs = [self.song(f"n{i}", f"Song {i}") for i in range(7)]
        saves, now = [], [0]

        def counting_save(db, guid):
            saves.append(len(db.tracks))
            h.checked_save(db, guid)

        def clock():
            now[0] += 25 * 60                   # each track "takes" 25 minutes
            return now[0]
        self.apply(self.manifest(songs[:3]), save=counting_save)
        self.assertEqual(saves, [3])                            # one save at the end
        saves.clear()
        self.apply(self.manifest(songs), save=counting_save, clock=clock)
        self.assertEqual(saves, [6, 7])                         # after an hour, then the end
        self.assertEqual(self.rec.copied(G), [])

    def test_tracks_saved_but_not_recorded_are_adopted(self):
        a = self.song("n1", "One")
        with mock.patch.object(self.rec, "add_track"):          # record write "lost"
            self.apply(self.manifest([a]))
        db = self.db()
        report = h.reconcile(db, self.rec, G, self.mount)
        self.assertEqual(report["adopted"], 1)
        self.assertEqual(h.apply_plan(db, self.rec, G, self.mount,
                                      self.manifest([a]), self.cache)["added"], 0)

    def test_reset_player_is_detected_and_rebuilt(self):
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a, b]))
        shutil.rmtree(self.mount)                               # factory restore
        fx.make_ipod(self.mount, [], os.path.join(self.tmp, "src"))
        db = self.db()
        report = h.reconcile(db, self.rec, G, self.mount)
        self.assertTrue(report["reset"])
        summary = h.apply_plan(db, self.rec, G, self.mount, self.manifest([a, b]), self.cache)
        self.assertEqual(summary["added"], 2)

    def test_foreign_tracks_left_alone(self):
        import pygpod
        db = self.db()
        db.add_track(fx.make_mp3(os.path.join(self.tmp, "mine.mp3"), "Not the dock's"))
        db.save()
        report = h.reconcile(self.db(), self.rec, G, self.mount)
        self.assertEqual(report["foreign"], 1)
        self.apply(self.manifest([self.song("n1", "One")]))
        self.assertIn("Not the dock's", [t.title for t in pygpod.Database(self.mount).tracks])

    def add_by_hand(self, title, artist="Artist", seconds=2, album="Album"):
        db = self.db()
        db.add_track(fx.make_mp3(os.path.join(self.tmp, f"{title}.mp3"), title,
                                 artist=artist, album=album, seconds=seconds))
        db.save()

    def test_hand_copied_matching_track_adopted_not_duplicated(self):
        self.add_by_hand("BLOOM", album="CURRENTS")              # like the Mac test
        a = self.song("n1", "BLOOM")
        self.apply(self.manifest([a], [("starred", "Favorites", ["n1"])]))
        db = self.db()
        self.assertEqual([t.title for t in db.tracks], ["BLOOM"])     # no duplicate
        self.assertEqual(h.navidrome_id_from(db.tracks[0]), "n1")     # saved
        favs = [p for p in db.playlists if p.name == "Favorites"][0]
        self.assertEqual([t.title for t in favs.tracks], ["BLOOM"])

    def test_hand_copied_old_format_is_replaced(self):
        # An old AAC-era copy (here: a different file type) of a track now
        # cached as MP3 is adopted, then replaced by the current file.
        db = self.db()
        src = fx.make_mp3(os.path.join(self.tmp, "old.mp3"), "BLOOM", seconds=2)
        m4a = os.path.join(self.tmp, "old.m4a")
        os.rename(src, m4a)
        try:
            db.add_track(m4a)
        except Exception:
            self.skipTest("pygpod won't add a fake .m4a")
        db.save()
        a = self.song("n1", "BLOOM")
        summary = self.apply(self.manifest([a]))
        self.assertEqual((summary["replaced"], summary["added"]), (1, 1))
        tracks = self.db().tracks
        self.assertEqual(len(tracks), 1)
        self.assertTrue(tracks[0].ipod_path.endswith(".mp3"))

    def test_ambiguous_match_not_adopted(self):
        self.add_by_hand("Intro")
        a, b = self.song("n1", "Intro", album="A"), self.song("n2", "Intro", album="B")
        report = h.reconcile(self.db(), self.rec, G, self.mount,
                             manifest=self.manifest([a, b]))
        self.assertEqual((report["adopted"], report["foreign"]), (0, 1))

    def test_length_mismatch_not_adopted(self):
        self.add_by_hand("BLOOM", seconds=9)
        report = h.reconcile(self.db(), self.rec, G, self.mount,
                             manifest=self.manifest([self.song("n1", "BLOOM")]))
        self.assertEqual(report["foreign"], 1)

    def test_navidrome_album_name_used(self):
        a = dict(self.song("n1", "Salt in the Wounds", album="Inertia"),
                 album="Inertia (deluxe digital)")              # file tag differs
        self.apply(self.manifest([a]))
        self.assertEqual(self.db().tracks[0].album, "Inertia (deluxe digital)")

    def untagged(self, nid, title):
        path = os.path.join(self.cache, "tracks", f"{nid}.mp3")
        with open(path, "wb") as f:
            f.write(fx.FRAME * int(2 * fx.FRAMES_PER_SECOND))
        return dict(self.song(nid, title), artist="LEASHES")

    def test_untagged_file_named_from_navidrome(self):
        self.apply(self.manifest([self.untagged("sFqzz", "FERAL")]))
        t = self.db().tracks[0]
        self.assertEqual((t.title, t.artist), ("FERAL", "LEASHES"))   # not "sFqzz"

    def test_untagged_track_already_on_player_is_renamed(self):
        a = self.untagged("sFqzz", "FERAL")
        with mock.patch.object(h, "fill_missing_names", lambda track, t: False):
            self.apply(self.manifest([a]))                 # added the old way
        self.assertEqual(self.db().tracks[0].title, "sFqzz")
        summary = self.apply(self.manifest([a]))
        self.assertEqual((summary["renamed"], summary["added"]), (1, 0))  # no re-copy
        t = self.db().tracks[0]
        self.assertEqual((t.title, t.artist), ("FERAL", "LEASHES"))
        self.assertEqual(self.apply(self.manifest([a]))["renamed"], 0)

    def test_corrected_album_name_reaches_tracks_on_player(self):
        a = self.song("p10", "Hold Your Colour", album="Hold Your Colour")
        self.apply(self.manifest([a]))
        fixed = dict(a, album="Hold Your Colour (2007 re-release)")
        summary = self.apply(self.manifest([fixed]))
        self.assertEqual((summary["renamed"], summary["added"]), (1, 0))   # no re-copy
        self.assertEqual(self.db().tracks[0].album, "Hold Your Colour (2007 re-release)")
        self.assertEqual(self.apply(self.manifest([fixed]))["renamed"], 0)

    def test_plan_genre_replaces_file_tags_on_new_and_existing_tracks(self):
        a = self.song("g1", "Liebe")
        self.apply(self.manifest([a]))                     # plan without genres
        self.apply(self.manifest([dict(a, genre="Electronic"),
                                  dict(self.song("g2", "Squaredance"), genre="Chiptune")]))
        genres = {t.title: t.genre for t in self.db().tracks}
        self.assertEqual(genres, {"Liebe": "Electronic", "Squaredance": "Chiptune"})
        summary = self.apply(self.manifest([dict(a, genre="Pop"),
                                            dict(self.song("g2", "Squaredance"),
                                                 genre="Chiptune")]))
        self.assertEqual((summary["renamed"], summary["added"]), (1, 0))   # no re-copy
        self.assertEqual({t.title: t.genre for t in self.db().tracks}["Liebe"], "Pop")

    def album_list_titles(self):
        """Titles in the order the iPod's album browse list (sort index 4)
        gives them, read back from the saved iTunesDB."""
        import struct
        db = self.db()
        ids = [t.track_id for t in db.tracks]          # the master playlist's order
        title = {t.track_id: t.title for t in db.tracks}
        with open(os.path.join(self.mount, "iPod_Control", "iTunes", "iTunesDB"), "rb") as f:
            data = f.read()
        pos = data.find(b"mhod")
        while pos != -1:
            hlen, _, mtype = struct.unpack_from("<III", data, pos + 4)
            if mtype == 52:
                key, count = struct.unpack_from("<II", data, pos + hlen)
                if key == 4:
                    idx = struct.unpack_from(f"<{count}I", data, pos + hlen + 48)
                    return [title[ids[i]] for i in idx]
            pos = data.find(b"mhod", pos + 4)
        self.fail("no album sort index in the iTunesDB")

    def test_album_list_follows_track_numbers_not_add_order(self):
        # The title track went on first (its album name differed back then).
        hyc = self.song("t10", "Hold Your Colour", album="HYC", track=10)
        self.apply(self.manifest([hyc]))
        rest = [self.song(f"t{n}", f"Song {n}", album="HYC", track=n) for n in (2, 1, 3)]
        self.apply(self.manifest([hyc] + rest))
        self.assertEqual(self.album_list_titles(),
                         ["Song 1", "Song 2", "Song 3", "Hold Your Colour"])

    def test_sort_order_marker(self):
        self.assertTrue(h.sort_order_outdated(self.mount))
        h.mark_sort_order(self.mount)
        self.assertFalse(h.sort_order_outdated(self.mount))

    def test_orphan_files_removed(self):
        stray = os.path.join(self.mount, "iPod_Control", "Music", "F01", "old.m4a")
        with open(stray, "wb") as f:
            f.write(b"leftover")
        self.assertEqual(h.reconcile(self.db(), self.rec, G, self.mount)["orphans"], 1)
        self.assertFalse(os.path.exists(stray))

    def test_playlist_membership_rename_and_removal(self):
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a, b], [("playlist:P", "Mel Test", ["n1"]),
                                          ("starred", "Favorites", ["n2"])]))
        self.apply(self.manifest([a, b], [("playlist:P", "Road Trip", ["n1", "n2"])]))
        pls = {p.name: [t.title for t in p.tracks] for p in self.db().playlists
               if not p.is_master}
        self.assertEqual(pls, {"Road Trip": ["One", "Two"]})

    def test_emptied_playlist_of_the_same_name_is_refilled(self):
        # E.g. after a mass removal took every track out of it (2026-10-23).
        db = self.db()
        db.create_playlist("Favorites")
        db.save()
        a = self.song("n1", "One")
        self.apply(self.manifest([a], [("starred", "Favorites", ["n1"])]))
        favs = [p for p in self.db().playlists if p.name == "Favorites"]
        self.assertEqual([[t.title for t in p.tracks] for p in favs], [["One"]])

    def test_playlist_of_tracks_the_record_knows_is_adopted(self):
        # Adopted hand-copied tracks have no Navidrome ID in their comment,
        # but the record knows them.
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a], [("playlist:Mix", "Mix", ["n1"])]))
        db = self.db()
        for t in db.tracks:
            t.comment = ""
        h.checked_save(db, G)
        self.rec.set_managed_playlists(G, {})                     # forgotten by the record
        self.apply(self.manifest([a, b], [("playlist:Mix", "Mix", ["n1", "n2"])]))
        mixes = [p for p in self.db().playlists if p.name == "Mix"]
        self.assertEqual([[t.title for t in p.tracks] for p in mixes], [["One", "Two"]])

    def test_lost_record_readopts_the_docks_playlists(self):
        # A new dock (or a lost record) re-adopts tracks by their Navidrome
        # ID; its playlists, holding only such tracks, must follow, or they
        # never update again (seen 2026-10-23 after moving to a new Pi).
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a], [("playlist:Mix", "Mix", ["n1"])]))
        self.rec.close()
        self.rec = Record(os.path.join(self.tmp, "new-dock.db"))
        summary = self.apply(self.manifest([a, b], [("playlist:Mix", "Mix", ["n1", "n2"])]))
        self.assertEqual(summary["playlists_changed"], 1)
        mixes = [p for p in self.db().playlists if p.name == "Mix"]
        self.assertEqual([[t.title for t in p.tracks] for p in mixes], [["One", "Two"]])
        self.assertEqual(self.rec.managed_playlists(G), {"playlist:Mix": "Mix"})

    def test_playlist_with_a_track_the_dock_didnt_add_is_left_alone(self):
        own = fx.make_mp3(os.path.join(self.tmp, "own.mp3"), "Mine", seconds=2)
        db = self.db()
        mine = db.add_track(own)                                 # no Navidrome ID
        pl = db.create_playlist("Mix")
        db.add_track_to_playlist(pl, mine)
        db.save()
        a = self.song("n1", "One")
        self.apply(self.manifest([a], [("playlist:Mix", "Mix", ["n1"])]))
        mixes = [p for p in self.db().playlists if p.name == "Mix"]
        self.assertEqual([[t.title for t in p.tracks] for p in mixes], [["Mine"]])

    def test_quality_change_replaces_track(self):
        a = self.song("n1", "One")
        self.apply(self.manifest([a]))
        b = dict(a, encoding="mp3 320k")
        summary = self.apply(self.manifest([b]))
        self.assertEqual((summary["replaced"], summary["added"]), (1, 1))
        self.assertEqual(len(self.db().tracks), 1)
        self.assertEqual(self.rec.tracks(G)[0]["encoding"], "mp3 320k")

    def test_artist_and_title_follow_the_plan_without_a_copy(self):
        one, two = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([one, two]))
        files = self.files()
        renamed = dict(two, artist="Main", title="Two (feat. Guest)")
        self.apply(self.manifest([dict(one, artist="Main"), renamed]))
        self.assertEqual(self.files(), files)
        tracks = {t.title: t for t in self.db().tracks}
        self.assertEqual(tracks["Two (feat. Guest)"].artist, "Main")
        self.assertEqual(tracks["One"].artist, "Main")
        # The saved artist list, which is what the iPod's Artists menu reads.
        with open(os.path.join(self.mount, "iPod_Control", "iTunes", "iTunesDB"), "rb") as f:
            saved = f.read()
        self.assertIn("Main".encode("utf-16-le"), saved)
        self.assertEqual(saved.count(b"mhii"), 1)      # one artist item

    def test_replacing_a_file_keeps_the_ipods_counts(self):
        a = self.song("n1", "One")
        self.apply(self.manifest([a]))
        db = self.db()
        for offset, fmt, value in ((0x50, "<I", 7), (0x9C, "<I", 2), (0x1F, "<B", 80),
                                   (0x58, "<I", 3000000000)):
            db.tracks[0].set_header(offset, fmt, value)
        db.save()
        before = self.db().tracks[0]
        self.assertEqual((before.play_count, before.skip_count), (7, 2))
        summary = self.apply(self.manifest([dict(a, encoding="alac 16")]))
        self.assertEqual(summary["replaced"], 1)
        tracks = self.db().tracks
        self.assertEqual(len(tracks), 1)
        self.assertNotEqual(tracks[0].dbid, before.dbid)
        self.assertEqual((tracks[0].play_count, tracks[0].skip_count, tracks[0].rating,
                          tracks[0].time_played), (7, 2, 80, 3000000000))

    # Making room on a full player (dock_room).
    def room_setup(self, ages_days, months=3):
        """Songs on the player whose plays are `ages_days` old (None = no date)."""
        self.rec.upsert_player(G, model="xB903")
        self.now = 1_800_000_000
        songs = [self.song(f"n{i}", f"Song {i}", track=i) for i in range(len(ages_days))]
        self.apply(self.manifest(songs))
        self.rec.db.execute("UPDATE tracks SET added_at = 1000")
        self.rec.db.commit()
        dates = {s["id"]: self.now - d * 86400 for s, d in zip(songs, ages_days) if d is not None}
        self.write_dates(dates)
        return songs

    def write_dates(self, songs):
        import json
        with open(os.path.join(self.cache, dock_room.DATES_FILE), "w") as f:
            json.dump({"playlists": {}, "songs": songs}, f)

    def room_plan(self, songs, months=3):
        return dict(self.manifest(songs), make_room_months=months)

    def apply_with_room(self, plan, songs_of_room, **kw):
        """Sync on a player with room for `songs_of_room` more song files than
        it holds now, counting files as they come and go."""
        one = os.path.getsize(os.path.join(self.cache, "tracks", "n0.mp3"))
        real = shutil.disk_usage(self.tmp)
        used = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(
            os.path.join(self.mount, "iPod_Control", "Music")) for f in fs)
        total = used + h.FREE_SPACE_MARGIN + songs_of_room * one

        def usage(path):
            now_used = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(
                os.path.join(self.mount, "iPod_Control", "Music")) for f in fs)
            return real._replace(free=total - now_used)
        with mock.patch("shutil.disk_usage", side_effect=usage), \
                mock.patch("time.time", return_value=self.now):
            return self.apply(plan, wall=lambda: self.now, **kw)

    def on_player_ids(self):
        return sorted(h.navidrome_id_from(t) for t in self.db().tracks)

    def test_nothing_is_removed_when_everything_fits(self):
        songs = self.room_setup([400, 300, 200])
        new = self.song("new", "New", track=9)
        summary = self.apply_with_room(self.room_plan(songs + [new]), 2)
        self.assertEqual((summary["removed"], summary["no_space"]), (0, 0))
        self.assertEqual(self.on_player_ids(), ["n0", "n1", "n2", "new"])

    def test_only_the_oldest_songs_go_and_only_enough(self):
        songs = self.room_setup([200, 400, 300, 150])     # all older than 3 months
        new = self.song("new", "New", track=9)
        summary = self.apply_with_room(self.room_plan(songs + [new]), 0)
        self.assertEqual((summary["removed"], summary["no_space"]), (1, 0))
        self.assertEqual(self.on_player_ids(), ["n0", "n2", "n3", "new"])   # n1: oldest

    def test_songs_within_the_months_are_never_removed_and_the_sync_reports_it(self):
        songs = self.room_setup([30, 10])
        new = self.song("new", "New", track=9)
        summary = self.apply_with_room(self.room_plan(songs + [new]), 0)
        self.assertEqual((summary["removed"], summary["no_space"]), (0, 1))
        self.assertEqual(self.on_player_ids(), ["n0", "n1"])
        self.assertEqual(self.rec.player(G)["full"], 1)

    def test_old_songs_go_for_what_fits_when_not_everything_can(self):
        songs = self.room_setup([200, 10])
        new = [self.song(f"new{i}", f"New {i}", track=9) for i in (1, 2)]
        summary = self.apply_with_room(self.room_plan(songs + new), 0)
        self.assertEqual((summary["removed"], summary["added"], summary["no_space"]), (1, 1, 1))
        self.assertEqual(self.on_player_ids(), ["n1", "new1"])

    def test_songs_with_no_play_go_before_played_ones(self):
        songs = self.room_setup([200, None])
        new = self.song("new", "New", track=9)
        self.apply_with_room(self.room_plan(songs + [new]), 0)
        self.assertEqual(self.on_player_ids(), ["n0", "new"])

    def test_a_song_recently_added_to_the_player_is_safe(self):
        songs = self.room_setup([None, 200])
        self.rec.db.execute("UPDATE tracks SET added_at = ? WHERE navidrome_id = 'n0'",
                            (self.now - 86400,))
        self.rec.db.commit()
        new = self.song("new", "New", track=9)
        self.apply_with_room(self.room_plan(songs + [new]), 0)
        self.assertEqual(self.on_player_ids(), ["n0", "new"])

    def test_turned_off_or_without_dates_nothing_goes(self):
        songs = self.room_setup([400])
        new = self.song("new", "New", track=9)
        summary = self.apply_with_room(self.manifest(songs + [new]), 0)      # setting off
        self.assertEqual((summary["removed"], summary["no_space"]), (0, 1))
        os.remove(os.path.join(self.cache, dock_room.DATES_FILE))
        summary = self.apply_with_room(self.room_plan(songs + [new]), 0)     # no dates
        self.assertEqual((summary["removed"], summary["no_space"]), (0, 1))

    def album_setup(self, spec):
        """Songs n0, n1, ... on the player from (album, play age in days) pairs."""
        self.rec.upsert_player(G, model="xB903")
        self.now = 1_800_000_000
        songs = [self.song(f"n{i}", f"Song {i}", album=album, track=i)
                 for i, (album, _) in enumerate(spec)]
        self.apply(self.manifest(songs))
        self.rec.db.execute("UPDATE tracks SET added_at = 1000")
        self.rec.db.commit()
        self.write_dates({s["id"]: self.now - age * 86400 for s, (_, age) in zip(songs, spec)})
        return songs

    def test_whole_albums_go_dated_by_their_newest_song(self):
        # n0 is the oldest song, but its album has n1 (300 days): B (200) is newer, so
        # by song n0 would go; by album, all of A does.
        songs = self.album_setup([("A", 400), ("A", 300), ("B", 200)])
        new = self.song("new", "New", album="C", track=9)
        summary = self.apply_with_room(dict(self.room_plan(songs + [new]),
                                            make_room_albums=True), 0)
        self.assertEqual((summary["removed"], summary["no_space"]), (2, 0))
        self.assertEqual(self.on_player_ids(), ["n2", "new"])

    def test_one_recent_play_keeps_an_album(self):
        songs = self.album_setup([("A", 400), ("A", 10), ("B", 200)])
        new = self.song("new", "New", album="C", track=9)
        self.apply_with_room(dict(self.room_plan(songs + [new]), make_room_albums=True), 0)
        self.assertEqual(self.on_player_ids(), ["n0", "n1", "new"])     # B went instead

    def test_a_recent_play_brings_a_removed_album_back_whole(self):
        songs = self.album_setup([("A", 400), ("A", 300), ("B", 200)])
        new = self.song("new", "New", album="C", track=9)
        plan = dict(self.room_plan(songs + [new]), make_room_albums=True)
        self.apply_with_room(plan, 0)                                    # A made room
        self.write_dates({"n0": self.now - 86400, "n1": self.now - 300 * 86400,
                          "n2": self.now - 200 * 86400})                 # n0 played elsewhere
        self.apply_with_room(plan, 1)
        # By song, n1 would only return into free room: n0 would take it, n2 would stay.
        self.assertEqual(self.on_player_ids(), ["n0", "n1", "new"])

    def test_removed_song_stays_off_quietly_then_returns_with_its_counts(self):
        songs = self.room_setup([400, 300])
        db = self.db()
        for t in db.tracks:
            if h.navidrome_id_from(t) == "n0":
                t.set_header(0x50, "<I", 9)
                t.set_header(0x1F, "<B", 60)
        db.save()
        new = self.song("new", "New", track=9)
        plan = self.room_plan(songs + [new])
        self.apply_with_room(plan, 0)
        self.assertEqual(self.on_player_ids(), ["n1", "new"])
        # Next sync, still full: it doesn't push anything off, nor count as an error.
        summary = self.apply_with_room(plan, 0)
        self.assertEqual((summary["removed"], summary["no_space"], summary["added"]), (0, 0, 0))
        self.assertEqual(self.rec.player(G)["full"], 0)
        records = self.rec.tracks(G)
        self.assertEqual(h.pending_changes(plan, h.counted_ids(self.rec, G, records)), (0, 0))
        self.assertIn("n0", self.rec.songs_on_every_player())
        # Room appears: it's back with the iPod's counts.
        self.apply_with_room(plan, 1)
        back = {h.navidrome_id_from(t): t for t in self.db().tracks}["n0"]
        self.assertEqual((back.play_count, back.rating), (9, 60))
        self.apply_with_room(plan, 0)
        self.assertEqual(self.rec.room_removed(G), {})

    def test_removed_song_in_an_updated_playlist_returns_as_a_new_song(self):
        songs = self.room_setup([400, 300])
        new = self.song("new", "New", track=9)
        plan = self.room_plan(songs + [new])
        self.apply_with_room(plan, 0)
        self.write_dates({"n0": self.now - 86400, "n1": self.now - 300 * 86400})
        self.apply_with_room(plan, 0)
        self.assertEqual(self.on_player_ids(), ["n0", "new"])

    def test_a_swap_keeps_the_songs_original_date(self):
        plan = self.counted_swap()
        self.rec.db.execute("UPDATE tracks SET added_at = 1000")
        self.rec.db.commit()
        self.apply(plan)
        self.assertEqual(self.rec.tracks(G)[0]["added_at"], 1000)

    def test_swaps_dont_push_songs_off(self):
        songs = self.room_setup([400, 300])
        shutil.copy(os.path.join(self.cache, "tracks", "n0.mp3"),
                    os.path.join(self.cache, "tracks", "n0.m4a"))
        plan = self.room_plan([dict(songs[0], file="tracks/n0.m4a", encoding="alac 16"), songs[1]])
        summary = self.apply_with_room(plan, 0)
        self.assertEqual((summary["removed"], summary["swaps_no_room"]), (0, 1))
        self.assertEqual(self.on_player_ids(), ["n0", "n1"])

    def test_a_rating_from_the_play_file_reaches_the_saved_database(self):
        from types import SimpleNamespace as Entry
        self.apply(self.manifest([self.song("n1", "One")]))
        db = self.db()
        db.merge_play_counts([Entry(play_count=1, time_played=0, rating=100, skip_count=0,
                                    time_skipped=0, bookmark_time=0)])
        h.checked_save(db, G)
        self.assertEqual(self.db().tracks[0].rating, 100)

    # Ratings become favorites.
    def rate(self, stars):
        db = self.db()
        db.tracks[0].rating = stars * 20
        return db

    def favorites_after(self, db, stars=4):
        h.queue_favorites(db, self.rec, G, stars)
        return self.rec.unsent_favorites()

    def test_four_or_five_stars_queue_a_favorite_lower_doesnt(self):
        self.apply(self.manifest([self.song("n1", "One")]))
        self.assertEqual(self.favorites_after(self.rate(3)), [])
        self.assertEqual(self.favorites_after(self.rate(4)), ["n1"])

    def test_favorited_once_even_if_it_rises_or_the_favorite_is_removed(self):
        self.apply(self.manifest([self.song("n1", "One")]))
        self.favorites_after(self.rate(4))
        self.rec.mark_favorited("n1")
        self.assertEqual(self.favorites_after(self.rate(4)), [])
        self.assertEqual(self.favorites_after(self.rate(5)), [])

    def test_dropping_and_rising_again_counts_as_new(self):
        self.apply(self.manifest([self.song("n1", "One")]))
        self.favorites_after(self.rate(5))
        self.rec.mark_favorited("n1")
        self.assertEqual(self.favorites_after(self.rate(2)), [])
        self.assertEqual(self.favorites_after(self.rate(5)), ["n1"])

    def test_a_song_already_a_favorite_gets_nothing_sent(self):
        song = self.song("n1", "One")
        self.apply(self.manifest([song]))
        plan = self.manifest([dict(song, sources=["starred"])])
        h.queue_favorites(self.rate(5), self.rec, G, 4, plan)
        self.assertEqual(self.rec.unsent_favorites(), [])

    def test_a_song_from_a_flow_queues_its_album_too(self):
        song = self.song("n1", "One")
        self.apply(self.manifest([song]))
        plan = self.manifest([dict(song, sources=["playlist:Trending DnB Mix"])])
        plan["playlists"] = [{"target": "playlist:Trending DnB Mix", "id": "flow:x",
                              "flow": True, "song_ids": ["n1"]}]
        h.queue_favorites(self.rate(5), self.rec, G, 4, plan)
        self.assertEqual(self.rec.favorite_albums_wanted(), set())      # setting off
        plan["favorite_flow_albums"] = True
        self.rec.db.execute("DELETE FROM rated_favorites")
        h.queue_favorites(self.rate(5), self.rec, G, 4, plan)
        self.assertEqual(self.rec.favorite_albums_wanted(), {"n1"})

    def test_no_rating_can_remove_a_favorite(self):
        # 1 star on a favorite, then every other rating: only "star" is ever sent,
        # and no code in the dock can send anything else about favorites.
        import dock_plays
        import glob
        self.apply(self.manifest([self.song("n1", "One")]))
        calls = []
        client = mock.Mock(call=lambda method, **kw: calls.append(method))
        for stars in (5, 1, 0, 5, 1, 4, 0):
            h.queue_favorites(self.rate(stars), self.rec, G, 4)
            dock_plays.upload_favorites(client, self.rec)
        self.assertEqual(set(calls) - {"getSong", "search3"}, {"star"})   # lookups only read
        root = os.path.join(os.path.dirname(__file__), "..", "songdock")
        for path in glob.glob(os.path.join(root, "*", "*.py")):
            with open(path) as f:
                self.assertNotIn("unstar", f.read().lower(), path)

    def test_threshold_can_be_five(self):
        self.apply(self.manifest([self.song("n1", "One")]))
        self.assertEqual(self.favorites_after(self.rate(4), stars=5), [])
        self.assertEqual(self.favorites_after(self.rate(5), stars=5), ["n1"])

    def test_rating_lowered_before_it_was_sent_still_goes(self):
        self.apply(self.manifest([self.song("n1", "One")]))
        self.favorites_after(self.rate(5))
        self.assertEqual(self.favorites_after(self.rate(1)), ["n1"])

    # On-The-Go (user, 2026-11-26): favorites, and lists that survive syncs.
    def write_otg(self, nids, name="OTGPlaylistInfo"):
        """An On-The-Go file as the iPod writes it: positions in its track list."""
        import struct
        order = [h.navidrome_id_from(t) for t in self.db().tracks]
        positions = [order.index(n) for n in nids]
        data = struct.pack("<4sIIII", b"mhpo", 0x14, 4, len(positions), 0)
        data += b"".join(struct.pack("<I", p) for p in positions)
        with open(os.path.join(self.mount, "iPod_Control", "iTunes", name), "wb") as f:
            f.write(data)

    def read_otg(self, name="OTGPlaylistInfo"):
        """The songs an On-The-Go file points at, in the live database."""
        import ipod_db
        with open(os.path.join(self.mount, "iPod_Control", "iTunes", name), "rb") as f:
            positions = ipod_db.parse_otg(f.read())[3]
        tracks = self.db().tracks
        return [h.navidrome_id_from(tracks[p]) for p in positions]

    def apply_with_otg(self, manifest):
        db = self.db()
        db.otg = h.read_on_the_go(db, self.mount)
        report = h.reconcile(db, self.rec, G, self.mount, manifest=manifest)
        h.apply_plan(db, self.rec, G, self.mount, manifest, self.cache,
                     dirty=report["dirty"], pending=report["pending"])
        return db

    def test_on_the_go_follows_its_songs_when_the_database_changes(self):
        songs = [self.song(f"n{i}", f"Song {i}", track=i) for i in range(1, 5)]
        self.apply(self.manifest(songs))
        self.write_otg(["n4", "n2"])
        self.write_otg(["n3"], name="OTGPlaylistInfo_1")       # a list saved on the iPod
        self.apply_with_otg(self.manifest([songs[1], songs[2], songs[3]]))   # n1 goes
        self.assertEqual(self.read_otg(), ["n4", "n2"])
        self.assertEqual(self.read_otg("OTGPlaylistInfo_1"), ["n3"])
        self.apply_with_otg(self.manifest([songs[2], songs[3]]))   # a song in the list goes
        self.assertEqual(self.read_otg(), ["n4"])

    def test_on_the_go_is_right_after_a_sync_cut_short_between_the_two_writes(self):
        import ipod_db
        songs = [self.song(f"n{i}", f"Song {i}", track=i) for i in range(1, 4)]
        self.apply(self.manifest(songs))
        self.write_otg(["n3"])
        with mock.patch.object(ipod_db.OnTheGo, "after_replace",
                               side_effect=OSError(5, "unplugged")):
            with self.assertRaises(OSError):
                self.apply_with_otg(self.manifest(songs[1:]))
        # The new database is on the iPod, the list still has the old positions.
        self.assertEqual([h.navidrome_id_from(t) for t in self.db().tracks], ["n2", "n3"])
        db = self.db()
        self.assertEqual(h.on_the_go_ids(h.read_on_the_go(db, self.mount), self.rec, G),
                         {"n3"})
        self.apply_with_otg(self.manifest(songs[1:] + [self.song("n4", "Four", track=4)]))
        self.assertEqual(self.read_otg(), ["n3"])

    def test_an_unchanged_database_leaves_on_the_go_alone(self):
        songs = [self.song(f"n{i}", f"Song {i}", track=i) for i in range(1, 3)]
        self.apply(self.manifest(songs))
        self.write_otg(["n2"])
        self.apply_with_otg(self.manifest(songs))
        import ipod_db
        self.assertFalse(os.path.exists(os.path.join(self.mount, *ipod_db.OTG_STATE)))

    def test_a_song_in_on_the_go_is_favorited_once(self):
        songs = [self.song("n1", "One"), self.song("n2", "Two", track=2)]
        self.apply(self.manifest(songs))
        self.write_otg(["n2"])
        db = self.db()
        ids = h.on_the_go_ids(h.read_on_the_go(db, self.mount), self.rec, G)
        self.assertEqual(ids, {"n2"})
        h.queue_favorites(db, self.rec, G, 0, None, ids)     # ratings off: still counts
        self.assertEqual(self.rec.unsent_favorites(), ["n2"])
        self.rec.mark_favorited("n2")
        # Still in the list and unrated: not sent again, and not forgotten either.
        h.queue_favorites(self.db(), self.rec, G, 4, None, ids)
        h.queue_favorites(self.db(), self.rec, G, 4, None, ids)
        self.assertEqual(self.rec.unsent_favorites(), [])
        # Out of the list and unrated, then back in: a new favorite.
        h.queue_favorites(self.db(), self.rec, G, 4, None, set())
        h.queue_favorites(self.db(), self.rec, G, 4, None, ids)
        self.assertEqual(self.rec.unsent_favorites(), ["n2"])

    def test_sync_favorites_on_the_go_songs_only_when_the_plan_says_so(self):
        songs = [self.song("n1", "One"), self.song("n2", "Two", track=2)]
        plan = self.manifest(songs)
        self.apply(plan)
        self.write_otg(["n1"])
        work = os.path.join(self.tmp, "work")
        backups = os.path.join(self.tmp, "backups")
        with mock.patch.object(h, "ensure_sysinfo"):
            h.sync_player(self.mount, G, self.rec, plan, self.cache, work, backups, write=True)
            self.assertEqual(self.rec.unsent_favorites(), [])
            h.sync_player(self.mount, G, self.rec, dict(plan, favorite_on_the_go=True),
                          self.cache, work, backups, write=True)
        self.assertEqual(self.rec.unsent_favorites(), ["n1"])

    def test_temporary_files_go_in_the_work_folder_not_tmp(self):
        # pygpod spools new covers in a temporary file until a save; /tmp on the Pi is
        # RAM (208 MB), which hundreds of new covers filled on 2026-11-29.
        plan = self.manifest([self.song("n1", "One")])
        work = os.path.join(self.tmp, "work")
        backups = os.path.join(self.tmp, "backups")
        seen = []
        real = h.follow_plans

        def follow(*a, **kw):
            seen.append(tempfile.gettempdir())
            return real(*a, **kw)
        before = tempfile.tempdir
        with mock.patch.object(h, "ensure_sysinfo"), \
                mock.patch.object(h, "follow_plans", follow):
            h.sync_player(self.mount, G, self.rec, plan, self.cache, work, backups, write=True)
        self.assertEqual(seen, [os.path.join(work, "tmp")])
        self.assertEqual(tempfile.tempdir, before)
        # A failed sync puts the setting back too.
        with mock.patch.object(h, "ensure_sysinfo"), \
                mock.patch.object(h, "follow_plans", side_effect=OSError(28, "full")):
            with self.assertRaises(OSError):
                h.sync_player(self.mount, G, self.rec, plan, self.cache, work, backups,
                              write=True)
        self.assertEqual(tempfile.tempdir, before)

    def test_singles_album_keeps_a_cover_per_song_even_at_the_same_size(self):
        # Two different covers of exactly the same size: the one case where sharing
        # by album name and size would show the wrong art.
        import io
        from PIL import Image

        def cover(colour):
            out = io.BytesIO()
            Image.new("RGB", (64, 64), colour).save(out, "PNG")
            return out.getvalue().ljust(400, b"\0")     # the same size exactly
        covers = [cover((200, 0, 0)), cover((0, 0, 200))]
        self.assertEqual(len(covers[0]), len(covers[1]))

        def images(album):
            art = iter(covers)
            songs = [self.song(f"{album}{i}", f"Song {i}", album=album, track=i) for i in (1, 2)]
            with mock.patch("pygpod.tags.extract_artwork", side_effect=lambda p: next(art)):
                self.apply(self.manifest(songs))
            return {t.mhii_link for t in self.db().tracks if t.album == album}
        self.assertEqual(len(images("Whole")), 1)         # a normal album shares by name + size
        self.assertEqual(len(images("Fox Singles")), 2)

    def counted_swap(self):
        """A song with iPod counts, plus a playlist, and a plan to swap it."""
        a = self.song("n1", "One")
        lists = [("playlist:L", "L", ["n1"])]
        self.apply(self.manifest([a], lists))
        db = self.db()
        db.tracks[0].set_header(0x50, "<I", 7)
        db.tracks[0].set_header(0x1F, "<B", 80)
        db.save()
        shutil.copy(os.path.join(self.cache, "tracks", "n1.mp3"),
                    os.path.join(self.cache, "tracks", "n1.m4a"))
        return self.manifest([dict(a, file="tracks/n1.m4a", encoding="alac 16")], lists)

    def test_power_cut_during_a_swap_keeps_the_old_track_and_its_counts(self):
        plan = self.counted_swap()
        before = self.db().tracks[0].dbid

        def power_cut(db, guid):
            raise RuntimeError("power cut")
        with self.assertRaises(RuntimeError):
            self.apply(plan, save=power_cut)
        self.assertEqual(len(self.files()), 2)                # the new file was copied
        track = self.db().tracks[0]
        self.assertEqual((track.dbid, track.play_count, track.rating), (before, 7, 80))
        self.apply(plan)                                      # the next sync finishes it
        tracks = self.db().tracks
        self.assertEqual(len(tracks), 1)
        self.assertNotEqual(tracks[0].dbid, before)
        self.assertEqual((tracks[0].play_count, tracks[0].rating), (7, 80))
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(self.rec.copied(G), [])
        self.assertEqual([t.dbid for t in self.db().playlists[-1].tracks], [tracks[0].dbid])

    def test_safe_hours_before_a_swap_leaves_the_song_alone(self):
        plan = self.counted_swap()
        before = self.db().tracks[0].dbid
        session = h.new_session()
        summary = self.apply(plan, session=session, deadline=1, wall=lambda: 2)
        self.assertTrue(session["paused"])
        self.assertEqual((summary["replaced"], summary["removed"]), (0, 0))
        track = self.db().tracks[0]
        self.assertEqual((track.dbid, track.play_count), (before, 7))
        self.assertEqual(len(self.files()), 1)

    def test_swap_keeps_its_counts_and_playlist_place(self):
        plan = self.counted_swap()
        self.apply(plan)
        db = self.db()
        self.assertEqual((db.tracks[0].play_count, db.tracks[0].rating), (7, 80))
        self.assertEqual([t.dbid for t in db.playlists[-1].tracks], [db.tracks[0].dbid])
        self.assertEqual(len(self.files()), 1)

    def test_tight_player_saves_between_swaps_to_free_the_old_files(self):
        songs = [self.song(f"n{i}", f"Song {i}", track=i) for i in (1, 2)]
        self.apply(self.manifest(songs))
        new = []
        for s in songs:
            shutil.copy(os.path.join(self.cache, s["file"]),
                        os.path.join(self.cache, "tracks", f"{s['id']}.m4a"))
            new.append(dict(s, file=f"tracks/{s['id']}.m4a", encoding="alac 16"))
        one = os.path.getsize(os.path.join(self.cache, songs[0]["file"]))
        saves, copying = [], []                       # room for one extra file at a time
        real = shutil.disk_usage(self.tmp)

        def save(db, guid):
            saves.append(1)
            h.checked_save(db, guid)

        def free(path):
            extra = one if saves or not copying else 0
            return real._replace(free=h.FREE_SPACE_MARGIN + extra)
        with mock.patch("shutil.disk_usage", side_effect=free):
            summary = self.apply(self.manifest(new), save=save,
                                 progress=lambda *a: copying.append(1))
        self.assertEqual((summary["replaced"], summary["swaps_no_room"]), (2, 0))
        self.assertEqual(len(saves), 2)
        self.assertEqual(len(self.db().tracks), 2)

    def swap_with_free(self, free):
        """An MP3 on the player, then the plan asks for a 40 MB lossless file."""
        a = self.song("n1", "One")
        self.apply(self.manifest([a]))
        with open(os.path.join(self.cache, "tracks", "n1.m4a"), "wb") as f:
            f.truncate(40_000_000)
        before = self.db().tracks[0].dbid
        usage = shutil.disk_usage(self.tmp)
        with mock.patch("shutil.disk_usage", return_value=usage._replace(free=free)):
            summary = self.apply(self.manifest(
                [dict(a, file="tracks/n1.m4a", encoding="alac 16", title="Renamed")]))
        return before, summary

    def test_album_cover_swapped_in_place_once(self):
        # The plan's `art` (dock_prepare.album_art): tracks already on the player that
        # show another cover get the album's, no re-copy; the record remembers it.
        from PIL import Image
        songs = [self.song("n1", "One", cover=True), self.song("n2", "Two", track=2,
                                                               cover=True)]
        self.apply(self.manifest(songs))
        before = {t.dbid for t in self.db().tracks}
        os.makedirs(os.path.join(self.cache, "covers"), exist_ok=True)
        buf = io.BytesIO()
        Image.new("RGB", (300, 300), (200, 20, 20)).save(buf, "JPEG")
        with open(os.path.join(self.cache, "covers", "abc.jpg"), "wb") as f:
            f.write(buf.getvalue())
        summary = self.apply(self.manifest([dict(s, art="abc") for s in songs]))
        self.assertEqual((summary["art_swapped"], summary["added"]), (2, 0))
        db = self.db()
        self.assertEqual({t.dbid for t in db.tracks}, before)          # not re-copied
        links = {t.mhii_link for t in db.tracks}
        self.assertEqual(len(links), 1)                                # one shared image
        self.assertTrue(all(t.has_artwork for t in db.tracks))
        self.assertEqual(len(db.images()), 1)                          # the old one went
        self.assertEqual({r["art"] for r in self.rec.tracks(G)}, {"abc"})
        summary = self.apply(self.manifest([dict(s, art="abc") for s in songs]))
        self.assertEqual(summary["art_swapped"], 0)                    # once

    def test_new_copies_record_the_cover_they_carry(self):
        self.apply(self.manifest([dict(self.song("n1", "One", cover=True), art="abc")]))
        self.assertEqual(self.rec.tracks(G)[0]["art"], "abc")
        self.assertEqual(self.apply(self.manifest(
            [dict(self.song("n1", "One"), art="abc")]))["art_swapped"], 0)

    def test_a_6th_gen_classic_is_filled_only_to_128_gb(self):
        # Its firmware uses only the first 128 GB (dock_limits.storage_cap). 500 GB fitted,
        # 128 GB used: plenty free on the disk, none the iPod can use.
        usage = shutil.disk_usage(self.tmp)._replace(total=500 * 10 ** 9,
                                                     free=500 * 10 ** 9 - 2 ** 37)
        self.rec.upsert_player(G, model="xB029", source="manual")
        with mock.patch("shutil.disk_usage", return_value=usage):
            summary = self.apply(self.manifest([self.song("n1", "One")]))
        self.assertEqual((summary["added"], summary["not_added_full"]), (0, 1))

    def test_a_guessed_6th_gen_classic_is_filled_as_before(self):
        # A guess (every classic shares a USB ID) may be a 7th gen, which uses it all
        usage = shutil.disk_usage(self.tmp)._replace(total=500 * 10 ** 9,
                                                     free=500 * 10 ** 9 - 2 ** 37)
        self.rec.upsert_player(G, model="xB029", source="guess")
        with mock.patch("shutil.disk_usage", return_value=usage):
            summary = self.apply(self.manifest([self.song("n1", "One")]))
        self.assertEqual((summary["added"], summary["not_added_full"]), (1, 0))

    def test_swap_without_room_keeps_the_song_as_it_is(self):
        self.rec.upsert_player(G, model="xB903")
        before, summary = self.swap_with_free(h.FREE_SPACE_MARGIN + 1_000_000)
        self.assertEqual((summary["replaced"], summary["removed"], summary["swaps_no_room"]),
                         (0, 0, 1))
        track = self.db().tracks[0]
        self.assertEqual((track.dbid, track.title), (before, "Renamed"))    # names still follow
        self.assertEqual(self.rec.tracks(G)[0]["encoding"], "mp3 v0")
        self.assertEqual(self.rec.player(G)["swaps_no_room"], 1)

    def test_a_full_sync_marks_the_player_and_a_later_one_clears_it(self):
        self.rec.upsert_player(G, model="xB903")
        a = self.song("n1", "One")
        usage = shutil.disk_usage(self.tmp)
        with mock.patch("shutil.disk_usage", return_value=usage._replace(free=1000)):
            summary = self.apply(self.manifest([a]))
        self.assertEqual(summary["not_added_full"], 1)
        self.assertEqual(self.rec.player(G)["full"], 1)
        self.apply(self.manifest([a]))
        self.assertEqual(self.rec.player(G)["full"], 0)

    def test_swap_with_room_happens_and_clears_the_count(self):
        self.rec.upsert_player(G, model="xB903")
        self.rec.set_swaps_no_room(G, 5)
        before, summary = self.swap_with_free(h.FREE_SPACE_MARGIN + 100_000_000)
        self.assertEqual((summary["replaced"], summary["swaps_no_room"]), (1, 0))
        self.assertNotEqual(self.db().tracks[0].dbid, before)
        self.assertEqual(self.rec.tracks(G)[0]["encoding"], "alac 16")
        self.assertEqual(self.rec.player(G)["swaps_no_room"], 0)

    def test_swap_whose_new_file_is_gone_keeps_the_song(self):
        a = self.song("n1", "One")
        self.apply(self.manifest([a]))
        before = self.db().tracks[0].dbid
        summary = self.apply(self.manifest([dict(a, file="tracks/gone.m4a", encoding="alac 16")]))
        self.assertEqual((summary["removed"], summary["swaps_no_room"]), (0, 0))
        self.assertEqual(self.db().tracks[0].dbid, before)

    def test_room_goes_to_missing_songs_then_the_smallest_swaps(self):
        margin = h.FREE_SPACE_MARGIN
        swaps = {"big": (100, 10), "small": (30, 10), "shrinks": (10, 50)}
        self.assertEqual(h.swaps_without_room(margin + 30, swaps), {"big"})
        self.assertEqual(h.swaps_without_room(margin + 130, swaps, new_bytes=100),
                         {"big"})
        self.assertEqual(h.swaps_without_room(margin + 30, swaps, new_bytes=100),
                         {"big", "small", "shrinks"})
        self.assertEqual(h.swaps_without_room(margin, swaps, freed=500), set())

    def test_held_back_swaps_arent_counted_as_pending(self):
        plan = {"tracks": [{"id": "a", "encoding": "alac 16"}, {"id": "b", "encoding": "alac 16"}]}
        records = [{"navidrome_id": n, "encoding": "mp3 v0"} for n in ("a", "b")]
        self.assertEqual(h.conversions_ready(plan, records), (2, 0, 0))
        self.assertEqual(h.conversions_ready(plan, records, 1), (1, 0, 1))
        self.assertEqual(h.conversions_ready(plan, records, 9), (0, 0, 2))

    def test_sysinfo_restored_after_reset(self):
        self.rec.upsert_player(G, model="xB903")
        open(h.sysinfo_path(self.mount), "w").close()            # emptied by a restore
        self.assertEqual(h.ensure_sysinfo(self.mount, G, self.rec), "xB903")
        values, _ = h.read_sysinfo(self.mount)
        self.assertEqual(values, {"ModelNumStr": "xB903", "FirewireGuid": f"0x{G}"})
        self.assertEqual(self.db()._device.checksum_type.name, "HASH58")

    def test_model_from_serial_number(self):
        open(h.sysinfo_path(self.mount), "w").close()          # emptied by a restore
        model = h.ensure_sysinfo(self.mount, G, self.rec, usb_product=0x1261,
                                 block_device="/dev/sda",
                                 read_serial=lambda dev: "8K1234567Y5N")  # a Classic 80GB
        self.assertEqual(model, "xB029")
        self.assertEqual(h.read_sysinfo(self.mount)[0]["ModelNumStr"], "xB029")
        self.assertEqual(self.rec.player(G)["model"], "xB029")   # remembered

    def test_serial_read_failure_falls_back(self):
        open(h.sysinfo_path(self.mount), "w").close()

        def broken(dev):
            raise OSError("SG_IO not permitted")
        self.assertEqual(h.ensure_sysinfo(self.mount, G, self.rec, usb_product=0x1263,
                                          block_device="/dev/sda", read_serial=broken),
                         "xB903")

    def test_a_guessed_model_says_so(self):
        # 2026-11-02: a Classic 7G 160 GB was written down as xB029 with nothing in the
        # log to show the serial number hadn't matched.
        for serial, said in (("8K12345XXX", "ends in 'XXX'"), (None, "Couldn't read")):
            open(h.sysinfo_path(self.mount), "w").close()
            self.rec.db.execute("DELETE FROM players")
            with mock.patch.object(h, "log_info") as log:
                model = h.ensure_sysinfo(self.mount, G, self.rec, usb_product=0x1261,
                                         block_device="/dev/sda",
                                         read_serial=lambda dev, s=serial: s)
            lines = " | ".join(c.args[0] for c in log.call_args_list)
            self.assertEqual(model, "xB029")
            self.assertIn(said, lines)
            self.assertIn("guessed from its USB product ID (0x1261)", lines)

    def test_where_the_model_came_from_is_kept(self):
        open(h.sysinfo_path(self.mount), "w").close()
        h.ensure_sysinfo(self.mount, G, self.rec, usb_product=0x1261)      # a Classic: guessed
        self.assertEqual(self.rec.player(G)["model_source"], "guess")
        h.ensure_sysinfo(self.mount, G, self.rec, usb_product=0x1261)      # now in SysInfo
        self.assertEqual(self.rec.player(G)["model_source"], "guess")   # still a guess
        self.rec.db.execute("DELETE FROM players")
        h.ensure_sysinfo(self.mount, G, self.rec)                          # SysInfo, unknown dock
        self.assertEqual(self.rec.player(G)["model_source"], "sysinfo")

    def test_model_corrected_by_hand_within_its_family(self):
        open(h.sysinfo_path(self.mount), "w").write(f"ModelNumStr: xB029\nFirewireGuid: 0x{G}\n")
        self.rec.upsert_player(G, model="xB029", source="guess")
        self.assertEqual(h.model_change(self.mount, self.rec, G, "MC297"), ("xC297", None))
        for wanted, why in (("MB903", "would change how"),        # a nano: other database
                            ("MZ999", "isn't an iPod model"),
                            ("160GB", "isn't a model number")):
            model, reason = h.model_change(self.mount, self.rec, G, wanted)
            self.assertIsNone(model)
            self.assertIn(why, reason)
        self.assertIn("MC297", h.set_model(self.mount, self.rec, G, "xC297"))
        self.assertEqual(h.read_sysinfo(self.mount)[0],
                         {"ModelNumStr": "xC297", "FirewireGuid": f"0x{G}"})
        self.assertEqual((self.rec.player(G)["model"], self.rec.player(G)["model_source"]),
                         ("xC297", "manual"))
        self.assertEqual(h.ensure_sysinfo(self.mount, G, self.rec), "xC297")
        self.assertEqual(self.rec.player(G)["model_source"], "manual")

    def test_unknown_model_is_a_clear_error(self):
        open(h.sysinfo_path(self.mount), "w").close()
        with self.assertRaisesRegex(h.HandlerError, "Unknown iPod model"):
            h.ensure_sysinfo(self.mount, G, self.rec)
        self.assertEqual(h.ensure_sysinfo(self.mount, G, self.rec, usb_product=0x1263),
                         "xB903")

    def set_model(self, model):
        with open(h.sysinfo_path(self.mount), "w") as f:
            f.write(f"ModelNumStr: {model}\nFirewireGuid: 0x{G}\n")

    def test_saves_for_every_supported_generation(self):
        for model in ("xB029", "xB565", "xA980", "xB903",      # hash58 required
                      "xA002", "xA446", "xA004", "xA426"):     # no signature
            with self.subTest(model=model):
                self.set_model(model)
                self.assertEqual(h.ensure_sysinfo(self.mount, G, self.rec), model)
                h.checked_save(self.db(), G)

    def test_unsupported_models_refused_before_any_write(self):
        for model, reason in (("xC027", "Nano 5th Gen isn't supported"),
                              ("xC525", "Nano 6th Gen isn't supported"),
                              ("xA546", "Shuffle 2nd Gen isn't supported"),
                              ("x9282", "4th Gen isn't supported"),
                              ("xZZZZ", "Unknown iPod model xZZZZ")):
            with self.subTest(model=model):
                with open(h.sysinfo_path(self.mount), "w") as f:
                    f.write(f"ModelNumStr: {model}\n")
                with self.assertRaisesRegex(h.HandlerError, reason):
                    h.ensure_sysinfo(self.mount, G, self.rec)
                self.assertEqual(h.read_sysinfo(self.mount)[0], {"ModelNumStr": model})
                with self.assertRaisesRegex(h.HandlerError, "refusing to save"):
                    h.checked_save(self.db(), G)

    def test_empty_sysinfo_model_from_usb_id(self):
        for product, model in ((0x1261, "xB029"), (0x1209, "xA002"), (0x1260, "xA426")):
            with self.subTest(product=hex(product)):
                open(h.sysinfo_path(self.mount), "w").close()
                rec = Record(os.path.join(self.tmp, f"{product}.db"))
                self.addCleanup(rec.close)
                self.assertEqual(h.ensure_sysinfo(self.mount, G, rec, usb_product=product),
                                 model)

    def test_refuses_to_save_unsigned(self):
        with open(h.sysinfo_path(self.mount), "w") as f:
            f.write(f"FirewireGuid: 0x{G}\n")                    # model missing
        # With no model in SysInfo, pygpod borrows the model of the first
        # Apple USB device it finds (via /sys): on a dock with an iPod
        # plugged in, that made this test pass the save. Keep it hermetic.
        with mock.patch("pygpod.device.usb.detect_ipod_usb", return_value=[]), \
                self.assertRaisesRegex(h.HandlerError, "refusing to save"):
            h.checked_save(self.db(), G)

    def test_backup_and_restore(self):
        self.apply(self.manifest([self.song("n1", "One")]))
        backups = os.path.join(self.tmp, "backups")
        os.makedirs(backups)
        b = h.backup_player(self.mount, backups)
        self.apply(self.manifest([]))                            # removes the track
        self.assertEqual(len(self.db().tracks), 0)
        h.restore_backup(self.mount, b)
        self.assertEqual([t.title for t in self.db().tracks], ["One"])

    def test_failed_save_keeps_files_for_restore(self):
        a, b = self.song("n1", "One"), self.song("n2", "Two")
        self.apply(self.manifest([a, b]))
        backups = os.path.join(self.tmp, "backups")
        os.makedirs(backups)
        backup = h.backup_player(self.mount, backups)

        def failing_save(db, guid):
            raise OSError("USB unplugged")
        with self.assertRaises(OSError):
            self.apply(self.manifest([a]), save=failing_save)
        self.assertEqual(len(self.files()), 2)                   # nothing deleted yet
        h.restore_backup(self.mount, backup)
        db = self.db()
        self.assertEqual(sorted(t.title for t in db.tracks), ["One", "Two"])
        for t in db.tracks:                                      # every file is there
            self.assertTrue(os.path.exists(os.path.join(self.mount,
                                                        h.ipod_path_to_rel(t.ipod_path))))

    def test_artwork_ids_start_at_100(self):
        self.apply(self.manifest([self.song("n1", "One", cover=True),
                                  self.song("n2", "Two", cover=True)]))
        db = self.db()
        self.assertTrue(all(t.has_artwork for t in db.tracks))
        ids = [m.fields.get("image_id") for m in db.artwork_manager()._iter_mhii()] \
            if hasattr(db.artwork_manager(), "_iter_mhii") else None
        nxt = db.artwork_manager()._next_image_id
        self.assertGreaterEqual(nxt, 101)                        # used 100 ...
        self.assertEqual({t.mhii_link for t in db.tracks}, {100})   # ... shared (one album)
        if ids is not None:
            self.assertTrue(all(i >= 100 for i in ids))

    def test_navidrome_cover_added_to_track_already_on_player(self):
        a = self.song("n1", "One")                       # synced without art
        self.apply(self.manifest([a]))
        self.assertFalse(self.db().tracks[0].has_artwork)
        fx.make_mp3(os.path.join(self.cache, a["file"]), "One", seconds=2, cover=True)
        summary = self.apply(self.manifest([{**a, "cover": "navidrome"}]))
        self.assertEqual((summary["art_added"], summary["added"], summary["removed"]),
                         (1, 0, 0))                      # in place, no re-copy
        self.assertTrue(self.db().tracks[0].has_artwork)
        again = self.apply(self.manifest([{**a, "cover": "navidrome"}]))
        self.assertEqual(again["art_added"], 0)

    def test_backups_pruned(self):
        backups = os.path.join(self.tmp, "backups")
        os.makedirs(backups)
        for _ in range(5):
            h.backup_player(self.mount, backups, keep=3)
        self.assertEqual(len(os.listdir(backups)), 3)



class AlbumArtistTests(unittest.TestCase):
    def test_tracks_get_their_albums_album_artist(self):
        from types import SimpleNamespace
        track = SimpleNamespace(album="Jet Set Radio", title="Humming the Bassline",
                                artist="Hideki Naganuma", genre="Video Game", albumartist=None)
        changed = h.fill_missing_names(track, {"album": "Jet Set Radio",
                                               "artist": "Hideki Naganuma",
                                               "album_artist": "Various Artists"})
        self.assertEqual((track.albumartist, changed), ("Various Artists", {"albumartist"}))
        self.assertEqual(h.fill_missing_names(track, {"album_artist": "Various Artists"}), set())
        lone = SimpleNamespace(album="Home", title="Home", artist="Blackmill", genre="",
                               albumartist=None)
        h.fill_missing_names(lone, {"artist": "Blackmill"})               # none in the plan
        self.assertEqual(lone.albumartist, "Blackmill")

if __name__ == "__main__":
    unittest.main()
