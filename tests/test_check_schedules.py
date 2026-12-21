import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_schedules
from check_schedules import CalendarEvent, OfficialEvent, compare


def wec_card(slug, iso3, day, month):
    return f"""
    <div class="d-flex flex-column align-items-center text-center gap-2">
      <a class="d-flex flex-column align-items-center text-center gap-2 "
         href="/en/race/{slug}">
        <span class="flag:XX border border-light-subtle shadow-sm"></span>
        <span class="fs-5 ff-normal fw-extrabold text-white lh-1 ">{iso3}</span>
        <div class="d-flex flex-column align-items-center text-center text-uppercase text-primary">
          <strong class="fs-8 lh-sm">{day}</strong>
          <small class="fs-11">{month}</small>
        </div>
      </a>
    </div>"""


WEC_HTML = "".join([
    wec_card("official-prologue-imola-2026", "ITA", "17", "Apr"),
    wec_card("6-hours-of-imola-2026", "ITA", "19", "Apr"),
    wec_card("6-hours-of-barcelona-2026", "ESP", "18", "Oct"),
    wec_card("6-hours-of-monza-2026", "ITA", "08", "Nov"),
    wec_card("qatar-1812km-2027", "QAT", "20", "Feb"),
    # Mobile layout repeats the season strip; the header only links the flag.
    '<a href="/en/race/6-hours-of-barcelona-2026" class="next-race"><span class="flag:ES border"></span>'
    '<span class="ff-normal">Barcelona</span></a>',
    wec_card("6-hours-of-barcelona-2026", "ESP", "18", "Oct"),
    wec_card("6-hours-of-monza-2026", "ITA", "08", "Nov"),
])

F2_HTML = """
<div><span>ROUND 12</span><span>Baku</span><span>24 - 26 SEP</span></div>
<div><span>ROUND 13</span><span>Lusail</span><span>27 - 29 NOV</span><span>Upcoming</span></div>
<a><p>ROUND 12</p><p>24 - 26</p><p>Sep</p><img alt="Flag of Azerbaijan"><span>Flag of Azerbaijan</span>
   <p>Baku</p><p>Azerbaijan</p><p>Sprint Race</p><p>D. Beganovic</p><p>Feature Race 1</p><p>A. Dunne</p></a>
<a><p>ROUND 13</p><p>Next Race</p><span>Flag of Qatar</span><p>Lusail</p><p>Qatar</p><p>27 - 29</p><p>Nov</p></a>
<a><p>ROUND 14</p><span>Flag of United Arab Emirates</span><p>Yas Marina</p><p>Abu Dhabi</p>
   <p>04 - 06</p><p>Dec</p></a>
"""

IMSA_HTML = """
<a>Print Schedule</a><h3>Roar Before The Rolex 24</h3><p>Jan 16 - Jan 18</p><p>Daytona International Speedway</p>
<p>DURATION: N/A</p><a>Event Details</a><a>Buy Tickets</a>
<h3>Rolex 24 At DAYTONA</h3><p>Jan 21 - Jan 25</p><p>Daytona International Speedway</p><p>DURATION: 24 Hours</p>
<a>Event Details</a><a>Buy Tickets</a>
<h3>Motul Petit Le Mans</h3><p>Sep 30 - Oct 3</p><p>Michelin Raceway Road Atlanta</p><p>DURATION: 10 Hours</p>
<a>Event Details</a><a>Buy Tickets</a>
"""



def imsa_article(name, venue, label):
    return (f'<li><article><header><hgroup><h3 class="x">{name}</h3><p class="y"> <svg><use href="#location"></use></svg> '
            f'{venue} </p></hgroup></header><p aria-label="{label}"><span>Jan</span></p></article></li>')


IMSA_TABS_HTML = (
    '<input type="radio" value="weathertech" checked data-series-index="0">'
    '<input type="radio" value="imsa-michelin-pilot-challenge" data-series-index="1">'
    '<ul id="c-0" data-series-index="0">'
    + imsa_article("Roar Before The Rolex 24", "Daytona International Speedway, Daytona Beach, FL",
                   "January 16, 2026 through January 18, 2026")
    + imsa_article("Rolex 24 At Daytona", "Daytona International Speedway, Daytona Beach, FL",
                   "January 21, 2026 through January 25, 2026")
    + imsa_article("Motul Petit Le Mans", "Michelin Raceway Road Atlanta, Braselton, GA",
                   "September 30, 2026 through October 3, 2026")
    + '</ul><ul id="c-1" data-series-index="1">'
    + imsa_article("BMW M Endurance Challenge", "Daytona International Speedway, Daytona Beach, FL",
                   "January 22, 2026 through January 23, 2026")
    + '</ul>'
)

IMSA_COMPETITORS_HTML = """
<title>2027 IMSA WeatherTech SportsCar Championship Event Information | IMSA</title>
<div class="event-details" data-post-id="1">
  <h3 class="event-name">Roar Before The Rolex 24</h3>
  <span class="event-date">Jan 22 to Jan 24</span><br>
  <span class="event-loc">Daytona Beach, FL</span>
</div>
<div class="event-details" data-post-id="2">
  <h3 class="event-name">Rolex 24 At Daytona</h3>
  <span class="event-date">Jan 27 to Jan 31</span><br>
  <span class="event-loc">Daytona Beach, FL</span>
</div>
"""

