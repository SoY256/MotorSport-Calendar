import json
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fetch_f1_official_results  # noqa: E402
import update_all_data  # noqa: E402
from standings_progress import PENDING, mark_pending_standings, progress, standings_behind  # noqa: E402

NOW = datetime(2026, 10, 25, 22, 10, tzinfo=timezone.utc)


def write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def season(root: Path, standings_points: float, race_start: datetime) -> Path:
    folder = root / "f1" / "2026"
    write(folder / "calendar.json", {"data": [{
        "resultsPath": "events/18.json",
        "sessions": [{"type": "R", "startTimeUtc": race_start.isoformat(), "durationMinutes": 120}],
    }]})
    write(folder / "events" / "18.json", {"data": {"sessions": [{
        "type": "R", "source": {"name": "formula1-official"},
        "results": [
            {"position": 1, "points": 25, "driver": {"code": "ANT"}, "team": {"name": "Mercedes"}},
            {"position": 2, "points": 18, "driver": {"code": "RUS"}, "team": {"name": "Mercedes"}},
        ],
    }]}})
    write(folder / "standings_drivers.json", {"data": [{"code": "ANT", "points": standings_points, "wins": 0}]})
    return folder


class StandingsProgressTests(unittest.TestCase):
    def test_progress_is_points_then_wins(self):
        self.assertGreater(progress({"data": [{"points": 365, "wins": 8}]}), progress({"data": [{"points": 340, "wins": 9}]}))
        self.assertGreater(progress({"data": [{"points": 365, "wins": 9}]}), progress({"data": [{"points": 365, "wins": 8}]}))

    def test_standings_behind_a_race_classified_today(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = season(Path(directory), 0, NOW - timedelta(hours=2))
            self.assertTrue(standings_behind(folder, NOW))
            write(folder / "standings_drivers.json", {"data": [{"points": 25}, {"points": 18}]})
            self.assertFalse(standings_behind(folder, NOW))

    def test_an_old_mismatch_does_not_keep_watchers_alive(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = season(Path(directory), 0, NOW - timedelta(days=3))
            self.assertFalse(standings_behind(folder, NOW))

    def test_wins_are_counted_from_official_race_results(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = season(Path(directory), 0, NOW)
            drivers, teams = fetch_f1_official_results.race_wins(folder)
            self.assertEqual((drivers["ANT"], drivers["RUS"], teams["mercedes"]), (1, 0, 1))


class KeepPublishedStandingsTests(unittest.TestCase):
    def run_guard(self, published_points, staged_points, written):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target, staged = root / "data", root / "staged"
            write(target / "f1" / "2026" / "standings_drivers.json",
                  {"lastSuccessfulUpdate": written.isoformat(), "data": [{"points": published_points}]})
            write(staged / "f1" / "2026" / "standings_drivers.json",
                  {"lastSuccessfulUpdate": NOW.isoformat(), "data": [{"points": staged_points}]})
            update_all_data.keep_published_standings(staged, target, NOW)
            return json.loads((staged / "f1" / "2026" / "standings_drivers.json").read_text())["data"][0]["points"]

    def test_lagging_source_does_not_undo_fresh_standings(self):
        self.assertEqual(self.run_guard(365, 340, NOW - timedelta(minutes=3)), 365)

    def test_progress_is_published(self):
        self.assertEqual(self.run_guard(340, 365, NOW - timedelta(minutes=3)), 365)

    def test_a_later_correction_is_published(self):
        self.assertEqual(self.run_guard(365, 340, NOW - timedelta(hours=13)), 340)

    def test_targeted_refresh_preserves_published_index_freshness_and_new_seasons(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundled = root / "assets" / "data"
            target = root / "data"
            old = {"lastSuccessfulUpdate": "2026-10-01T00:00:00Z", "availableSeries": [
                {"id": "gtwc-america", "publishedSeasons": [2026]},
            ]}
            published = {"lastSuccessfulUpdate": "2026-11-22T16:50:00Z", "availableSeries": [
                {"id": "gtwc-america", "publishedSeasons": [2026, 2027]},
            ]}
            for name in ("manifest.json", "series.json"):
                write(bundled / name, old)
                write(target / name, published)
            for base in (bundled, target):
                season = base / "imsa" / "2026"
                write(season / "calendar.json", {"data": []})
                write(season / "standings_drivers.json", {"data": [{"points": 100}]})
            with unittest.mock.patch.object(update_all_data, "ROOT", root), \
                    unittest.mock.patch.object(update_all_data, "run"), \
                    unittest.mock.patch.object(update_all_data, "validate"):
                self.assertEqual(update_all_data.main(["--series", "imsa"]), 0)
            for name in ("manifest.json", "series.json"):
                self.assertEqual(json.loads((target / name).read_text()), published)


def wec_season(root: Path, standings_points: float, race_results: bool) -> Path:
    """A series whose race results carry no points (WEC, IMSA, GT)."""
    folder = root / "wec" / "2026"
    write(folder / "calendar.json", {"data": [{
        "id": "wec-2026-08", "resultsPath": "events/wec-2026-08.json",
        "sessions": [{"type": "R", "startTimeUtc": (NOW - timedelta(hours=1)).isoformat(), "durationMinutes": 360}],
    }]})
    results = [{"position": 1, "points": None}] if race_results else []
    write(folder / "events" / "wec-2026-08.json",
          {"data": {"eventId": "wec-2026-08", "sessions": [{"type": "R", "results": results}]}})
    write(folder / "standings_drivers.json", {"data": [{"points": standings_points, "wins": 0}]})
    return folder


class PendingStandingsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.published = wec_season(self.root / "data", 150, race_results=False)

    def test_new_race_without_new_standings_is_pending_for_any_series(self):
        staged = wec_season(self.root / "staged", 150, race_results=True)
        mark_pending_standings(staged, self.published, NOW)
        marker = json.loads((staged / PENDING).read_text())
        self.assertEqual((marker["races"], marker["pointsBefore"]), (["wec-2026-08/R"], 150))
        self.assertTrue(standings_behind(staged, NOW))
        self.assertTrue(standings_behind(staged, NOW + timedelta(hours=11)))
        self.assertFalse(standings_behind(staged, NOW + timedelta(hours=13)))

    def test_marker_is_kept_until_the_standings_move(self):
        staged = wec_season(self.root / "staged", 150, race_results=True)
        mark_pending_standings(staged, self.published, NOW)
        # The next run publishes the marker; standings are still unchanged.
        published = wec_season(self.root / "next-published", 150, race_results=True)
        (published / PENDING).write_text((staged / PENDING).read_text())
        rerun = wec_season(self.root / "rerun", 150, race_results=True)
        mark_pending_standings(rerun, published, NOW + timedelta(minutes=5))
        self.assertTrue((rerun / PENDING).is_file())
        # The standings source catches up: the marker goes away.
        updated = wec_season(self.root / "updated", 188, race_results=True)
        (updated / PENDING).write_text((staged / PENDING).read_text())
        self.assertFalse(standings_behind(updated, NOW + timedelta(minutes=10)))
        mark_pending_standings(updated, published, NOW + timedelta(minutes=10))
        self.assertFalse((updated / PENDING).exists())

    def test_results_and_standings_together_are_not_pending(self):
        staged = wec_season(self.root / "staged", 188, race_results=True)
        mark_pending_standings(staged, self.published, NOW)
        self.assertFalse((staged / PENDING).exists())
        self.assertFalse(standings_behind(staged, NOW))

    def test_watcher_keeps_polling_a_pending_series(self):
        import watch_live_results
        staged = wec_season(self.root / "staged", 150, race_results=True)
        mark_pending_standings(staged, self.published, NOW)
        with unittest.mock.patch.object(watch_live_results, "DATA", self.root / "staged"):
            labels = [label for _due, label in watch_live_results.missing_sessions(NOW)]
        self.assertIn("wec/2026/standings", labels)


class OpeningWeekendValidationTests(unittest.TestCase):
    FP1_END = datetime(2027, 3, 5, 2, 30, tzinfo=timezone.utc)
    RACE_END = datetime(2027, 3, 7, 6, 0, tzinfo=timezone.utc)

    def opening_round(self, root: Path, race_classified: bool) -> None:
        folder = root / "f1" / "2027"
        write(folder / "calendar.json", {"schemaVersion": 1, "data": [{
            "id": "f1-2027-1", "resultsPath": "events/01.json", "sessions": [
                {"type": "FP1", "startTimeUtc": "2027-03-05T01:30:00Z", "durationMinutes": 60},
                {"type": "R", "startTimeUtc": "2027-03-07T04:00:00Z", "durationMinutes": 120},
            ],
        }]})
        sessions = [{"type": "FP1", "results": [{"position": 1}]}]
        if race_classified:
            sessions.append({"type": "R", "results": [{"position": 1, "points": 25}]})
        write(folder / "events" / "01.json", {"data": {"eventId": "f1-2027-1", "sessions": sessions}})
        for name in ("standings_drivers.json", "standings_teams.json"):
            write(folder / name, {"schemaVersion": 1, "data": []})

    def test_a_new_season_publishes_results_before_its_first_standings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.opening_round(root, race_classified=False)
            update_all_data.validate_season(root, "f1", 2027, self.FP1_END + timedelta(days=4))
            self.opening_round(root, race_classified=True)
            update_all_data.validate_season(root, "f1", 2027, self.RACE_END + timedelta(hours=1))
            with self.assertRaisesRegex(RuntimeError, "Empty f1/2027/standings_drivers.json"):
                update_all_data.validate_season(root, "f1", 2027, self.RACE_END + timedelta(hours=49))


if __name__ == "__main__":
    unittest.main()
