"""songs.py の補正の決め方を確かめる。python3 -m unittest で流す。"""

import json
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import monthly_top
import server
import songs

D1, D2 = "2026-01-10T00:00:00Z", "2026-01-20T00:00:00Z"


def at(day: int) -> str:
    return f"2026-01-{day:02}T00:00:00Z"


def track(pid: str, plays=0, name="Song", album="Album", added=D1, played=None, duration=200.0, **kw) -> dict:
    return {"persistentID": pid, "name": name, "artist": "Artist", "album": album, "duration": duration,
            "dateAdded": added, "playedCount": plays, "playedDate": played} | kw


class CountPlays(unittest.TestCase):
    def check(self, obs, total, lost):
        self.assertEqual(songs.count_plays(obs), (total, lost))

    def test_only_increase(self):
        self.check([(1, D1), (3, D2)], 3, 0)

    def test_reset_keeps_count(self):
        self.check([(1, D1), (0, D1)], 1, 1)

    def test_heard_after_reset(self):
        self.check([(1, D1), (0, D1), (1, D2)], 2, 1)

    def test_heard_up_to_old_count(self):
        self.check([(2, D1), (0, D1), (1, "2026-01-15T00:00:00Z"), (2, D2)], 4, 2)

    def test_written_back(self):
        self.check([(5, D1), (0, D1), (5, D1)], 5, 0)

    def test_written_back_without_dates(self):
        self.check([(1, None), (0, None), (1, None)], 1, 0)

    def test_written_back_twice(self):
        self.check([(3, D1), (0, None), (3, D1), (0, D1), (3, D1)], 3, 0)

    def test_zero_with_date(self):
        self.check([(0, D1)], 1, 1)


class Ledger(unittest.TestCase):
    def setUp(self):
        ctx = closing(songs.connect(Path(":memory:")))
        self.db = ctx.__enter__()
        self.addCleanup(self.db.close)

    def load(self, *snaps, replaced=None):
        # 曲が減りすぎて読み込みを断られないよう、関係の無い曲で埋める
        fill = [track(f"F{i}", name=f"Fill {i}") for i in range(30)]
        for day, ts in snaps:
            songs.ingest(self.db, fill + ts, at(day), "test")
        return {r["pid"]: r for r in songs.songs(self.db, replaced or {}) if not r["pid"].startswith("F")}

    def test_replaced_song_inherits(self):
        r = self.load((1, [track("A", 4)]), (8, [track("B", 0, added=D2)]))["B"]
        self.assertEqual((r["plays"], r["rawPlays"], r["added"], r["rawAdded"], r["replaced"]), (4, 0, D1, D2, 1))

    def test_replacement_added_later(self):
        r = self.load((1, [track("A", 4)]), (5, []), (8, [track("B", 0, added=D2)]))["B"]
        self.assertEqual(r["plays"], 4)

    def test_link_survives_rename(self):
        r = self.load((1, [track("A", 4)]), (8, [track("B")]), (9, [track("B", album="Other")]))["B"]
        self.assertEqual(r["plays"], 4)

    def test_existing_duplicate_is_not_replacement(self):
        r = self.load((1, [track("A", 4), track("B", 1)]), (8, [track("B", 1)]))["B"]
        self.assertEqual((r["plays"], r["replaced"]), (1, 0))

    def test_ambiguous_is_not_linked(self):
        r = self.load((1, [track("A", 4)]), (8, [track("B"), track("C")]))
        self.assertEqual((r["B"]["replaced"], r["C"]["replaced"]), (0, 0))

    def test_recorded_chain(self):
        r = self.load((1, [track("A", 4)]), (3, [track("B", 4, name="x")]), (8, [track("C", 5, name="y")]),
                      replaced={"A": "B", "B": "C"})["C"]
        self.assertEqual((r["plays"], r["replaced"]), (5, 2))

    def test_recorded_but_old_still_exists(self):
        r = self.load((1, [track("A", 4), track("B", 4, name="x")]), replaced={"A": "B"})
        self.assertEqual((r["A"]["plays"], r["B"]["plays"], r["B"]["replaced"]), (4, 4, 0))

    def test_same_song_on_other_album(self):
        r = self.load((1, [track("A", 4), track("B", 2, album="Other", duration=201.0), track("C", 1, duration=260.0)]))
        self.assertEqual([r[p]["groupPlays"] for p in "ABC"], [6, 6, 1])

    def test_partial_read_is_rejected(self):
        self.load((1, []))
        with self.assertRaises(ValueError):
            songs.ingest(self.db, [track("A")], at(2), "test")
        with self.assertRaises(ValueError):
            songs.ingest(self.db, [track(f"F{i}") for i in range(30)], at(1), "test")

    def test_album_uses_corrected_plays(self):
        with TemporaryDirectory() as d, mock.patch.object(songs, "DB_FILE", Path(d) / "songs.sqlite"), \
                mock.patch.object(songs, "REPLACED_FILE", Path(d) / "none.json"):
            with closing(songs.connect(songs.DB_FILE)) as db:
                songs.ingest(db, [track("A", 3, played=D1), track("B", 1, name="Last", played=D1)], at(1), "test")
                songs.ingest(db, [track("A", 0), track("B", 1, name="Last", played=D1)], at(2), "test")
            # 台帳に足した後で B をもう 1 回聴いた
            now = [track("A", 0, trackNumber=1), track("B", 2, name="Last", played=D2, trackNumber=2)]
            server.correct_plays(now)
            album = server.group_albums(now, set(), set())[0]
        self.assertEqual((album["playsStarted"], album["playsFinished"], album["lastPlayed"]), (3, 2, D2))


