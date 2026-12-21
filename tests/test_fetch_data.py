import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.fetch_data import DataValidationError, adapt_result, adapt_schedule, adapt_standings, build, publish, utc_timestamp


def schedule_payload():
    return {"data": {"year": 2026, "events": [{
        "round": {"id": "round_1", "number": 1, "name": "Australian Grand Prix", "is_cancelled": False},
        "circuit": {"id": "circuit_1", "name": "Albert Park", "locality": "Melbourne",
                    "country": "Australia", "country_code": "AUS"},
        "schedule": [
            {"code": "FP1", "title": "Practice 1", "timestamp": "2026-03-06T01:30:00Z",
             "local_timestamp": "2026-03-06 12:30:00+11:00", "timezone": "Australia/Melbourne",
             "sessions": [{"is_cancelled": False}]},
            {"code": "SQ", "title": "Sprint Qualifying", "timestamp": "2026-03-06T05:30:00+00:00",
             "sessions": [{"is_cancelled": False}]},
            {"code": "SR", "title": "Sprint Race", "timestamp": "2026-03-07T04:00:00Z",
             "sessions": [{"is_cancelled": False}]},
            {"code": "R", "title": "Race", "timestamp": "2026-03-08T04:00:00Z",
             "sessions": [{"is_cancelled": False}]},
        ],
    }]}}


class AdapterTests(unittest.TestCase):
    def test_schedule_maps_every_weekend_session_and_utc(self):
        event = adapt_schedule(schedule_payload(), 2026)[0]
        self.assertEqual(["FP1", "SQ", "SPRINT", "R"], [item["type"] for item in event["sessions"]])
        self.assertTrue(all(item["startTimeUtc"].endswith("Z") for item in event["sessions"]))
        self.assertEqual("2026-03-06 12:30:00+11:00", event["sessions"][0]["startTimeTrack"])
        self.assertEqual("Australia/Melbourne", event["sessions"][0]["trackTimeZone"])
        self.assertEqual("events/01-australian-grand-prix.json", event["resultsPath"])

    def test_result_does_not_leak_upstream_shape(self):
        payload = {"data": {"code": "R", "title": "Race", "timestamp": "2026-03-08T04:00:00Z", "results": [{
            "position": 1, "position_text": "1", "driver": {"id": "d1", "abbreviation": "AAA",
            "given_name": "A", "family_name": "Driver"}, "team": {"id": "t1", "name": "Team"},
            "points": 25, "components": {"GRID": {"position": 2}},
        }]}}
        result = adapt_result(payload)
        self.assertEqual("Driver", result["results"][0]["driver"]["familyName"])
        self.assertNotIn("given_name", json.dumps(result))

    def test_naive_timestamp_is_rejected(self):
        with self.assertRaises(DataValidationError):
            utc_timestamp("2026-03-08T04:00:00")

    def test_driver_standings_maps_all_entries(self):
        raw = {"position": "1", "points": "25", "wins": "1", "Driver": {
            "driverId": "driver", "code": "DRV", "givenName": "Test", "familyName": "Driver"
        }, "Constructors": [{"constructorId": "team"}]}
        payload = {"MRData": {"StandingsTable": {"StandingsLists": [{"DriverStandings": [raw, raw]}]}}}
        self.assertEqual(2, len(adapt_standings(payload, "drivers")))

    def test_season_without_a_standings_table_is_empty_only_before_its_first_race(self):
        payload = {"MRData": {"StandingsTable": {"StandingsLists": []}}}
        self.assertEqual([], adapt_standings(payload, "drivers", allow_empty=True))
        with self.assertRaises(DataValidationError):
            adapt_standings(payload, "drivers")

    def test_opening_weekend_publishes_practice_before_any_standings_exist(self):
        class Client:
            def get(self, url):
                if "/schedules/" in url:
                    return schedule_payload()
                if "/results/" in url:
                    code = url.rstrip("/").rsplit("/", 1)[1]
                    if code != "FP1":
                        raise RuntimeError("HTTP Error 404: Not Found")
                    return {"data": {"code": "FP1", "title": "Practice 1", "timestamp": "2026-03-06T01:30:00Z",
                                     "results": [{"position": 1, "driver": {"id": "driver"}, "team": {"name": "Team"}}]}}
                return {"MRData": {"StandingsTable": {"StandingsLists": []}}}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("scripts.fetch_data.official_f1_portraits", return_value={}):
                build(Client(), root, 2026)
            season = root / "f1" / "2026"
            self.assertEqual([], json.loads((season / "standings_drivers.json").read_text())["data"])
            event = json.loads((season / "events" / "01-australian-grand-prix.json").read_text())
            self.assertEqual(["FP1"], [session["type"] for session in event["data"]["sessions"]])

            race = season / "events" / "01-australian-grand-prix.json"
            race.write_text(json.dumps({"data": {"eventId": "round_1", "sessions": [
                {"type": "R", "results": [{"position": 1}], "classificationStatus": "official"},
            ]}}), encoding="utf-8")
            with patch("scripts.fetch_data.official_f1_portraits", return_value={}), \
                    self.assertRaises(DataValidationError):
                build(Client(), root, 2026)

    def test_failed_build_preserves_previous_data(self):
        class FailingClient:
            def get(self, _url):
                raise RuntimeError("offline")
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "data"
            data.mkdir()
            (data / "manifest.json").write_text('{"old": true}', encoding="utf-8")
            with self.assertRaises(RuntimeError):
                publish(FailingClient(), data, 2026)
            self.assertEqual('{"old": true}', (data / "manifest.json").read_text(encoding="utf-8"))

    def test_staging_keeps_published_sessions_available_to_the_builder(self):
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "data"
            event = data / "f1" / "2026" / "events" / "race.json"
            event.parent.mkdir(parents=True)
            event.write_text('{"verified": true}', encoding="utf-8")

            def verify_existing(_client, staged, _year):
                self.assertEqual(json.loads((staged / "f1" / "2026" / "events" / "race.json").read_text()), {"verified": True})

            with patch("scripts.fetch_data.build", side_effect=verify_existing):
                publish(object(), data, 2026)
            self.assertTrue(json.loads(event.read_text())["verified"])

    def test_empty_historical_session_is_retried_and_filled(self):
        class Client:
            def __init__(self):
                self.requested = []

            def get(self, url):
                self.requested.append(url)
                if "/schedules/" in url:
                    return schedule_payload()
                if "/results/" in url:
                    code = url.rstrip("/").rsplit("/", 1)[1]
                    return {"data": {"code": code, "title": code, "timestamp": "2026-03-06T01:30:00Z",
                                     "results": [{"position": 1, "driver": {"id": "driver"}, "team": {"name": "Team"}}]}}
                key = "DriverStandings" if "driverstandings" in url else "ConstructorStandings"
                return {"MRData": {"StandingsTable": {"StandingsLists": [{key: []}]}}}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            event = root / "f1" / "2026" / "events" / "01-australian-grand-prix.json"
            event.parent.mkdir(parents=True)
            event.write_text(json.dumps({"data": {"eventId": "round_1", "sessions": [
                {"type": "FP1", "results": []},
            ]}}), encoding="utf-8")
            client = Client()
            with patch("scripts.fetch_data.official_f1_portraits", return_value={}):
                build(client, root, 2026)
            fp1 = next(s for s in json.loads(event.read_text())["data"]["sessions"] if s["type"] == "FP1")
            self.assertEqual(len(fp1["results"]), 1)
            self.assertTrue(any(url.endswith("/FP1/") for url in client.requested))


if __name__ == "__main__":
    unittest.main()
