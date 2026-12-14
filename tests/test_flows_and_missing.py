"""Aurral Flows wait until a rebuild settles, and favorites the server deletes stay
on the players in a "Missing from <server>" playlist (user, 2026-12-14).

Run: python3 -m unittest discover -s tests -v
"""

import json
import logging
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "songdock"))
import dock_paths  # noqa: E402,F401
sys.path.insert(0, os.path.dirname(__file__))
import isolate_state  # noqa: E402,F401  (before anything reads the dock's state)
import dock_prepare  # noqa: E402
import prepare_guards  # noqa: E402
from subsonic import SubsonicError  # noqa: E402
from test_dock_prepare import ROOMY, FakeServer, config, fake_convert, song  # noqa: E402

logging.disable(logging.CRITICAL)
HOUR = 3600
DAY = 24 * HOUR
T0 = 1_800_000_000


class Server(FakeServer):
    """FakeServer whose getSong knows which songs the server deleted, and which
    records stars."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.gone, self.stars, self.song_lookups = set(), [], []
        self.network_down = False

    def call(self, endpoint, **params):
        if endpoint == "getSong":
            self.song_lookups.append(params["id"])
            if self.network_down:
                raise SubsonicError("getSong: can't reach server", network=True)
            if params["id"] in self.gone:
                raise SubsonicError("getSong: Requested data was not found (code 70)",
                                    code=70)
            return {"song": {"id": params["id"]}}
        if endpoint == "star":
            self.stars.append(params["id"])
            return {}
        return super().call(endpoint, **params)


def flow_config():
    cfg = config()
    cfg["sync"]["playlist_tag"] = "#ipod"
    return cfg


class Base(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp()
        self.now = T0

    def run_prepare(self, server, cfg=None, on_any_player=None):
        dock_prepare.prepare(server, cfg or flow_config(), self.cache,
                             convert_fn=fake_convert, disk_usage=ROOMY, lower_fn=None,
                             clock=lambda: self.now, on_any_player=on_any_player)
        with open(os.path.join(self.cache, "manifest.json")) as f:
            return json.load(f)

    @staticmethod
    def planned(plan):
        return {t["id"] for key in ("tracks", "on_player", "skipped") for t in plan[key]}

    @staticmethod
    def playlist(plan, name):
        return next((p for p in plan["playlists"] if p["name"] == name), None)


class FlowTests(Base):
    def flow(self, ids):
        return {"flow:1": ("Trending DnB Mix", [song(i) for i in ids], "#ipod")}

    def test_a_rebuild_waits_until_the_new_list_settles(self):
        server = Server(playlists=self.flow(["a1", "a2", "a3", "a4"]))
        plan = self.run_prepare(server)
        self.assertEqual(self.playlist(plan, "Trending DnB Mix")["song_ids"],
                         ["a1", "a2", "a3", "a4"])
        # Sunday ~midnight: Aurral empties the Flow, then refills it over hours.
        server.playlists = self.flow([])
        self.now += HOUR
        plan = self.run_prepare(server)
        self.assertEqual(self.playlist(plan, "Trending DnB Mix")["song_ids"],
                         ["a1", "a2", "a3", "a4"])
        self.assertTrue({"a1", "a2", "a3", "a4"} <= self.planned(plan))   # nothing removed
        server.playlists = self.flow(["b1", "b2"])
        self.now += 2 * HOUR
        self.run_prepare(server)
        server.playlists = self.flow(["b1", "b2", "b3", "b4"])          # refill goes on
        self.now += 2 * HOUR
        plan = self.run_prepare(server)
        self.now += 11 * HOUR
        plan = self.run_prepare(server)
        self.assertEqual(self.playlist(plan, "Trending DnB Mix")["song_ids"],
                         ["a1", "a2", "a3", "a4"])
        self.assertFalse({"b1", "b2", "b3", "b4"} & self.planned(plan))  # not fetched yet
        self.now += HOUR                                                # 12 h unchanged
        plan = self.run_prepare(server)
        self.assertEqual(self.playlist(plan, "Trending DnB Mix")["song_ids"],
                         ["b1", "b2", "b3", "b4"])
        self.assertEqual(self.planned(plan), {"b1", "b2", "b3", "b4"})
        with open(os.path.join(self.cache, "flows.json")) as f:
            self.assertEqual(json.load(f), {})

    def test_a_failed_rebuild_keeps_the_old_songs_for_up_to_eight_days(self):
        # 2026-12-06: the rebuild failed; the Flows sat at 0-2 songs for a week.
        server = Server(playlists=self.flow(["a1", "a2", "a3", "a4"]))
        self.run_prepare(server)
        server.playlists = self.flow(["b1"])
        for _ in range(8):             # seen first a day in, then 7 more days
            self.now += DAY
            plan = self.run_prepare(server)
            self.assertEqual(self.playlist(plan, "Trending DnB Mix")["song_ids"],
                             ["a1", "a2", "a3", "a4"])
        self.now += DAY + HOUR          # 8 days since the change was first seen
        plan = self.run_prepare(server)
        self.assertEqual(self.playlist(plan, "Trending DnB Mix")["song_ids"], ["b1"])

    def test_a_song_something_else_wants_is_still_fetched(self):
        server = Server(songs=[song("fav")], playlists=self.flow(["a1"]))
        self.run_prepare(server)
        server.playlists = self.flow(["fav", "b1"])
        self.now += HOUR
        plan = self.run_prepare(server)
        self.assertIn("fav", self.planned(plan))         # starred: wanted anyway
        self.assertNotIn("b1", self.planned(plan))       # only the waiting Flow wants it
        self.assertEqual(self.playlist(plan, "Trending DnB Mix")["song_ids"], ["a1"])

    def test_other_playlists_change_at_once(self):
        server = Server(playlists={"p1": ("Daily", [song("a1")], "#ipod")})
        self.run_prepare(server)
        server.playlists = {"p1": ("Daily", [song("b1")], "#ipod")}
        self.now += HOUR
        plan = self.run_prepare(server)
        self.assertEqual(self.playlist(plan, "Daily")["song_ids"], ["b1"])


class MissingFavoriteTests(Base):
    def test_a_deleted_favorite_stays_and_is_listed(self):
        server = Server(songs=[song("s1"), song("s2", title="Wide Awake")])
        server.server_type = "Aurral"
        self.run_prepare(server, on_any_player={"s1", "s2"})
        server.songs = [song("s1")]
        server.gone = {"s2"}                               # deleted by a Flow rebuild
        plan = self.run_prepare(server, on_any_player={"s1", "s2"})
        self.assertIn("s2", self.planned(plan))            # kept on the iPod
        kept = next(t for t in plan["skipped"] if t["id"] == "s2")
        self.assertEqual(kept["sources"], ["missing"])
        self.assertEqual(self.playlist(plan, "Missing from Aurral")["song_ids"], ["s2"])
        plan = self.run_prepare(server, on_any_player={"s1", "s2"})   # and stays so
        self.assertEqual(self.playlist(plan, "Missing from Aurral")["song_ids"], ["s2"])

    def test_one_not_on_any_player_goes(self):
        server = Server(songs=[song("s1"), song("s2")])
        self.run_prepare(server, on_any_player={"s1"})
        server.songs, server.gone = [song("s1")], {"s2"}
        plan = self.run_prepare(server, on_any_player={"s1"})
        self.assertNotIn("s2", self.planned(plan))
        self.assertIsNone(self.playlist(plan, "Missing from Navidrome"))

    def test_without_a_record_nothing_is_kept(self):
        server = Server(songs=[song("s1"), song("s2")])
        self.run_prepare(server)
        server.songs, server.gone = [song("s1")], {"s2"}
        plan = self.run_prepare(server)
        self.assertNotIn("s2", self.planned(plan))
        self.assertEqual(server.song_lookups, [])

    def test_unstarred_but_still_on_the_server_goes(self):
        server = Server(songs=[song("s1"), song("s2")])
        self.run_prepare(server, on_any_player={"s1", "s2"})
        server.songs = [song("s1")]                         # the user unstarred it
        plan = self.run_prepare(server, on_any_player={"s1", "s2"})
        self.assertNotIn("s2", self.planned(plan))
        self.assertEqual(server.stars, [])                  # never favorited again

    def test_back_on_the_server_it_is_favorited_again(self):
        server = Server(songs=[song("s1"), song("s2")])
        self.run_prepare(server, on_any_player={"s1", "s2"})
        server.songs, server.gone = [song("s1")], {"s2"}
        self.run_prepare(server, on_any_player={"s1", "s2"})
        server.gone = set()                                 # added to the library again
        plan = self.run_prepare(server, on_any_player={"s1", "s2"})
        self.assertEqual(server.stars, ["s2"])
        self.assertIn("s2", self.planned(plan))             # stays until it's starred
        self.assertIsNone(self.playlist(plan, "Missing from Navidrome"))
        server.songs = [song("s1"), song("s2")]             # the star shows
        plan = self.run_prepare(server, on_any_player={"s1", "s2"})
        self.assertIn("s2", {t["id"] for t in plan["tracks"]})

    def test_back_under_another_id_the_new_copy_replaces_it(self):
        server = Server(songs=[song("s1"), song("s2", title="Focus & Care")])
        self.run_prepare(server, on_any_player={"s1", "s2"})
        server.songs, server.gone = [song("s1")], {"s2"}
        self.run_prepare(server, on_any_player={"s1", "s2"})
        server.songs = [song("s1"), song("s9", title="Focus & Care")]
        plan = self.run_prepare(server, on_any_player={"s1", "s2"})
        self.assertNotIn("s2", self.planned(plan))
        self.assertIn("s9", self.planned(plan))

    def test_a_network_failure_keeps_it_unlabelled(self):
        server = Server(songs=[song("s1"), song("s2")])
        self.run_prepare(server, on_any_player={"s1", "s2"})
        server.songs, server.network_down = [song("s1")], True
        plan = self.run_prepare(server, on_any_player={"s1", "s2"})
        self.assertIn("s2", self.planned(plan))
        self.assertIsNone(self.playlist(plan, "Missing from Navidrome"))

    def test_playlist_names(self):
        name = prepare_guards.missing_playlist_name
        self.assertEqual(name({"type": "Aurral"}), "Missing from Aurral")
        self.assertEqual(name({"type": "navidrome"}), "Missing from Navidrome")
        self.assertEqual(name({"type": "subsonic"}), "Missing from the server")
        self.assertEqual(name(None), "Missing from the server")


if __name__ == "__main__":
    unittest.main()
