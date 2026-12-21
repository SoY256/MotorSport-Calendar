import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fetch_next_season as next_season
import fetch_imsa_results as imsa_results
import fetch_indycar_results as indycar_results
from test_check_schedules import indy_card, indy_page


class ImsaNextSeasonTests(unittest.TestCase):
    def setUp(self):
        rounds = [
            ("Daytona International Speedway", "January 31", "24 HRS"),
            ("Sebring International Raceway", "March 20", "12 HRS"),
            ("Long Beach Street Circuit", "April 17", "1 HR 40 MIN"),
            ("WeatherTech Raceway Laguna Seca", "May 2", "2 HR 40 MIN"),
            ("Detroit Street Circuit", "June 5", "1 HR 40 MIN"),
            ("Watkins Glen International", "June 27", "6 HRS"),
            ("Canadian Tire Motorsport Park", "July 11", "2 HR 40 MIN"),
            ("Road America", "August 8", "6 HRS"),
            ("Virginia International Raceway", "August 22", "2 HR 40 MIN"),
            ("Indianapolis Motor Speedway", "September 19", "2 HR 40 MIN"),
            ("Michelin Raceway Road Atlanta", "October 9", "10 HRS"),
        ]
        self.previous = []
        self.cards = []
        for index, (venue, day, duration) in enumerate(rounds, start=1):
            self.previous.append({
                "name": f"Race {index}",
                "circuit": {"id": f"circuit-{index}", "name": venue, "locality": "City",
                            "country": "Country", "countryCode": "USA"},
            })
            self.cards.append(
                f'<article><h3>Race {index}</h3><p><svg><use href="#location"></use></svg>{venue}, City, FL</p>'
                f'<span><svg><use href="#imsa-time-rush"></use></svg>{duration}</span>'
                f'<p aria-label="{day}, 2027 through {day}, 2027"></p>'
                f'<a href="/events/2027-race-{index}?tab=schedule&amp;series=weathertech">Schedule</a></article>'
            )

    def page(self, cards=None):
        return (
            '<title>2027 Schedule</title><input value="weathertech" data-series-index="0">'
            '<ul data-series-index="0">'
            + "".join(self.cards if cards is None else cards)
            + '</ul><ul data-series-index="1"><article><h3>Pilot Challenge</h3></article></ul>'
        )

    def build(self, html=None):
        def read_schedule(url, headers, **_):
            if url != "https://www.imsa.com/2027/schedule" or "text/html" not in headers.get("Accept", ""):
                raise RuntimeError("HTTP Error 403: Forbidden")
            return (self.page() if html is None else html).encode("utf-8")

        with patch("check_schedules.read", side_effect=read_schedule), \
                patch.object(next_season, "read", side_effect=read_schedule):
            return next_season.imsa_calendar(2027, self.previous)

    def test_reads_all_weathertech_rounds_with_official_durations_and_unconfirmed_times(self):
        events = self.build()
        self.assertEqual(len(events), 11)
        self.assertEqual([event["sessions"][0]["durationMinutes"] for event in events],
                         [1440, 720, 100, 160, 100, 360, 160, 360, 160, 160, 600])
        self.assertEqual(events[0]["sessions"][0]["startTimeUtc"], "2027-01-30T12:00:00Z")
        self.assertEqual(events[-1]["sessions"][0]["startTimeUtc"], "2027-10-09T12:00:00Z")
        self.assertTrue(all(event["sessions"][0]["timeTbc"] for event in events))
        self.assertEqual(events[0]["circuit"], self.previous[0]["circuit"])
        self.assertEqual(events[0]["url"], "https://www.imsa.com/events/2027-race-1")

    def test_incomplete_page_cannot_replace_the_calendar(self):
        with self.assertRaisesRegex(next_season.ParseError, "incomplete WeatherTech calendar"):
            self.build(self.page(self.cards[:3]))

    def test_unknown_venue_is_an_error_not_a_partially_published_calendar(self):
        self.previous = []
        with self.assertRaisesRegex(next_season.ParseError, "unknown venue"):
            self.build()

    def test_missing_duration_is_not_replaced_with_a_guessed_value(self):
        with self.assertRaisesRegex(next_season.ParseError, "missing race duration"):
            self.build(self.page().replace('href="#imsa-time-rush"', 'href="#unknown"', 1))

    def test_publish_includes_source_and_empty_future_results_and_standings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            next_season.publish("imsa", 2027, self.build(), root)
            folder = root / "imsa" / "2027"
            calendar = json.loads((folder / "calendar.json").read_text(encoding="utf-8"))
            self.assertEqual(calendar["source"]["url"], "https://www.imsa.com/2027/schedule")
            self.assertEqual(len(calendar["data"]), 11)
            for event in calendar["data"]:
                result = json.loads((folder / event["resultsPath"]).read_text(encoding="utf-8"))
                self.assertEqual(result["data"], {"eventId": event["id"], "sessions": []})
            for name in ("standings_drivers.json", "standings_teams.json"):
                self.assertEqual(json.loads((folder / name).read_text(encoding="utf-8"))["data"], [])