class Same(unittest.TestCase):
    """同じ曲かどうかを手で決めたときの、組の作り方。"""

    def setUp(self):
        self.db = songs.connect(Path(":memory:"))
        self.addCleanup(self.db.close)
        songs.ingest(self.db, [
            track("A", 4), track("B", 2, album="Other"), track("C", 1, album="Third"),
            track("D", 8, name="Song (Original Mix)"), track("E", 1, name="Song", duration=230.0),
            track("X", 1, name="Intro"), track("Y", 1, name="Intro", album="Other")], at(1), "test")

    def groups(self, replaced=None) -> list[str]:
        g = {}
        for r in songs.songs(self.db, replaced or {}):
            g.setdefault(r["group"], []).append(r["pid"])
        return sorted("".join(sorted(v)) for v in g.values())

    def candidates(self) -> list[tuple[str, str]]:
        rows = songs.songs(self.db, {})
        return [tuple("".join(sorted(r["pid"] for r in g)) for g in p)
                for p in songs.candidates(rows, songs.load_verdicts(self.db, {})[1])]

    def test_auto(self):
        self.assertEqual(self.groups(), ["ABC", "D", "E", "X", "Y"])
        self.assertEqual(self.candidates(), [("ABC", "D")])

    def test_same(self):
        songs.judge(self.db, "same", ["A", "B", "C"], ["D"])
        self.assertEqual(self.groups(), ["ABCD", "E", "X", "Y"])
        self.assertEqual({r["groupPlays"] for r in songs.songs(self.db, {}) if r["pid"] in "ABCD"}, {15})
        self.assertEqual(self.candidates(), [])

    def test_different(self):
        songs.judge(self.db, "different", ["A", "B", "C"], ["D"])
        self.assertEqual((self.groups(), self.candidates()), (["ABC", "D", "E", "X", "Y"], []))

    def test_take_one_out(self):
        songs.judge(self.db, "different", ["B"], ["A", "C"])
        self.assertEqual(self.groups(), ["AC", "B", "D", "E", "X", "Y"])

    def test_change_mind(self):
        songs.judge(self.db, "different", ["B"], ["A", "C"])
        songs.judge(self.db, "same", ["B"], ["A", "C"])
        self.assertEqual(self.groups()[0], "ABC")
        songs.judge(self.db, "same", ["A", "B", "C"], ["D"])
        songs.judge(self.db, "different", ["D"], ["A", "B", "C"])
        self.assertEqual(self.groups(), ["ABC", "D", "E", "X", "Y"])

    def test_clear(self):
        songs.judge(self.db, "same", ["A"], ["D"])
        songs.judge(self.db, "clear", ["D"], ["A"])
        self.assertEqual(self.groups()[0], "ABC")

    def test_decisions(self):
        songs.judge(self.db, "different", ["A", "B", "C"], ["D"])
        songs.judge(self.db, "same", ["E"], ["A", "B"])
        got = [(same, *sorted("".join(sorted(s)) for s in sides)) for same, *sides in songs.decisions(self.db, 10)]
        self.assertEqual(got, [(True, "A", "E"), (False, "ABC", "D")])
        _, a, b = songs.decisions(self.db, 10)[1]
        songs.judge(self.db, "clear", a, b)
        self.assertEqual(self.candidates(), [("ABCE", "D")])

    def test_verdict_follows_replacement(self):
        songs.judge(self.db, "different", ["B"], ["A", "C"])
        rest = [track("A", 4), track("C", 1, album="Third")]
        songs.ingest(self.db, rest + [track("N", 0, album="Other")] + [track(f"F{i}", name=f"Fill {i}") for i in range(9)],
                     at(5), "test")
        self.assertIn("AC", self.groups())
        self.assertIn("N", self.groups())

    def test_bad_request(self):
        for args in (("same", [], ["A"]), ("same", ["A"], ["A"]), ("x", ["A"], ["B"])):
            with self.assertRaises(ValueError):
                songs.judge(self.db, *args)