IMSA_BACKUP_HTML = """
<title>2027 IMSA WeatherTech SportsCar Championship | RacingCalendar.net</title>
<table class="rc-table margin-centre">
<tr><th>Date</th><th>Event</th></tr>
<tr><td class='rc-table-date-td'><span class='no-wrap'>28&ndash;31 Jan</span></td>
  <td><a href='/circuit/daytona-international-speedway'>Daytona International Speedway</a>
  <span class='eventname'>Rolex 24 at Daytona</span></td></tr>
<tr id="calendarAdInsideWrapper" class="display-none"><td colspan="100%"></td></tr>
<tr><td class='rc-table-date-td'><span class='no-wrap'>30 Apr&ndash;2 May</span></td>
  <td><a href='/circuit/weathertech-raceway-laguna-seca'>WeatherTech Raceway Laguna Seca</a>
  <span class='eventname'>Monterey SportsCar Championship</span></td></tr>
</table>
"""

IMSA_WIKIPEDIA_HTML = """
<div class="mw-heading mw-heading2"><h2 id="Schedule">Schedule</h2></div>
<p>The provisional schedule features 2 rounds.<sup class="reference">[1]</sup></p>
<table class="wikitable" style="font-size: 90%;"><tbody>
<tr><th><style>.mw-parser-output .tooltip-dotted{border-bottom:1px dotted}</style><span title="Round">Rnd.</span>
  </th><th>Race</th><th>Length</th><th>Classes</th><th>Circuit</th><th>Location</th><th>Date</th></tr>
<tr><th>NC</th><td>Roar Before the Rolex 24</td><td>Test</td><td>All</td>
  <td>Daytona International Speedway</td><td>Daytona Beach, Florida</td><td>January 22–24</td></tr>
<tr style="background:#ccffcc;"><th>1</th><td><a href="/wiki/24_Hours_of_Daytona">Rolex 24 at Daytona</a></td>
  <td>24 hours</td><td rowspan="2">All</td>
  <td><a href="/wiki/Daytona_International_Speedway">Daytona International Speedway</a></td>
  <td>Daytona Beach, Florida</td><td>January 30/31<sup class="reference">[2]</sup></td></tr>
<tr><th>2</th><td>StubHub Monterey SportsCar Championship</td><td>2 hours, 40 minutes</td>
  <td><a href="/wiki/Laguna_Seca">WeatherTech Raceway Laguna Seca</a></td>
  <td>Monterey, California</td><td>May 2</td></tr>
</tbody></table>
<div class="mw-heading mw-heading2"><h2 id="Results">Results</h2></div>
<table class="wikitable"><tbody><tr><th>Rnd.</th><th>Circuit</th><th>Date</th></tr>
<tr><th>1</th><td>Sebring International Raceway</td><td>March 20</td></tr></tbody></table>
"""


def wikipedia_json(html=IMSA_WIKIPEDIA_HTML, title="2027 IMSA SportsCar Championship"):
    return json.dumps({"parse": {"title": title, "pageid": 1, "text": html}})


IMSA_WIKIPEDIA_JSON = wikipedia_json()


def indy_card(link, day, time, title, track, location, size="small"):
    """An event card as rendered by indycar.com / indynxt.com."""
    href = f' href="{link}"' if link else ""
    return (
        f'<div class="event-card event-card-{size} event-card-upcoming"><div class="event-card-background"></div>'
        '<button class="event-card-expand-collapse-header-button"><div class="event-card-header-elements">'
        f'<div class="event-card-header-date">{day}</div><div class="event-card-header-time">{time}</div>'
        '</div></button><div class="event-card-container">'
        f'<a{href} class="event-card-link"><h3 class="event-card-title">{title}</h3>'
        f'<div class="event-card-track-name">{track}</div><div class="event-card-track-location">{location}</div>'
        '</a></div></div>'
    )


def indy_page(season, cards, menu=()):
    selected = ' aria-selected="true"'
    options = "".join(
        f'<a href="?year={year}" role="option"{selected if year == season else ""}>{year}</a>' for year in (2027, 2026))
    return (f'<html><div class="megamenu">{"".join(menu)}</div><div class="custom-select-menu">{options}</div>'
            f'<div data-tab-category="schedule" data-tab-value="upcoming">{"".join(cards)}</div></html>')


INDY_MENU_CARD = indy_card("/Schedule/2027/St-Petersburg", "Mar 7", "12:00 PM ET",
                           "Firestone Grand Prix of St. Petersburg", "Streets of St. Petersburg",
                           "St. Petersburg, Florida")
INDY_2027_HTML = indy_page(2027, [
    indy_card("/Schedule/2027/St-Petersburg", "Mar 7", "12:00 PM ET", "Firestone Grand Prix of St. Petersburg",
              "Streets of St. Petersburg", "St. Petersburg, Florida", size="large"),
    INDY_MENU_CARD,
    indy_card("/Schedule/2027/Phoenix", "Mar 13", "9:00 PM ET", "Wurth 250", "Phoenix Raceway", "Avondale, Arizona"),
    indy_card("/Schedule/2027/Kansas", "May 8", "TBD", "Kansas Speedway", "Kansas Speedway", "Kansas City, Kansas"),
    indy_card("https://www.indynxt.com/Schedule/2027/Barcelona", "Jul 18", "11:00 AM ET",
              "Circuit de Barcelona-Catalunya", "Circuit de Barcelona-Catalunya", "Barcelona, Spain"),
], menu=[indy_card("/Schedule/2026/Laguna-Seca", "Sep 6", "2:30 PM ET", "Grand Prix of Monterey",
                   "WeatherTech Raceway Laguna Seca", "Monterey, California")])