class ImsaResultSeasonTests(unittest.TestCase):
    def test_timing_season_is_not_fixed_to_2026(self):
        for year in (2026, 2027):
            with self.subTest(year=year), patch.object(imsa_results, "SEASON", year), \
                    patch.object(imsa_results, "fetch", return_value=b'<option value="01_Daytona">Daytona</option>') as fetch:
                self.assertEqual(imsa_results.completed_event_codes(), ["01_Daytona"])
                fetch.assert_called_once_with(f"{imsa_results.BASE}?season={year - 2000}_{year}")

    def test_race_lookup_uses_the_same_selected_season(self):
        with patch.object(imsa_results, "SEASON", 2027), \
                patch.object(imsa_results, "fetch", return_value=b"no race published yet") as fetch:
            with self.assertRaises(RuntimeError):
                imsa_results.result_url("01_Daytona")
            fetch.assert_called_once_with(f"{imsa_results.BASE}?season=27_2027&evvent=01_Daytona")


class IndyNextSeasonTests(unittest.TestCase):
    PREVIOUS = [
        ("Long Beach", "long-beach-street-circuit", "Long Beach Street Circuit", "Long Beach"),
        ("IMS Road", "indianapolis-motor-speedway-road-course", "Indianapolis Motor Speedway Road Course",
         "Indianapolis"),
        ("Indianapolis 500", "indianapolis-motor-speedway", "Indianapolis Motor Speedway", "Indianapolis"),
        ("Detroit", "detroit-street-circuit", "Detroit Street Circuit", "Detroit"),
        ("Milwaukee 1", "milwaukee-mile", "Milwaukee Mile", "West Allis"),
        ("Milwaukee 2", "milwaukee-mile", "Milwaukee Mile", "West Allis"),
    ]
    CARDS = [
        ("/Schedule/2027/Long-Beach", "Apr 18", "5:30 PM ET", "Acura Grand Prix of Long Beach", "Streets of Long Beach",
         "Long Beach, California"),
        ("/Schedule/2027/Kansas", "May 8", "TBD", "Kansas Speedway", "Kansas Speedway", "Kansas City, Kansas"),
        ("/Schedule/2027/Indianapolis", "May 15", "2:00 PM ET", "Sonsio Grand Prix", "IMS Road Course",
         "Indianapolis, Indiana"),
        ("/Schedule/2027/Indianapolis-500", "May 30", "10:00 AM ET", "111th Running of the Indianapolis 500",
         "Indianapolis Motor Speedway", "Indianapolis, Indiana"),
        ("/Schedule/2027/Detroit", "Jun 6", "12:30 PM ET", "Chevrolet Detroit Grand Prix", "Streets of Detroit",
         "Detroit, Michigan"),
        ("/Schedule/2027/Barcelona", "Jul 18", "11:00 AM ET", "Circuit de Barcelona-Catalunya",
         "Circuit de Barcelona-Catalunya", "Barcelona, Spain"),
        ("/Schedule/2027/Milwaukee-Race1", "Aug 28", "3:30 PM ET", "Snap-on INDYCAR Weekend Race 1", "Milwaukee Mile",
         "West Allis, Wisconsin"),
        ("/Schedule/2027/Milwaukee-Race2", "Aug 29", "1:00 PM ET", "Snap-on INDYCAR Weekend Race 2", "Milwaukee Mile",
         "West Allis, Wisconsin"),
        ("/Schedule/2027/Indianapolis-Streets", "Sep 12", "1:00 PM ET", "Grand Prix of Indianapolis",
         "Streets of Indianapolis", "Indianapolis, Indiana"),
    ]

    def previous(self):
        return [{"name": name, "circuit": {"id": circuit_id, "name": circuit, "locality": city,
                                           "country": "United States", "countryCode": "USA"}}
                for name, circuit_id, circuit, city in self.PREVIOUS]

    def build(self, cards=None):
        page = indy_page(2027, [indy_card(*card) for card in (self.CARDS if cards is None else cards)])
        with patch.object(next_season, "fetch_page", return_value=page) as fetch:
            events = next_season.BUILDERS["indycar"](2027, self.previous())
        fetch.assert_called_once_with("https://www.indycar.com/Schedule?year=2027")
        return events

    def test_official_schedule_keeps_our_venue_names_and_names_new_venues(self):
        events = self.build()
        self.assertEqual(
            [(event["name"], event["circuit"]["id"], event["sessions"][0]["startTimeUtc"]) for event in events],
            [("Long Beach", "long-beach-street-circuit", "2027-04-18T21:30:00Z"),
             ("Kansas", "kansas-speedway", "2027-05-08T16:00:00Z"),
             ("IMS Road", "indianapolis-motor-speedway-road-course", "2027-05-15T18:00:00Z"),
             ("Indianapolis 500", "indianapolis-motor-speedway", "2027-05-30T14:00:00Z"),
             ("Detroit", "detroit-street-circuit", "2027-06-06T16:30:00Z"),
             ("Barcelona", "circuit-de-barcelona-catalunya", "2027-07-18T15:00:00Z"),
             ("Milwaukee Race 1", "milwaukee-mile", "2027-08-28T19:30:00Z"),
             ("Milwaukee Race 2", "milwaukee-mile", "2027-08-29T17:00:00Z"),
             # Another venue in a known city is not mistaken for one we know.
             ("Indianapolis Streets", "streets-of-indianapolis", "2027-09-12T17:00:00Z")],
        )
        kansas, barcelona = events[1], events[5]
        self.assertEqual(kansas["circuit"], {"id": "kansas-speedway", "name": "Kansas Speedway",
                                             "locality": "Kansas City", "country": "United States",
                                             "countryCode": "USA"})
        self.assertTrue(kansas["sessions"][0]["timeTbc"])
        self.assertNotIn("timeTbc", events[0]["sessions"][0])
        self.assertEqual((barcelona["circuit"]["country"], barcelona["circuit"]["countryCode"]), ("Spain", "ESP"))
        self.assertEqual(kansas["url"], "https://www.indycar.com/Schedule/2027/Kansas")

    def test_unannounced_or_partial_schedule_is_not_published(self):
        self.assertEqual(self.build(self.CARDS[:7]), [])
        with patch.object(next_season, "fetch_page", return_value=indy_page(2026, [indy_card(*self.CARDS[0])])):
            self.assertEqual(next_season.BUILDERS["indynxt"](2027, []), [])

    def test_venue_in_an_unknown_country_fails_instead_of_guessing(self):
        cards = self.CARDS[:8] + [("/Schedule/2027/Atlantis", "Oct 3", "1:00 PM ET", "Atlantis", "Atlantis Ring",
                                    "Poseidonia, Atlantis")]
        with self.assertRaisesRegex(next_season.ParseError, "unknown country 'Atlantis'"):
            self.build(cards)


