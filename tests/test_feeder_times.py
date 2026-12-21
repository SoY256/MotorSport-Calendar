import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_feeder_data  # noqa: E402
from fetch_feeder_data import time_tbc, utc  # noqa: E402


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"data": data}), encoding="utf-8")


def round_page(name, circuit, start, end, test_event=False):
    """A round page as ``page()`` returns it (React payload already unescaped)."""
    record = {"meetingSessions": [], "season": 2027, "meetingName": name, "meetingStartDate": start,
              "meetingEndDate": end, "circuitOfficialName": circuit, "meetingLocation": "Official town",
              "meetingCountryName": "Official country", "meetingCountryCode": "XXX", "isTestEvent": test_event}
    return '<script>{"key":{"public":"k"}}' + json.dumps(record, separators=(",", ":")) + "</script>"


class FeederSeasonTests(unittest.TestCase):
    HUB = ('<title>F2 Calendar 2027</title><a href="/en/racing/2027/sakhir">Sakhir</a>'
           '<a href="/en/racing/2027/melbourne">Melbourne</a><a href="/en/racing/2027/melbourne">again</a>'
           '<a href="/en/racing/2027/pre-season-test">Test</a><a href="/en/racing/2026/monza">2026</a>')
    PAGES = {
        "https://www.fiaformula2.com/en/racing/2027/melbourne": round_page(
            "Australian Grand Prix", "Albert Park Circuit", "2027-03-12", "2027-03-14"),
        "https://www.fiaformula2.com/en/racing/2027/sakhir": round_page(
            "Bahrain Grand Prix", "Bahrain International Circuit", "2027-04-16", "2027-04-18"),
        "https://www.fiaformula2.com/en/racing/2027/pre-season-test": round_page(
            "Pre-Season Testing", "Bahrain International Circuit", "2027-02-20", "2027-02-22", test_event=True),
    }

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # Our F2 name for Albert Park, as the app's circuit maps and lap records know it.
        write(self.root / "f2" / "2026" / "calendar.json", [{"name": "Australian Grand Prix", "circuit": {
            "id": "albert-park-grand-prix-circuit", "name": "Albert Park Grand Prix Circuit",
            "locality": "Melbourne", "country": "Australia", "countryCode": "AUS", "lapRecord": "1:28.695 • X (2026)"}}])
        write(self.root / "f1" / "2027" / "calendar.json", [
            {"name": "Australian Grand Prix", "circuit": {
                "id": "circuit_a", "name": "Albert Park Grand Prix Circuit", "locality": "Melbourne",
                "country": "Australia", "countryCode": "AUS"}, "sessions": [{"startTimeUtc": "2027-03-14T04:00:00Z"}]},
            {"name": "Bahrain Grand Prix", "circuit": {
                "id": "circuit_b", "name": "Bahrain International Circuit", "locality": "Sakhir",
                "country": "Bahrain", "countryCode": "BHR"}, "sessions": [{"startTimeUtc": "2027-04-18T15:00:00Z"}]},
        ])

    def build_next_season(self):
        def page(url):
            if url not in self.PAGES:
                raise AssertionError(f"unexpected request {url}")
            return self.PAGES[url]

        with patch.object(fetch_feeder_data, "OUT", self.root), \
                patch.object(fetch_feeder_data, "NOW", datetime(2026, 12, 21, tzinfo=timezone.utc)), \
                patch.object(fetch_feeder_data, "page", side_effect=page):
            fetch_feeder_data.build("f2", 2027, self.HUB)
        season = self.root / "f2" / "2027"
        return season, json.loads((season / "calendar.json").read_text(encoding="utf-8"))["data"]

    def test_a_published_season_is_built_from_its_race_hub_with_our_venue_names(self):
        season, events = self.build_next_season()
        self.assertEqual([(event["round"], event["id"], event["name"]) for event in events],
                         [(1, "f2-2027-1", "Australian Grand Prix"), (2, "f2-2027-2", "Bahrain Grand Prix")])
        # A known circuit keeps our identity, a new one takes the F1 weekend's.
        self.assertEqual(events[0]["circuit"], {
            "id": "albert-park-grand-prix-circuit", "name": "Albert Park Grand Prix Circuit",
            "locality": "Melbourne", "country": "Australia", "countryCode": "AUS"})
        self.assertEqual(events[1]["circuit"], {
            "id": "bahrain-international-circuit", "name": "Bahrain International Circuit",
            "locality": "Sakhir", "country": "Bahrain", "countryCode": "BHR"})
        self.assertEqual(events[1]["sessions"], [{"type": "R", "name": "Feature Race",
                                                  "startTimeUtc": "2027-04-18T12:00:00Z",
                                                  "cancelled": False, "timeTbc": True}])
        for name in ("standings_drivers.json", "standings_teams.json"):
            self.assertEqual(json.loads((season / name).read_text(encoding="utf-8"))["data"], [])
        result = json.loads((season / events[0]["resultsPath"]).read_text(encoding="utf-8"))
        self.assertEqual(result["data"], {"eventId": "f2-2027-1", "sessions": []})

    def test_a_round_without_an_f1_weekend_uses_the_official_record(self):
        (self.root / "f1" / "2027" / "calendar.json").unlink()
        _season, events = self.build_next_season()
        self.assertEqual(events[0]["circuit"]["name"], "Albert Park Circuit")
        self.assertEqual(events[0]["circuit"]["countryCode"], "XXX")

    def test_race_hub_of_another_season_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "does not show the 2028 calendar"):
            fetch_feeder_data.round_slugs(self.HUB, 2028)
        self.assertEqual(fetch_feeder_data.round_slugs(self.HUB, 2027), ["sakhir", "melbourne", "pre-season-test"])

    def test_an_unpublished_next_season_never_blocks_the_running_one(self):
        built = []

        def read(url, *_args, **_kwargs):
            raise RuntimeError(f"Failed to fetch {url} after 1 attempts: HTTP Error 500")

        with patch.object(fetch_feeder_data, "OUT", self.root), \
                patch.object(fetch_feeder_data, "page", return_value="hub"), \
                patch.object(fetch_feeder_data, "read", side_effect=read), \
                patch.object(fetch_feeder_data, "build", side_effect=lambda *args: built.append(args[:2])):
            fetch_feeder_data.main()
        self.assertEqual(built, [("f2", 2026), ("f3", fetch_feeder_data.NOW.year)])


class FeederTimeTests(unittest.TestCase):
    def test_unpublished_midnight_placeholder_keeps_the_local_day(self):
        session = {"startTime": "2026-12-06T00:00:00", "gmtOffset": "+04:00"}
        self.assertTrue(time_tbc(session))
        self.assertEqual(utc(session, "2026-12-06"), "2026-12-06T08:00:00Z")

    def test_published_time_is_converted_exactly(self):
        session = {"startTime": "2026-11-29T12:00:00", "gmtOffset": "+03:00"}
        self.assertFalse(time_tbc(session))
        self.assertEqual(utc(session, "2026-11-29"), "2026-11-29T09:00:00Z")


if __name__ == "__main__":
    unittest.main()