class ParserTests(unittest.TestCase):
    def test_wec_ignores_next_season_and_prologue_and_dedupes(self):
        events = check_schedules.parse_wec(WEC_HTML, 2026)
        self.assertEqual(
            [(event.key, event.date) for event in events],
            [("ITA", date(2026, 4, 19)), ("ESP", date(2026, 10, 18)), ("ITA", date(2026, 11, 8))],
        )

    def test_wec_conflicting_duplicates_fail_loudly(self):
        html = WEC_HTML + wec_card("6-hours-of-monza-2026", "ITA", "15", "Nov")
        with self.assertRaises(check_schedules.ParseError):
            check_schedules.parse_wec(html, 2026)

    def test_fia_feeder_rounds_with_date_before_or_after_flag(self):
        events = check_schedules.parse_fia_feeder(F2_HTML, 2026)
        self.assertEqual(
            [(event.key, event.date) for event in events],
            [("AZE", date(2026, 9, 26)), ("QAT", date(2026, 11, 29)), ("ARE", date(2026, 12, 6))],
        )
        self.assertEqual(events[1].name, "Round 13 Qatar Lusail Qatar")

    def test_fia_feeder_unknown_country_is_a_parse_error(self):
        html = "<p>ROUND 1</p><span>Flag of Atlantis</span><p>01 - 03 May</p>"
        with self.assertRaises(check_schedules.ParseError):
            check_schedules.parse_fia_feeder(html, 2026)

    def test_imsa_redesigned_page_reads_only_the_weathertech_tab(self):
        events = check_schedules.parse_imsa(IMSA_TABS_HTML, 2026)
        self.assertEqual(
            [(event.name, event.key, event.date) for event in events],
            [("Rolex 24 At Daytona", "daytona international speedway", date(2026, 1, 25)),
             ("Motul Petit Le Mans", "michelin raceway road atlanta", date(2026, 10, 3))],
        )

    def test_imsa_skips_roar_test_and_uses_final_day(self):
        events = check_schedules.parse_imsa(IMSA_HTML, 2026)
        self.assertEqual(
            [(event.name, event.key, event.date) for event in events],
            [("Rolex 24 At DAYTONA", "daytona international speedway", date(2026, 1, 25)),
             ("Motul Petit Le Mans", "michelin raceway road atlanta", date(2026, 10, 3))],
        )

    def test_imsa_does_not_assign_cards_to_another_season(self):
        self.assertEqual(check_schedules.parse_imsa(IMSA_TABS_HTML, 2027), [])

    def test_imsa_malformed_race_card_fails_instead_of_omitting_a_round(self):
        html = IMSA_TABS_HTML.replace('aria-label="January 21, 2026 through January 25, 2026"', '')
        with self.assertRaisesRegex(check_schedules.ParseError, "no venue or date"):
            check_schedules.parse_imsa(html, 2026)

    def test_imsa_competitor_page_skips_the_roar_and_handles_cross_month_dates(self):
        html = IMSA_COMPETITORS_HTML.replace("Jan 27 to Jan 31", "Sep 30 to Oct 03")
        self.assertEqual(
            check_schedules.parse_imsa_competitors(html, 2027),
            [OfficialEvent("Rolex 24 At Daytona", "daytona beach", date(2027, 10, 3))],
        )

    def test_imsa_competitor_page_rejects_wrong_season_and_malformed_date(self):
        with self.assertRaisesRegex(check_schedules.ParseError, "for 2026"):
            check_schedules.parse_imsa_competitors(IMSA_COMPETITORS_HTML, 2026)
        html = IMSA_COMPETITORS_HTML.replace("Jan 27 to Jan 31", "TBC")
        with self.assertRaisesRegex(check_schedules.ParseError, "no readable location or date"):
            check_schedules.parse_imsa_competitors(html, 2027)

    def test_imsa_racingcalendar_uses_venues_and_weekend_end_dates(self):
        events = check_schedules.parse_imsa_racingcalendar(IMSA_BACKUP_HTML, 2027)
        self.assertEqual(
            [(event.key, event.date) for event in events],
            [("daytona international speedway", date(2027, 1, 31)),
             ("weathertech raceway laguna seca", date(2027, 5, 2))],
        )

    def test_imsa_wikipedia_reads_only_championship_rounds_of_the_schedule_table(self):
        events = check_schedules.parse_imsa_wikipedia(IMSA_WIKIPEDIA_JSON, 2027)
        self.assertEqual(
            [(event.name, event.key, event.date) for event in events],
            [("Rolex 24 at Daytona", "daytona international speedway", date(2027, 1, 31)),
             ("StubHub Monterey SportsCar Championship", "weathertech raceway laguna seca", date(2027, 5, 2))],
        )

    def test_wikipedia_race_day_is_the_last_day_of_the_weekend(self):
        for text, expected in [("January 30/31", date(2027, 1, 31)), ("30–31 January", date(2027, 1, 31)),
                               ("July 29 – August 1", date(2027, 8, 1)),
                               ("29 July – 1 August 2027", date(2027, 8, 1)),
                               ("Sept. 5", date(2027, 9, 5)), ("March 20", date(2027, 3, 20))]:
            with self.subTest(text=text):
                self.assertEqual(check_schedules.wiki_race_day(text, 2027), expected)
        for text in ("TBA", "February 30"):
            with self.subTest(text=text), self.assertRaises(check_schedules.ParseError):
                check_schedules.wiki_race_day(text, 2027)

    def test_imsa_wikipedia_rejects_missing_other_or_unreadable_articles(self):
        cases = {
            "did not return JSON": "<html>maintenance</html>",
            "missingtitle": json.dumps({"error": {"code": "missingtitle"}}),
            "expected the 2027": wikipedia_json(title="2026 IMSA SportsCar Championship"),
            # The results table after the Schedule section is never used instead.
            "no table with Circuit and Date": wikipedia_json(
                IMSA_WIKIPEDIA_HTML.replace("<th>Circuit</th><th>Location", "<th>Venue name</th><th>Location")),
            "unreadable Wikipedia race date": wikipedia_json(IMSA_WIKIPEDIA_HTML.replace("May 2", "TBA")),
        }
        for message, document in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(check_schedules.ParseError, message):
                check_schedules.parse_imsa_wikipedia(document, 2027)

    def test_indy_schedule_reads_each_race_once_in_utc(self):
        races = check_schedules.indy_races(INDY_2027_HTML, 2027)
        self.assertEqual(
            [(race.url, race.start.isoformat(), race.time_tbc, race.city, race.region) for race in races],
            [("/Schedule/2027/St-Petersburg", "2027-03-07T17:00:00+00:00", False, "St. Petersburg", "Florida"),
             # 9 PM Eastern standard time is the next day in UTC.
             ("/Schedule/2027/Phoenix", "2027-03-14T02:00:00+00:00", False, "Avondale", "Arizona"),
             # Unannounced time: noon Eastern daylight time.
             ("/Schedule/2027/Kansas", "2027-05-08T16:00:00+00:00", True, "Kansas City", "Kansas"),
             ("https://www.indynxt.com/Schedule/2027/Barcelona", "2027-07-18T15:00:00+00:00", False, "Barcelona",
              "Spain")],
        )
        self.assertEqual(
            [(event.key, event.date) for event in check_schedules.parse_indy(INDY_2027_HTML, 2027)],
            [("st petersburg", date(2027, 3, 7)), ("avondale", date(2027, 3, 14)),
             ("kansas city", date(2027, 5, 8)), ("barcelona", date(2027, 7, 18))],
        )

    def test_indy_schedule_rejects_another_season_and_unreadable_cards(self):
        cases = {
            "does not show the 2028 season": (INDY_2027_HTML, 2028),
            "unexpected race time '9:00 PM CT'": (INDY_2027_HTML.replace("9:00 PM ET", "9:00 PM CT"), 2027),
            "without date, track or location": (INDY_2027_HTML.replace("Avondale, Arizona", "Avondale"), 2027),
            "no races on the 2027 schedule page": (indy_page(2027, []), 2027),
        }
        for message, (html, season) in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(check_schedules.ParseError, message):
                check_schedules.indy_races(html, season)