class IndyResultSeasonTests(unittest.TestCase):
    def test_a_started_season_without_official_results_writes_empty_standings(self):
        def get(url):
            if "SeasonDropDown" in url:
                return [{"Year": "2026", "Events": [{"EventName": "Old"}]}]
            self.assertIn("year=2027", url)
            return {"DriverList": []}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for season, start in ((2026, "2026-03-01T17:00:00Z"), (2027, "2026-12-01T17:00:00Z")):
                folder = root / "indycar" / str(season)
                (folder / "events").mkdir(parents=True)
                (folder / "calendar.json").write_text(json.dumps({"data": [{
                    "id": f"indycar-{season}-1", "name": "St. Petersburg", "resultsPath": "events/01.json",
                    "circuit": {"name": "Streets of St. Petersburg"},
                    "sessions": [{"type": "R", "startTimeUtc": start}]}]}), encoding="utf-8")
                (folder / "events" / "01.json").write_text(json.dumps({"data": {
                    "eventId": f"indycar-{season}-1", "sessions": []}}), encoding="utf-8")
            with patch.dict("os.environ", {"MOTORSPORT_DATA_ROOT": str(root)}), \
                    patch.object(indycar_results, "get", side_effect=get):
                indycar_results.main()
            for name in ("standings_drivers.json", "standings_teams.json"):
                document = json.loads((root / "indycar" / "2027" / name).read_text(encoding="utf-8"))
                self.assertEqual(document["data"], [])
            self.assertFalse((root / "indycar" / "2026" / "standings_drivers.json").exists())


if __name__ == "__main__":
    unittest.main()