class Period(unittest.TestCase):
    """月間ランキングで、期間中に聴いた回数の数え方。"""

    def run_period(self, start: dict, middle: list, end: dict, now: list) -> dict:
        with TemporaryDirectory() as d, mock.patch.object(songs, "DB_FILE", Path(d) / "songs.sqlite"), \
                mock.patch.object(monthly_top, "REPLACED_FILE", Path(d) / "none.json"), \
                mock.patch.object(monthly_top, "SNAP_DIR", Path(d)):
            for day, c in ((5, start), (25, end)):
                (Path(d) / f"2026-01-{day:02}.json").write_text(json.dumps(
                    {"takenAt": f"2026-01-{day:02}T12:00:00", "source": "Music.app", "counts": c}))
            fill = [track(f"F{i}", name=f"Fill {i}") for i in range(30)]
            with closing(songs.connect(songs.DB_FILE)) as db:
                for day, ts in [*middle, (28, now)]:
                    songs.ingest(db, fill + ts, at(day), "test")
            plays = monthly_top.period_plays(date(2026, 1, 5), date(2026, 1, 25), {"tracks": now})
        return {pid: n for pid, (n, _) in plays.items()}

    def test_lost_plays_are_counted(self):
        r = self.run_period({"A": 2}, [(1, [track("A", 2)]), (10, [track("A", 5)]), (15, [track("A", 0)])],
                            {"A": 1}, [track("A", 1, played=D2)])
        self.assertEqual(r, {"A": 4})

    def test_replaced_song_counts_only_new_plays(self):
        r = self.run_period({"A": 4}, [(1, [track("A", 4)]), (10, [track("B", 0)])],
                            {"B": 1}, [track("B", 1, played=D2)])
        self.assertEqual(r, {"B": 1})

    def test_old_plays_found_later_are_not_counted(self):
        r = self.run_period({"A": 0}, [(1, [track("A", 0)])], {"A": 0},
                            [track("A", 0, played="2008-01-01T00:00:00Z")])
        self.assertEqual(r, {})

    def test_loss_before_period_is_not_counted(self):
        r = self.run_period({"A": 0}, [(1, [track("A", 3)]), (3, [track("A", 0)])], {"A": 2},
                            [track("A", 2, played=D2)])
        self.assertEqual(r, {"A": 2})


if __name__ == "__main__":
    unittest.main()