class SourceErrorTests(unittest.TestCase):
    @staticmethod
    def http(code):
        return HTTPError("https://example.test", code, "status", None, None)

    @staticmethod
    def wrapped(cause):
        error = RuntimeError("Failed to fetch https://example.test after 3 attempts")
        error.__cause__ = cause
        return error

    def test_blocked_or_unreachable_sources_are_not_page_changes(self):
        for error in (self.http(403), self.http(429), self.http(503), TimeoutError("timed out"),
                      URLError(OSError(101, "Network is unreachable")), ConnectionResetError(),
                      self.wrapped(self.http(403)), self.wrapped(URLError("timed out")),
                      check_schedules.SourceUnavailable("challenge")):
            with self.subTest(error=repr(error)):
                self.assertTrue(check_schedules.unavailable(error))
        for error in (self.http(404), self.http(410), check_schedules.ParseError("changed"),
                      RuntimeError("unexpected"), self.wrapped(self.http(404)), None):
            with self.subTest(error=repr(error)):
                self.assertFalse(check_schedules.unavailable(error))

    def test_bot_protection_page_is_unavailable_not_a_schedule(self):
        with patch.object(check_schedules, "read", return_value=b"<html><title>Just a moment...</title></html>"):
            with self.assertRaises(check_schedules.SourceUnavailable):
                check_schedules.fetch_page("https://www.imsa.com/2027/schedule")


class CompareTests(unittest.TestCase):
    today = date(2026, 10, 16)
    ours = [
        CalendarEvent("6 Hours of Imola", "ITA", date(2026, 4, 19)),
        CalendarEvent("6 Hours of Barcelona", "ESP", date(2026, 10, 18)),
        CalendarEvent("6 Hours of Monza", "ITA", date(2026, 11, 8)),
    ]
    official = [
        OfficialEvent("imola", "ITA", date(2026, 4, 19)),
        OfficialEvent("barcelona", "ESP", date(2026, 10, 18)),
        OfficialEvent("monza", "ITA", date(2026, 11, 8)),
    ]

    def test_no_differences(self):
        self.assertEqual(compare(self.ours, self.official, self.today), [])

    def test_one_day_time_zone_offset_is_tolerated(self):
        official = self.official[:2] + [OfficialEvent("monza", "ITA", date(2026, 11, 9))]
        self.assertEqual(compare(self.ours, official, self.today), [])

    def test_cancelled_event_is_reported(self):
        ours = self.ours + [CalendarEvent("Qatar 1812km", "QAT", date(2026, 10, 24))]
        differences = compare(ours, self.official, self.today)
        self.assertEqual(len(differences), 1)
        self.assertIn("Qatar 1812km", differences[0])
        self.assertIn("no longer on the official schedule", differences[0])

    def test_new_official_event_is_reported(self):
        official = self.official + [OfficialEvent("bahrain", "BHR", date(2026, 11, 28))]
        differences = compare(self.ours, official, self.today)
        self.assertEqual(len(differences), 1)
        self.assertIn("bahrain", differences[0])
        self.assertIn("missing from our calendar", differences[0])

    def test_date_change_is_reported(self):
        official = self.official[:2] + [OfficialEvent("monza", "ITA", date(2026, 11, 15))]
        differences = compare(self.ours, official, self.today)
        self.assertEqual(len(differences), 1)
        self.assertIn("our race day 2026-11-08, official 2026-11-15", differences[0])

    def test_past_differences_are_ignored(self):
        official = [OfficialEvent("imola", "ITA", date(2026, 4, 26))] + self.official[1:]
        ours = self.ours + [CalendarEvent("Old round", "BHR", date(2026, 3, 1))]
        self.assertEqual(compare(ours, official, self.today), [])

    def test_locally_cancelled_event_still_on_official_list_is_reported(self):
        ours = self.ours[:2] + [CalendarEvent("6 Hours of Monza", "ITA", date(2026, 11, 8), cancelled=True)]
        differences = compare(ours, self.official, self.today)
        self.assertEqual(len(differences), 1)
        self.assertIn("monza", differences[0])


class RunChecksTests(unittest.TestCase):
    def write_calendar(self, root, series, season, day, *, include_laguna=False):
        path = root / series / str(season) / "calendar.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        events = [{
            "name": "Race",
            "circuit": {"name": "Daytona International Speedway", "locality": "Daytona Beach"},
            "sessions": [{"startTimeUtc": f"{day}T12:00:00Z"}],
        }]
        if include_laguna:
            events.append({
                "name": "Monterey SportsCar Championship",
                "circuit": {"name": "WeatherTech Raceway Laguna Seca"},
                "sessions": [{"startTimeUtc": f"{season}-05-02T12:00:00Z"}],
            })
        path.write_text(json.dumps({"data": events}), encoding="utf-8")

    def imsa_check(self, root, fetch):
        with patch.object(check_schedules, "SOURCES", {"imsa": check_schedules.SOURCES["imsa"]}):
            return check_schedules.run_checks(root, date(2026, 11, 10), fetch)

    def test_all_series_check_only_unfinished_seasons(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for series in check_schedules.SOURCES:
                with self.subTest(series=series):
                    self.write_calendar(root, series, 2026, "2026-10-03")
                    self.assertEqual(check_schedules.seasons_to_check(root, series, date(2026, 11, 10)), [])
                    self.write_calendar(root, series, 2027, "2027-01-31")
                    self.assertEqual(check_schedules.seasons_to_check(root, series, date(2026, 11, 10)), [2027])

    def test_finished_season_skips_retired_page_but_still_discovers_next_season(self):
        html = (
            '<title>2027 Schedule</title>'
            '<input value="weathertech" data-series-index="0"><ul data-series-index="0">'
            + "".join(imsa_article(f"Race {index}", f"Circuit {index}, City, FL",
                                 f"January {index}, 2027 through January {index}, 2027")
                      for index in range(1, 4))
            + "</ul>"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2026, "2026-10-03")
            with patch("check_schedules.fetch_page", return_value=html) as fetch:
                report = self.imsa_check(root, fetch)
            fetch.assert_called_once_with("https://www.imsa.com/2027/schedule")
        self.assertIn("imsa 2026: season complete, nothing to check", report.notes)
        # A missing next-season calendar needs data, not a red run every day.
        self.assertEqual(report.exit_code, 0)
        self.assertEqual(report.failures, {})
        self.assertIn("add data/imsa/2027/calendar.json", report.notices[0])
        self.assertTrue(report.needs_attention)

    def test_next_imsa_season_is_detected_from_a_backup_while_imsa_blocks_github(self):
        petit = ('<tr><th>3</th><td>Motul Petit Le Mans</td><td>10 hours</td><td>All</td>'
                 '<td>Michelin Raceway Road Atlanta</td><td>Braselton, Georgia</td><td>October 9</td></tr>')
        wiki = wikipedia_json(IMSA_WIKIPEDIA_HTML.replace("</tbody></table>", petit + "</tbody></table>", 1))

        def fetch(url):
            if url.startswith("https://en.wikipedia.org/"):
                return wiki
            raise HTTPError(url, 403, "Forbidden", None, None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2026, "2026-10-03")
            report = self.imsa_check(root, fetch)
        self.assertEqual(report.exit_code, 0, report.render())
        self.assertEqual(len(report.notices), 1, report.render())
        self.assertIn("IMSA WeatherTech 2027: the calendar (per Wikipedia) (3 events)", report.notices[0])
        self.assertIn("add data/imsa/2027/calendar.json", report.notices[0])

    def test_imsa_canonical_page_is_compared_when_the_old_route_is_forbidden(self):
        html = (
            '<title>2027 Schedule</title>'
            '<input value="weathertech" data-series-index="0"><ul data-series-index="0">'
            + imsa_article("Rolex 24 At Daytona", "Daytona International Speedway, Daytona Beach, FL",
                           "January 27, 2027 through January 31, 2027")
            + "</ul>"
        )

        def fetch(url):
            if url == "https://www.imsa.com/2027/schedule":
                return html
            if "/2027/" in url:
                raise RuntimeError("HTTP Error 403: Forbidden")
            return "<title>2027 Schedule</title>"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-30")
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 0, report.render())

            self.write_calendar(root, "imsa", 2027, "2027-01-23")
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 1, report.render())
            self.assertIn("official 2027-01-31", report.render())

    def test_primary_403_compares_the_competitor_schedule_instead(self):
        def fetch(url):
            if "/competitors/" in url:
                return IMSA_COMPETITORS_HTML
            raise RuntimeError("Failed to fetch schedule") from HTTPError(url, 403, "Forbidden", None, None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-30")
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 0, report.render())
            self.assertIn("compared IMSA competitor page race dates", report.render())
            self.assertEqual(report.notices, [])
            self.write_calendar(root, "imsa", 2027, "2027-01-23")
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 1, report.render())
            self.assertIn("official 2027-01-31", report.render())

    def test_sources_blocking_github_leave_the_calendar_unverified_not_failed(self):
        def fetch(url):
            raise HTTPError(url, 403, "Forbidden", None, None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-30")
            report = self.imsa_check(root, fetch)
        self.assertEqual(report.exit_code, 0, report.render())
        self.assertNotIn("IMSA WeatherTech 2027", report.differences)
        detail = report.unverified["IMSA WeatherTech 2027"]
        for attempt in ("2027/schedule: HTTP Error 403", "event-information/: HTTP Error 403",
                        "page=2027_IMSA_SportsCar_Championship: HTTP Error 403",
                        "imsa-sportscar-championship/2027: HTTP Error 403"):
            self.assertIn(attempt, detail)
        self.assertFalse(report.needs_attention)

    def test_wikipedia_verifies_imsa_when_the_official_pages_block_github(self):
        requested = []

        def fetch(url):
            requested.append(url)
            if url.startswith("https://en.wikipedia.org/w/api.php?"):
                return IMSA_WIKIPEDIA_JSON
            raise HTTPError(url, 403, "Forbidden", None, None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-30", include_laguna=True)
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 0, report.render())
            self.assertEqual(report.differences["IMSA WeatherTech 2027"], [])
            self.assertIn("Compared Wikipedia race dates", report.unofficial["IMSA WeatherTech 2027"])
            self.assertNotIn("Matching the official schedule", report.render())
            self.assertNotIn("https://racingcalendar.net/championship/imsa-sportscar-championship/2027", requested)

            self.write_calendar(root, "imsa", 2027, "2027-01-23", include_laguna=True)
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 1, report.render())
            self.assertIn("Wikipedia 2027-01-31", report.render())

    def test_racingcalendar_is_the_last_unofficial_backup(self):
        def fetch(url):
            if url == "https://racingcalendar.net/championship/imsa-sportscar-championship/2027":
                return IMSA_BACKUP_HTML
            raise HTTPError(url, 403, "Forbidden", None, None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-30", include_laguna=True)
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 0, report.render())
            text = report.render()
            self.assertIn("Unofficial comparison", text)
            self.assertIn("no differences", text)
            self.assertIn("HTTP Error 403", text)
            self.assertNotIn("Matching the official schedule", text)

            self.write_calendar(root, "imsa", 2027, "2027-01-23", include_laguna=True)
            report = self.imsa_check(root, fetch)
            self.assertEqual(report.exit_code, 1, report.render())
            self.assertIn("RacingCalendar.net 2027-01-31", report.render())
            self.assertNotIn("official 2027-01-31", report.render())

    def test_invalid_backups_leave_a_blocked_calendar_unverified(self):
        def fetch(url):
            if "racingcalendar.net" in url:
                return IMSA_BACKUP_HTML.replace("2027", "2026")
            raise HTTPError(url, 403, "Forbidden", None, None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-30")
            report = self.imsa_check(root, fetch)
        self.assertEqual(report.exit_code, 0, report.render())
        self.assertIn("expected IMSA 2027", report.unverified["IMSA WeatherTech 2027"])
        self.assertNotIn("Matching the official schedule", report.render())

    def test_changed_official_page_with_a_working_backup_is_a_notice(self):
        def fetch(url):
            if url == "https://www.imsa.com/2027/schedule":
                return "<title>2027 Schedule</title><p>Redesigned page</p>"
            if "/competitors/" in url:
                return IMSA_COMPETITORS_HTML
            raise HTTPError(url, 403, "Forbidden", None, None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-30")
            report = self.imsa_check(root, fetch)
        self.assertEqual(report.exit_code, 0, report.render())
        self.assertEqual(report.differences["IMSA WeatherTech 2027"], [])
        self.assertIn("the official page could not be parsed", report.notices[0])
        self.assertTrue(report.needs_attention)

    def test_missing_official_page_fails_but_an_unreachable_one_only_warns(self):
        def missing(url):
            raise HTTPError(url, 404, "Not Found", None, None)

        def offline(url):
            raise RuntimeError(f"Failed to fetch {url}") from URLError(OSError(101, "Network is unreachable"))

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-31")
            moved = self.imsa_check(root, missing)
            down = self.imsa_check(root, offline)
        self.assertEqual(moved.exit_code, 2)
        self.assertIn("HTTP Error 404", moved.failures["IMSA WeatherTech 2027"])
        self.assertNotIn("IMSA WeatherTech 2027", moved.differences)
        self.assertEqual(down.exit_code, 0)
        self.assertEqual(down.failures, {})
        self.assertIn("Failed to fetch https://www.imsa.com/2027/schedule", down.unverified["IMSA WeatherTech 2027"])

    def test_empty_calendar_is_not_treated_as_a_finished_season(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2026, "2026-10-03")
            (root / "imsa" / "2026" / "calendar.json").write_text('{"data": []}', encoding="utf-8")
            with patch("check_schedules.fetch_page") as fetch:
                report = self.imsa_check(root, fetch)
            fetch.assert_not_called()
        self.assertEqual(report.exit_code, 2)
        self.assertEqual(report.failures["IMSA WeatherTech 2026"], "empty local calendar")

    def test_redirect_to_another_year_is_not_reported_as_matching(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.write_calendar(root, "imsa", 2027, "2027-01-31")
            with patch("check_schedules.fetch_page", return_value="<title>2026 Schedule</title>") as fetch:
                report = self.imsa_check(root, fetch)
        self.assertEqual(report.exit_code, 2)
        self.assertIn("official page shows 2026, expected 2027", report.failures["IMSA WeatherTech 2027"])

    def test_parse_failures_are_not_reported_as_no_changes(self):
        def fetch(url):
            if "fiawec" in url:
                raise RuntimeError("unexpected importer error")
            return "<html>maintenance</html>"

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for series in check_schedules.SOURCES:
                self.write_calendar(root, series, 2026, "2026-11-28")
            report = check_schedules.run_checks(root, date(2026, 10, 16), fetch)
        self.assertEqual(report.exit_code, 2, report.render())
        self.assertIn("unexpected importer error", report.failures["FIA WEC 2026"])
        self.assertIn("no events found", report.failures["FIA Formula 2 2026"])
        self.assertIn("IMSA WeatherTech 2026", report.failures)
        self.assertIn("does not show the 2026 season", report.failures["INDYCAR 2026"])
        self.assertEqual(report.differences, {})
        self.assertEqual(report.unverified, {})

    def test_indycar_calendar_is_compared_with_the_official_schedule_by_city(self):
        page = indy_page(2027, [
            indy_card("/Schedule/2027/Phoenix", "Mar 13", "9:00 PM ET", "Wurth 250", "Phoenix Raceway",
                      "Avondale, Arizona"),
            indy_card("/Schedule/2027/Long-Beach", "Apr 18", "5:30 PM ET", "Acura Grand Prix of Long Beach",
                      "Streets of Long Beach", "Long Beach, California"),
        ])
        requested = []

        def fetch(url):
            requested.append(url)
            return page

        def calendar(long_beach_day):
            path = root / "indycar" / "2027" / "calendar.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"data": [
                {"name": "Phoenix", "circuit": {"name": "Phoenix Raceway", "locality": "Avondale"},
                 "sessions": [{"startTimeUtc": "2027-03-14T02:00:00Z"}]},
                {"name": "Long Beach", "circuit": {"name": "Long Beach Street Circuit", "locality": "Long Beach"},
                 "sessions": [{"startTimeUtc": f"2027-04-{long_beach_day}T21:30:00Z"}]},
            ]}), encoding="utf-8")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(check_schedules, "SOURCES", {"indycar": check_schedules.SOURCES["indycar"]}):
                calendar(18)
                report = check_schedules.run_checks(root, date(2027, 1, 5), fetch)
                self.assertEqual(report.exit_code, 0, report.render())
                self.assertEqual(report.differences, {"INDYCAR 2027": []})
                calendar(25)
                report = check_schedules.run_checks(root, date(2027, 1, 5), fetch)
        self.assertEqual(report.exit_code, 1, report.render())
        self.assertIn("our race day 2027-04-25, official 2027-04-18", report.render())
        self.assertEqual(set(requested), {"https://www.indycar.com/Schedule?year=2027"})

    def test_differences_take_exit_code_one(self):
        report = check_schedules.Report({"X": ["changed"]}, {"Y": "down"}, [])
        self.assertEqual(report.exit_code, 1)
        self.assertIn("- changed", report.render())


class UnverifiedTrackingTests(unittest.TestCase):
    label = "IMSA WeatherTech 2027"

    def report(self):
        return check_schedules.Report({}, {}, [], unverified={self.label: "HTTP Error 403"})

    def test_unverified_calendar_fails_only_after_two_weeks_in_a_row(self):
        first = self.report()
        first.track_unverified({}, date(2026, 12, 20))
        self.assertEqual(first.exit_code, 0)
        stored = check_schedules.issue_state({"body": check_schedules.issue_body(first)})
        self.assertEqual(stored, {self.label: "2026-12-20"})

        later = self.report()
        later.track_unverified(stored, date(2027, 1, 2))
        self.assertEqual(later.exit_code, 0)
        self.assertIn("(since 2026-12-20)", later.render())

        stale = self.report()
        stale.track_unverified(stored, date(2027, 1, 3))
        self.assertEqual(stale.exit_code, 2)
        self.assertIn("not verified since 2026-12-20", stale.failures[self.label])
        self.assertEqual(stale.unverified, {})
        self.assertEqual(stale.unverified_since, {self.label: "2026-12-20"})

    def test_missing_or_damaged_state_starts_counting_today(self):
        for issue in (None, {"body": "old body"}, {"body": "<!-- schedule-check-state: {broken} -->"},
                      {"body": '<!-- schedule-check-state: {"unverifiedSince": {"IMSA WeatherTech 2027": "soon"}} -->'}):
            with self.subTest(issue=issue):
                report = self.report()
                report.track_unverified(check_schedules.issue_state(issue), date(2026, 12, 20))
                self.assertEqual(report.unverified_since, {self.label: "2026-12-20"})
                self.assertEqual(report.exit_code, 0)


class GitHubIssueTests(unittest.TestCase):
    @staticmethod
    def issue(body, state="OPEN"):
        return {"number": 7, "title": "Official schedule changed", "body": body, "state": state}

    def _sync(self, report, issue=None):
        calls = []

        def gh(*args):
            calls.append(args)
            return ""

        with patch.object(check_schedules, "gh", side_effect=gh):
            check_schedules.sync_github_issue(report, issue)
        return calls

    def test_creates_issue_for_differences(self):
        calls = self._sync(check_schedules.Report({"X": ["changed"]}, {}, []))
        self.assertEqual(calls[0][:4], ("issue", "create", "--title", "Official schedule changed"))

    def test_unchanged_body_is_not_edited(self):
        report = check_schedules.Report({"X": ["changed"]}, {}, [])
        body = self._sync(report)[0][5]
        self.assertEqual(self._sync(report, self.issue(body)), [])

    def test_changed_body_is_edited(self):
        report = check_schedules.Report({"X": ["changed"]}, {}, [])
        calls = self._sync(report, self.issue("old"))
        self.assertEqual([call[:3] for call in calls], [("issue", "edit", "7")])

    def test_alert_reopens_the_closed_issue(self):
        report = check_schedules.Report({}, {}, [], notices=["FIA Formula 2 2027: add data"])
        calls = self._sync(report, self.issue("old", state="CLOSED"))
        self.assertEqual([call[:3] for call in calls], [("issue", "edit", "7"), ("issue", "reopen", "7")])

    def test_matching_schedule_closes_open_issue(self):
        report = check_schedules.Report({"X": []}, {}, ["indycar 2027: not compared automatically"])
        calls = self._sync(report, self.issue("old"))
        self.assertEqual([call[:3] for call in calls], [("issue", "edit", "7"), ("issue", "close", "7")])

    def test_matching_unofficial_comparison_alone_closes_the_issue(self):
        report = check_schedules.Report({"IMSA 2027": []}, {}, [],
                                        unofficial={"IMSA 2027": "Both official URLs returned HTTP 403"})
        calls = self._sync(report, self.issue("old"))
        self.assertEqual([call[:3] for call in calls], [("issue", "edit", "7"), ("issue", "close", "7")])
        self.assertIn("Unofficial comparison", calls[0][-1])

    def test_unverified_state_is_kept_in_the_closed_issue_without_reopening_it(self):
        report = check_schedules.Report({}, {}, [], unverified={"IMSA 2027": "HTTP Error 403"})
        report.track_unverified({}, date(2026, 12, 20))
        calls = self._sync(report, self.issue("old", state="CLOSED"))
        self.assertEqual([call[:3] for call in calls], [("issue", "edit", "7")])
        self.assertIn('{"unverifiedSince": {"IMSA 2027": "2026-12-20"}}', calls[0][-1])
        self.assertEqual(self._sync(report), [])

    def test_issue_body_cannot_mention_users_or_override_the_state(self):
        report = check_schedules.Report(
            {"X": ['@octocat moved <!-- schedule-check-state: {"unverifiedSince": {"X": "2000-01-01"}} -->']},
            {}, [])
        body = check_schedules.issue_body(report)
        self.assertNotIn("@octocat", body)
        self.assertEqual(check_schedules.issue_state({"body": body}), {})

    def test_find_issue_prefers_the_open_issue_then_the_newest(self):
        issues = [self.issue("a", "CLOSED") | {"number": 9}, self.issue("b") | {"number": 3},
                  {"number": 12, "title": "Other", "state": "OPEN"}]
        with patch.object(check_schedules, "gh", return_value=json.dumps(issues)):
            self.assertEqual(check_schedules.find_issue()["number"], 3)
        with patch.object(check_schedules, "gh", return_value=json.dumps(issues[:1] + issues[2:])):
            self.assertEqual(check_schedules.find_issue()["number"], 9)

    def run_main(self, report, gh):
        with tempfile.TemporaryDirectory() as directory:
            summary = Path(directory) / "summary.md"
            environment = {"GITHUB_ACTIONS": "true", "GITHUB_STEP_SUMMARY": str(summary)}
            with patch.dict(os.environ, environment), \
                    patch.object(check_schedules, "run_checks", return_value=report), \
                    patch.object(check_schedules, "gh", side_effect=gh), \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                code = check_schedules.main(["--github-issue", "--today", "2026-12-20"])
            return code, output.getvalue(), summary.read_text(encoding="utf-8")

    def test_tracking_issue_errors_never_change_the_result(self):
        failure = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502: Bad Gateway")
        code, output, summary = self.run_main(check_schedules.Report({"X": []}, {}, []), failure)
        self.assertEqual(code, 0)
        self.assertIn("::warning title=Tracking issue not read::", output)
        self.assertIn("HTTP 502", output)
        self.assertIn("### Matching the official schedule", summary)

        def create_fails(*args):
            if args[:2] == ("issue", "list"):
                return "[]"
            raise failure

        code, output, _ = self.run_main(check_schedules.Report({"X": ["moved"]}, {}, []), create_fails)
        self.assertEqual(code, 1)
        self.assertIn("::error title=X schedule changed::moved", output)
        self.assertIn("::warning title=Tracking issue not updated::", output)

    def test_annotations_escape_workflow_command_characters(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            check_schedules.annotate("warning", "IMSA: 2027, Wikipedia", "line 1\nline 2 100%")
        self.assertEqual(output.getvalue(),
                         "::warning title=IMSA%3A 2027%2C Wikipedia::line 1%0Aline 2 100%25\n")


if __name__ == "__main__":
    unittest.main()
