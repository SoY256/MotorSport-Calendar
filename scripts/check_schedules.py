"""Compare curated calendars with the official published schedules.

F1 is rebuilt from Jolpica on every refresh, but the F2/F3, WEC, IMSA and
INDYCAR/INDY NXT calendars are curated by hand.  Promoters do cancel, move
and add rounds mid-season (WEC replaced Qatar/Bahrain with Barcelona/Monza in
2026), so this script is run once per day to flag any upcoming difference
between ``data/<series>/<season>/calendar.json`` and the official schedule.

Each season is compared with the first source that can be read and parsed:
the official page, then (IMSA only) the backups in ``BACKUPS``.  A source that
is unreachable or blocks the network the check runs from only leaves the
season unverified (a warning); that becomes a failure after
``STALE_AFTER_DAYS`` days in a row.

Exit codes: 0 no differences, 1 differences found, 2 an official page needs a
code fix (it changed) or a calendar stayed unverified for too long.
"""

from __future__ import annotations

import argparse
import html as html_lib
import http.client
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from http_retry import read

ROOT = Path(__file__).resolve().parents[1]
HEADERS = {
    "User-Agent": "MotorSport-Calendar/0.1 (+https://github.com/SoY256/MotorSport-Calendar)",
    # imsa.com intermittently answers 403 to requests without an Accept header.
    "Accept": "text/html,application/xhtml+xml",
}
ISSUE_TITLE = "Official schedule changed"
IMSA_COMPETITORS_URL = (
    "https://www.imsa.com/competitors/{season}-imsa-weathertech-sportscar-championship-event-information/"
)
IMSA_RACINGCALENDAR_URL = "https://racingcalendar.net/championship/imsa-sportscar-championship/{season}"
IMSA_WIKIPEDIA_URL = (
    "https://en.wikipedia.org/w/api.php?action=parse&format=json&formatversion=2&redirects=1"
    "&prop=text&disableeditsection=1&page={season}_IMSA_SportsCar_Championship"
)
# Blocked (Cloudflare answers GitHub's runners with 403), rate limited or down.
UNAVAILABLE_HTTP_STATUS = {401, 403, 408, 425, 429}
# Bot-protection interstitials that some CDNs serve with HTTP 200.
BOT_CHECK_TITLE = re.compile(
    r"<title>\s*(?:Just a moment\.\.\.|Attention Required! \| Cloudflare|Access denied)\s*</title>", re.I
)
STALE_AFTER_DAYS = 14
STATE_MARKER = re.compile(r"<!-- schedule-check-state: (\{.*\}) -->")
PAIRING_WINDOW_DAYS = 10
MONTHS = {name: number for number, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
MONTH_PATTERN = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
COUNTRY_CODES = {
    "Abu Dhabi": "ARE", "Australia": "AUS", "Austria": "AUT", "Azerbaijan": "AZE", "Bahrain": "BHR",
    "Belgium": "BEL", "Brazil": "BRA", "Canada": "CAN", "China": "CHN", "France": "FRA",
    "Germany": "DEU", "Great Britain": "GBR", "Hungary": "HUN", "Italy": "ITA", "Japan": "JPN",
    "Mexico": "MEX", "Monaco": "MCO", "Netherlands": "NLD", "Portugal": "PRT", "Qatar": "QAT",
    "Saudi Arabia": "SAU", "Singapore": "SGP", "Spain": "ESP", "Turkey": "TUR",
    "United Arab Emirates": "ARE", "United Kingdom": "GBR", "United States of America": "USA",
    "United States": "USA", "USA": "USA",
}
INDY_SCHEDULE_URLS = {
    "indycar": "https://www.indycar.com/Schedule?year={season}",
    "indynxt": "https://www.indynxt.com/Schedule?year={season}",
}
# indycar.com and indynxt.com give race times in US Eastern time ("1:00 PM ET").
INDY_TIME_ZONE = "America/New_York"


class ParseError(RuntimeError):
    """The official page no longer looks like the markup the parser expects."""


class SeasonNotShown(ParseError):
    """The page does not (yet) show the requested season."""


class SourceUnavailable(RuntimeError):
    """The source answered with a bot-protection page instead of its content."""


@dataclass(frozen=True)
class OfficialEvent:
    name: str
    key: str
    date: date


@dataclass(frozen=True)
class CalendarEvent:
    name: str
    key: str
    date: date
    cancelled: bool = False


@dataclass(frozen=True)
class Source:
    series: str
    label: str
    url: str
    parse: Callable[[str, int], list[OfficialEvent]]
    key: Callable[[dict], str]
    tolerance_days: int = 1


def page_text(html: str) -> str:
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S | re.I)
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"\s+", " ", text).strip()


def month_number(value: str) -> int:
    try:
        return MONTHS[value.strip(". ").lower()[:3]]
    except KeyError as error:
        raise ParseError(f"Unknown month {value!r}") from error


def venue_key(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.lower()))


def country_code(text: str) -> str:
    """Longest country name that starts ``text`` (``"United Arab Emirates Yas..."``)."""
    for name in sorted(COUNTRY_CODES, key=len, reverse=True):
        if re.match(rf"{re.escape(name)}\b", text, re.I):
            return COUNTRY_CODES[name]
    raise ParseError(f"Unknown country in {text[:40]!r}; extend COUNTRY_CODES")


def parse_wec(html: str, season: int) -> list[OfficialEvent]:
    """Race days from the season strip on fiawec.com/en/season/<season>.

    Each race link is followed by an ISO3 country label and the race day.
    The page also lists next season, the prologue test and repeats every race
    for other layouts, so those entries are ignored or de-duplicated.
    """
    anchors = list(re.finditer(r'href="/en/race/([a-z0-9-]+)"', html))
    events: dict[str, OfficialEvent] = {}
    for index, anchor in enumerate(anchors):
        slug = anchor.group(1)
        if not slug.endswith(f"-{season}") or "prologue" in slug:
            continue
        end = anchors[index + 1].start() if index + 1 < len(anchors) else len(html)
        window = html[anchor.end():min(end, anchor.end() + 1500)]
        country = re.search(r">\s*([A-Z]{3})\s*</span>", window)
        day = re.search(r"<strong[^>]*>\s*(\d{1,2})\s*</strong>\s*<small[^>]*>\s*([A-Za-z]{3})", window)
        if not country or not day:
            continue
        event = OfficialEvent(slug.removesuffix(f"-{season}"), country.group(1),
                              date(season, month_number(day.group(2)), int(day.group(1))))
        previous = events.setdefault(slug, event)
        if previous != event:
            raise ParseError(f"Conflicting WEC entries for {slug}: {previous} / {event}")
    return sorted(events.values(), key=lambda item: item.date)


def parse_fia_feeder(html: str, season: int) -> list[OfficialEvent]:
    """Weekend end dates from fiaformula2.com / fiaformula3.com ``/Calendar``.

    Each round reads ``ROUND 13 [Next Race] Flag of Qatar Lusail Qatar 27 - 29
    Nov`` with the date before or after the flag text.  Short teaser cards
    without a flag repeat some rounds and are skipped.
    """
    text = page_text(html)
    marks = list(re.finditer(r"\bROUND\s+(\d+)\b", text, re.I))
    date_range = re.compile(
        rf"\b(\d{{1,2}})(?:\s+({MONTH_PATTERN}))?\s*[-\u2013]\s*(\d{{1,2}})\s+({MONTH_PATTERN})(?![a-z])", re.I)
    events: dict[int, OfficialEvent] = {}
    for index, mark in enumerate(marks):
        chunk = text[mark.end():marks[index + 1].start() if index + 1 < len(marks) else len(text)]
        flag = re.search(r"\bFlag of\s+(.+)", chunk)
        found = date_range.search(chunk)
        if not flag or not found:
            continue
        number = int(mark.group(1))
        location = re.split(r"\s+(?:\d|Sprint Race|Feature Race)", flag.group(1), maxsplit=1)[0]
        event = OfficialEvent(f"Round {number} {location}".strip(), country_code(flag.group(1)),
                              date(season, month_number(found.group(4)), int(found.group(3))))
        events.setdefault(number, event)
    return [events[number] for number in sorted(events)]


def imsa_series_list(html: str, series: str = "weathertech") -> str | None:
    """The event list of one series on the imsa.com schedule page (since the
    November 2026 redesign it lists WeatherTech, Pilot Challenge and VP Racing
    in tabs), or None for the older single-series layout."""
    tab = re.search(rf'<input\b[^>]*value="{series}"[^>]*data-series-index="(\d+)"', html)
    if tab is None:
        return None
    start = re.search(rf'<ul\b[^>]*data-series-index="{tab.group(1)}"[^>]*>', html)
    if start is None:
        return None
    end = re.search(r'<ul\b[^>]*data-series-index="\d+"[^>]*>', html[start.end():])
    return html[start.end(): start.end() + end.start() if end else len(html)]


def imsa_event_cards(html: str, season: int) -> list[tuple[OfficialEvent, str]] | None:
    """WeatherTech races and their source cards, excluding tests and other years."""
    listing = imsa_series_list(html)
    if listing is None:
        return None
    events: dict[tuple[str, date], tuple[OfficialEvent, str]] = {}
    for article in re.findall(r"<article\b.*?</article>", listing, re.S):
        name = re.search(r"<h3\b[^>]*>(.*?)</h3>", article, re.S)
        if name is None:
            raise ParseError("IMSA event card has no name")
        title = page_text(name.group(1))
        if re.search(r"\b(?:Roar|Test)\b", title, re.I):
            continue
        venue = re.search(r'href="#location".*?</svg>(.*?)</p>', article, re.S)
        days = re.search(r'aria-label="[^"]*?through (\w+) (\d{1,2}), (\d{4})"', article)
        if not (venue and days):
            raise ParseError(f"IMSA event card has no venue or date: {title}")
        day = date(int(days.group(3)), month_number(days.group(1)), int(days.group(2)))
        if day.year != season:
            continue
        event = OfficialEvent(title, venue_key(page_text(venue.group(1)).split(",")[0]), day)
        events.setdefault((event.key, event.date), (event, article))
    return sorted(events.values(), key=lambda item: item[0].date)


def parse_imsa(html: str, season: int) -> list[OfficialEvent]:
    """Race days from the IMSA WeatherTech schedule page, keyed by venue.

    All rounds but one are in the USA, so the venue name is the identity.
    """
    cards = imsa_event_cards(html, season)
    if cards is not None:
        return [event for event, _article in cards]
    text = page_text(html)
    pattern = re.compile(
        rf"(?:Print Schedule|Buy Tickets|Event Details)\s+(?P<name>[^|]+?)\s+"
        rf"(?P<m1>{MONTH_PATTERN})\s+(?P<d1>\d{{1,2}})\s*[-\u2013]\s*(?P<m2>{MONTH_PATTERN})\s+(?P<d2>\d{{1,2}})\s+"
        rf"(?P<venue>.+?)\s+DURATION:", re.I)
    events: dict[tuple[str, date], OfficialEvent] = {}
    for found in pattern.finditer(text):
        name = re.split(r"(?:Print Schedule|Buy Tickets|Event Details)\s+", found.group("name"))[-1].strip()
        if re.search(r"\b(?:Roar|Test)\b", name, re.I):
            continue
        event = OfficialEvent(name, venue_key(found.group("venue")),
                              date(season, month_number(found.group("m2")), int(found.group("d2"))))
        events.setdefault((event.key, event.date), event)
    return sorted(events.values(), key=lambda item: item.date)


def parse_imsa_competitors(html: str, season: int) -> list[OfficialEvent]:
    """Weekend end dates from IMSA's separate WeatherTech competitor calendar."""
    if not re.search(
        rf"<title>\s*{season} IMSA WeatherTech SportsCar Championship Event Information\b", html, re.I
    ):
        raise ParseError(f"expected IMSA WeatherTech competitor schedule for {season}")
    date_range = re.compile(
        rf"{MONTH_PATTERN}\s+\d{{1,2}}\s+to\s+({MONTH_PATTERN})\s+(\d{{1,2}})", re.I
    )
    events: dict[tuple[str, date], OfficialEvent] = {}
    for card in re.split(r'<div\b[^>]*class="event-details"[^>]*>', html)[1:]:
        name = re.search(r'<h3 class="event-name">(.*?)</h3>', card, re.S)
        if not name or not (title := page_text(name.group(1))):
            raise ParseError("IMSA competitor event has no name")
        if re.search(r"\b(?:Roar|Test)\b", title, re.I):
            continue
        days = re.search(r'<span class="event-date">(.*?)</span>', card, re.S)
        location = re.search(r'<span class="event-loc">(.*?)</span>', card, re.S)
        last_day = date_range.fullmatch(page_text(days.group(1))) if days else None
        city = venue_key(page_text(location.group(1)).split(",")[0]) if location else ""
        if not last_day or not city:
            raise ParseError(f"IMSA competitor event has no readable location or date: {title}")
        day = date(season, month_number(last_day.group(1)), int(last_day.group(2)))
        event = OfficialEvent(title, city, day)
        previous = events.setdefault((city, day), event)
        if previous != event:
            raise ParseError(f"conflicting IMSA competitor entries for {city} on {day}")
    if not events:
        raise ParseError("no races found on the IMSA competitor page")
    return sorted(events.values(), key=lambda item: item.date)


def parse_imsa_racingcalendar(html: str, season: int) -> list[OfficialEvent]:
    title = re.search(r"<title>(.*?)</title>", html, re.I | re.S)
    if not title or page_text(title[1]) != f"{season} IMSA WeatherTech SportsCar Championship | RacingCalendar.net":
        raise ParseError(f"expected IMSA {season} on RacingCalendar.net")
    tables = [table for table in re.findall(r"<table\b[^>]*>.*?</table>", html, re.I | re.S)
              if "rc-table-date-td" in table]
    if len(tables) != 1:
        raise ParseError("expected one complete RacingCalendar race table")
    date_range = re.compile(
        rf"(?:\d{{1,2}}(?:\s+{MONTH_PATTERN})?\s*[-\u2013\u2014]\s*)?(\d{{1,2}})\s+({MONTH_PATTERN})",
        re.I,
    )
    events: dict[tuple[str, date], OfficialEvent] = {}
    for row in re.findall(r"<tr\b[^>]*>.*?</tr>", tables[0], re.I | re.S):
        if not re.search(r"<td\b", row, re.I) or re.match(
            r"""<tr\b[^>]*\bid=['"]calendarAdInsideWrapper['"]""", row
        ):
            continue
        days = re.search(r"""<td\b[^>]*class=['"]rc-table-date-td['"][^>]*>(.*?)</td>""", row, re.S)
        circuit = re.search(r"""<a\b[^>]*href=['"]/circuit/[^'"]+['"][^>]*>(.*?)</a>""", row, re.S)
        name = re.search(r"""<span\b[^>]*class=['"]eventname['"][^>]*>(.*?)</span>""", row, re.S)
        last_day = date_range.fullmatch(page_text(days[1])) if days else None
        key = venue_key(page_text(circuit[1])) if circuit else ""
        event_name = page_text(name[1]) if name else ""
        if not last_day or not key or not event_name:
            raise ParseError("RacingCalendar race row has no readable date, circuit or name")
        day = date(season, month_number(last_day[2]), int(last_day[1]))
        if (key, day) in events:
            raise ParseError(f"duplicate RacingCalendar entry for {key} on {day}")
        events[key, day] = OfficialEvent(event_name, key, day)
    if not events:
        raise ParseError("no races found on RacingCalendar.net")
    return sorted(events.values(), key=lambda item: item.date)


WIKI_COLUMNS = {
    "round": {"rnd", "round", "rd"},
    "race": {"race", "event", "racename"},
    "circuit": {"circuit", "track", "venue"},
    "date": {"date", "dates", "racedate"},
    "length": {"length", "duration", "racelength"},
}
WIKI_MONTH = (r"January|February|March|April|May|June|July|August|September|October|November|December"
              r"|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec")


def wiki_cell_text(html: str) -> str:
    """Visible cell text without footnote markers, styles or hidden sort keys."""
    html = re.sub(r"<(sup|style|script)\b.*?</\1\s*>", " ", html, flags=re.S | re.I)
    html = re.sub(r'<(\w+)\b[^>]*\bstyle="[^"]*display:\s*none[^"]*"[^>]*>.*?</\1\s*>', " ", html,
                  flags=re.S | re.I)
    return page_text(html)


def wiki_span(attributes: str, name: str) -> int:
    found = re.search(rf"""\b{name}\s*=\s*["']?(\d+)""", attributes, re.I)
    return min(int(found.group(1)), 50) if found and int(found.group(1)) > 0 else 1


def wiki_table_rows(table: str) -> list[tuple[bool, list[str]]]:
    """(header row, cell texts) for every row, with row and column spans expanded."""
    rows = []
    carried: dict[int, tuple[str, int]] = {}
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr\s*>", table, re.S | re.I):
        cells: list[str] = []
        tags: list[str] = []
        for found in [*re.finditer(r"<(t[hd])\b([^>]*)>(.*?)</\1\s*>", row, re.S | re.I), None]:
            while len(cells) in carried:
                text, remaining = carried.pop(len(cells))
                if remaining > 1:
                    carried[len(cells)] = (text, remaining - 1)
                cells.append(text)
            if found is None:
                break
            tag, attributes, inner = found.groups()
            tags.append(tag.lower())
            text = wiki_cell_text(inner)
            rowspan = wiki_span(attributes, "rowspan")
            for _ in range(wiki_span(attributes, "colspan")):
                if rowspan > 1:
                    carried[len(cells)] = (text, rowspan - 1)
                cells.append(text)
        if cells:
            rows.append((bool(tags) and all(tag == "th" for tag in tags), cells))
    return rows


def wiki_race_day(text: str, season: int) -> date:
    """Last day of a Wikipedia date cell: "January 30/31", "30–31 January",
    "July 29 – August 1" or "29 July – 1 August"."""
    tokens = [("month", month_number(month)) if month else ("day", int(day)) for month, day in
              re.findall(rf"\b({WIKI_MONTH})\b|\b(\d{{1,2}})(?:st|nd|rd|th)?\b", text, re.I)]
    if tokens and tokens[-1][0] == "month":
        month: int | None = tokens[-1][1]
        day = next((value for kind, value in reversed(tokens) if kind == "day"), None)
    else:
        day = tokens[-1][1] if tokens else None
        month = next((value for kind, value in reversed(tokens) if kind == "month"), None)
    if month is None or day is None:
        raise ParseError(f"unreadable Wikipedia race date {text!r}")
    try:
        return date(season, month, day)
    except ValueError as error:
        raise ParseError(f"invalid Wikipedia race date {text!r}") from error


def wiki_schedule_races(rows: list[tuple[bool, list[str]]], column: dict[str, int | None],
                        season: int) -> list[tuple[OfficialEvent, str]]:
    """Championship races of a schedule table and the text of their Length cell."""
    def cell(cells: list[str], role: str) -> str:
        index = column[role]
        return cells[index] if index is not None and index < len(cells) else ""

    races: dict[tuple[str, date], tuple[OfficialEvent, str]] = {}
    for header, cells in rows:
        if header or (column["round"] is not None and not cell(cells, "round").isdigit()):
            continue  # headings, non-championship rounds and notes
        name = cell(cells, "race") or cell(cells, "circuit")
        when = cell(cells, "date")
        if re.search(r"\b(?:Roar|Test)\b", name, re.I) or re.search(r"cancel", f"{name} {when}", re.I):
            continue
        key = venue_key(cell(cells, "circuit"))
        if not key:
            raise ParseError(f"Wikipedia schedule row has no circuit: {name}")
        day = wiki_race_day(when, season)
        if (key, day) in races:
            raise ParseError(f"duplicate Wikipedia schedule entry for {key} on {day}")
        races[key, day] = (OfficialEvent(name, key, day), cell(cells, "length"))
    if not races:
        raise ParseError("no races in the Wikipedia schedule table")
    return sorted(races.values(), key=lambda item: item[0].date)


def imsa_wikipedia_schedule(document: str, season: int) -> list[tuple[OfficialEvent, str]]:
    """Races (keyed by circuit like the official schedule page) and their
    length text from the Schedule table of the English Wikipedia season
    article (MediaWiki parse API)."""
    try:
        payload = json.loads(document)
    except ValueError as error:
        raise ParseError("Wikipedia API did not return JSON") from error
    article = payload.get("parse") if isinstance(payload, dict) else None
    if not isinstance(article, dict):
        error = payload.get("error") if isinstance(payload, dict) else None
        code = error.get("code") if isinstance(error, dict) else None
        raise ParseError(f"no Wikipedia article for IMSA {season} ({code or 'unexpected response'})")
    title = str(article.get("title", ""))
    if not re.fullmatch(rf"{season} IMSA (?:WeatherTech )?SportsCar Championship", title):
        raise ParseError(f"expected the {season} IMSA SportsCar Championship article, got {title!r}")
    html = str(article.get("text", ""))
    headings = list(re.finditer(r"<h2\b[^>]*>(.*?)</h2\s*>", html, re.S | re.I))
    section = next((html[heading.end():headings[index + 1].start() if index + 1 < len(headings) else len(html)]
                    for index, heading in enumerate(headings)
                    if page_text(heading.group(1)).lower() in ("schedule", "calendar")), None)
    if section is None:
        raise ParseError("Wikipedia article has no Schedule section")
    for table in re.findall(r"<table\b[^>]*\bwikitable\b[^>]*>(.*?)</table\s*>", section, re.S | re.I):
        rows = wiki_table_rows(table)
        header = next((cells for is_header, cells in rows if is_header), [])
        names = [re.sub(r"[^a-z]", "", cell.lower()) for cell in header]
        column = {role: next((index for index, name in enumerate(names) if name in options), None)
                  for role, options in WIKI_COLUMNS.items()}
        if column["circuit"] is not None and column["date"] is not None:
            return wiki_schedule_races(rows, column, season)
    raise ParseError("Wikipedia Schedule section has no table with Circuit and Date columns")


def parse_imsa_wikipedia(document: str, season: int) -> list[OfficialEvent]:
    """Race days from the Wikipedia season article (see ``imsa_wikipedia_schedule``)."""
    return [event for event, _length in imsa_wikipedia_schedule(document, season)]


@dataclass(frozen=True)
class IndyRace:
    """One race on the official INDYCAR or INDY NXT schedule."""
    url: str  # event page, as linked (relative or absolute)
    title: str
    track: str
    city: str
    region: str
    start: datetime  # UTC; noon Eastern while the time is not announced
    time_tbc: bool


def indy_card_field(card: str, name: str) -> str:
    found = re.search(rf'class="event-card-{name}">(.*?)</', card, re.S)
    return page_text(found.group(1)) if found else ""


def indy_races(html: str, season: int) -> list[IndyRace]:
    """Races on ``indycar.com`` / ``indynxt.com`` ``/Schedule?year=<season>``.

    The page shows the current season when ``year`` has no schedule yet, so
    the selected season is checked. The race cards follow the season filter;
    the "next race" card repeats a race and is de-duplicated by its link.
    """
    selected = re.search(r'href="\?year=(\d{4})"[^>]*aria-selected="true"', html)
    if selected is None or int(selected.group(1)) != season:
        raise SeasonNotShown(f"the schedule page does not show the {season} season")
    listing = html.find('data-tab-category="schedule"')
    if listing < 0:
        raise ParseError("no schedule list on the page")
    zone = ZoneInfo(INDY_TIME_ZONE)
    races: dict[str, IndyRace] = {}
    for card in re.split(r'<div class="event-card(?=[ "])', html[listing:])[1:]:
        link = re.search(
            r'href="((?:https://www\.indy(?:car|nxt)\.com)?/Schedule/(\d{4})/[^"?#]+)"[^>]*class="event-card-link"', card)
        if link and int(link.group(2)) != season:
            continue
        title, track = indy_card_field(card, "title"), indy_card_field(card, "track-name")
        day = re.fullmatch(rf"({MONTH_PATTERN})\s+(\d{{1,2}})", indy_card_field(card, "header-date"))
        city, _, region = indy_card_field(card, "track-location").partition(",")
        if not (title and track and day and city.strip() and region.strip()):
            raise ParseError(f"schedule card without date, track or location: {title or track or card[:80]!r}")
        when = date(season, month_number(day.group(1)), int(day.group(2)))
        time_text = indy_card_field(card, "header-time")
        clock = re.fullmatch(r"(\d{1,2}):(\d{2})\s*([AP])\.?M\.?\s*ET", time_text, re.I)
        if clock:
            hour, minute = int(clock.group(1)) % 12 + (12 if clock.group(3).upper() == "P" else 0), int(clock.group(2))
        elif re.fullmatch(r"(?:TB[ACD])?", time_text, re.I):
            hour, minute = 12, 0
        else:
            raise ParseError(f"unexpected race time {time_text!r} for {title}")
        start = datetime(when.year, when.month, when.day, hour, minute, tzinfo=zone).astimezone(timezone.utc)
        url = link.group(1) if link else ""
        race = IndyRace(url, title, track, city.strip(), region.strip(), start, clock is None)
        races.setdefault(url or f"{when}|{track}|{title}", race)
    if not races:
        raise ParseError(f"no races on the {season} schedule page")
    return sorted(races.values(), key=lambda race: race.start)


def parse_indy(html: str, season: int) -> list[OfficialEvent]:
    """Race days (UTC) from the official schedule, keyed by the venue's city."""
    return [OfficialEvent(race.title, venue_key(race.city), race.start.date()) for race in indy_races(html, season)]


def country_key(event: dict) -> str:
    return event["circuit"]["countryCode"]


def circuit_key(event: dict) -> str:
    return venue_key(event["circuit"]["name"])


def locality_key(event: dict) -> str:
    return venue_key(event["circuit"].get("locality", ""))


@dataclass(frozen=True)
class Reference:
    """A schedule our calendar can be compared with."""
    name: str
    url: str
    parse: Callable[[str, int], list[OfficialEvent]]
    key: Callable[[dict], str]
    official: bool


SOURCES = {
    "wec": Source("wec", "FIA WEC", "https://www.fiawec.com/en/season/{season}", parse_wec, country_key),
    "f2": Source("f2", "FIA Formula 2", "https://www.fiaformula2.com/en/racing/{season}", parse_fia_feeder,
                 country_key),
    "f3": Source("f3", "FIA Formula 3", "https://www.fiaformula3.com/en/racing/{season}", parse_fia_feeder,
                 country_key),
    "imsa": Source("imsa", "IMSA WeatherTech",
                   "https://www.imsa.com/{season}/schedule", parse_imsa, circuit_key),
    "indycar": Source("indycar", "INDYCAR", INDY_SCHEDULE_URLS["indycar"], parse_indy, locality_key),
    "indynxt": Source("indynxt", "INDY NXT", INDY_SCHEDULE_URLS["indynxt"], parse_indy, locality_key),
}
# Tried in order when the official schedule page cannot be read or parsed.
# Unofficial backups are only compared with; they never change app data.
BACKUPS = {
    "imsa": (
        Reference("IMSA competitor page", IMSA_COMPETITORS_URL, parse_imsa_competitors, locality_key,
                  official=True),
        Reference("Wikipedia", IMSA_WIKIPEDIA_URL, parse_imsa_wikipedia, circuit_key, official=False),
        Reference("RacingCalendar.net", IMSA_RACINGCALENDAR_URL, parse_imsa_racingcalendar, circuit_key,
                  official=False),
    ),
}


def utc_date(value: str) -> date:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).date()


def calendar_events(calendar: list[dict], key: Callable[[dict], str]) -> list[CalendarEvent]:
    """Our events with the UTC date of their final session (race day)."""
    events = []
    for event in calendar:
        sessions = [session for session in event.get("sessions", []) if session.get("startTimeUtc")]
        if not sessions:
            continue
        final = max(utc_date(session["startTimeUtc"]) for session in sessions)
        events.append(CalendarEvent(event["name"], key(event), final, bool(event.get("cancelled"))))
    return events


def compare(ours: list[CalendarEvent], official: list[OfficialEvent], today: date,
            tolerance_days: int = 1, *, reference: str = "official") -> list[str]:
    """Upcoming differences between our calendar and the reference schedule.

    Events are paired by identity key (country or venue) and the closest date
    within ``PAIRING_WINDOW_DAYS``; position in the list is never used.  Only
    pairs where either side is still upcoming are reported.
    """
    horizon = today - timedelta(days=1)
    active = [event for event in ours if not event.cancelled]
    candidates = sorted(
        (abs((mine.date - theirs.date).days), mine_index, theirs_index)
        for mine_index, mine in enumerate(active)
        for theirs_index, theirs in enumerate(official)
        if mine.key == theirs.key and abs((mine.date - theirs.date).days) <= PAIRING_WINDOW_DAYS
    )
    paired_ours: dict[int, int] = {}
    paired_official: set[int] = set()
    for _, mine_index, theirs_index in candidates:
        if mine_index not in paired_ours and theirs_index not in paired_official:
            paired_ours[mine_index] = theirs_index
            paired_official.add(theirs_index)

    differences = []
    for mine_index, mine in enumerate(active):
        theirs_index = paired_ours.get(mine_index)
        if theirs_index is None:
            if mine.date >= horizon:
                differences.append(
                    f"{mine.name} ({mine.key}, {mine.date.isoformat()}) is no longer on the {reference} "
                    "schedule (cancelled or moved)")
            continue
        theirs = official[theirs_index]
        if (mine.date >= horizon or theirs.date >= horizon) and \
                abs((mine.date - theirs.date).days) > tolerance_days:
            differences.append(
                f"{mine.name} ({mine.key}): our race day {mine.date.isoformat()}, "
                f"{reference} {theirs.date.isoformat()} ({theirs.name})")
    for theirs_index, theirs in enumerate(official):
        if theirs_index not in paired_official and theirs.date >= horizon:
            differences.append(
                f"{reference[:1].upper() + reference[1:]} event "
                f"{theirs.name} ({theirs.key}, {theirs.date.isoformat()}) is missing "
                "from our calendar (new or moved)")
    return differences


def latest_season(data_root: Path, series: str) -> int | None:
    years = [int(path.name) for path in (data_root / series).glob("[0-9][0-9][0-9][0-9]")
             if (path / "calendar.json").is_file()]
    return max(years) if years else None


def load_calendar(data_root: Path, series: str, season: int) -> list[dict]:
    path = data_root / series / str(season) / "calendar.json"
    return json.loads(path.read_text(encoding="utf-8"))["data"]


def fetch_page(url: str) -> str:
    page = read(url, HEADERS, timeout=30, attempts=3).decode("utf-8", "replace")
    if BOT_CHECK_TITLE.search(page):
        raise SourceUnavailable("bot-protection page instead of the schedule")
    return page


def unavailable(error: BaseException | None) -> bool:
    """Whether a failed request means the source is unreachable or blocks this
    network (worth retrying tomorrow) rather than that the page changed."""
    for _ in range(10):
        if error is None:
            return False
        if isinstance(error, HTTPError):
            return error.code in UNAVAILABLE_HTTP_STATUS or error.code >= 500
        if isinstance(error, (SourceUnavailable, OSError, http.client.HTTPException)):
            return True
        error = error.__cause__
    return False


def describe(url: str, error: BaseException) -> str:
    text = str(error) or type(error).__name__
    return text if url in text else f"{url}: {text}"


@dataclass
class Report:
    differences: dict[str, list[str]]
    failures: dict[str, str]
    notes: list[str]
    unofficial: dict[str, str] = field(default_factory=dict)
    # Every source was unreachable or blocked; a failure only once stale.
    unverified: dict[str, str] = field(default_factory=dict)
    # Needs a human, but the calendars that were checked are correct.
    notices: list[str] = field(default_factory=list)
    unverified_since: dict[str, str] = field(default_factory=dict)

    @property
    def exit_code(self) -> int:
        if any(self.differences.values()):
            return 1
        return 2 if self.failures else 0

    @property
    def needs_attention(self) -> bool:
        """Whether the tracking issue must be open. Unreachable sources and
        matching unofficial comparisons are warnings on the run only."""
        return bool(any(self.differences.values()) or self.failures or self.notices)

    def track_unverified(self, previous: dict[str, str], today: date) -> None:
        """Keep the first unverified day from the previous run and fail calendars
        that stayed unverified for ``STALE_AFTER_DAYS`` days."""
        for label, detail in list(self.unverified.items()):
            try:
                since = min(date.fromisoformat(previous[label]), today)
            except (KeyError, TypeError, ValueError):
                since = today
            self.unverified_since[label] = since.isoformat()
            if (today - since).days >= STALE_AFTER_DAYS:
                del self.unverified[label]
                self.failures[label] = f"not verified since {since.isoformat()}: {detail}"

    def render(self) -> str:
        lines = []
        for label, items in self.differences.items():
            if items:
                qualifier = " (unofficial)" if label in self.unofficial else ""
                lines.append(f"### {label}: differences{qualifier}")
                lines.extend(f"- {item}" for item in items)
        if self.failures:
            lines.append("### Could not be checked")
            lines.extend(f"- {label}: {error}" for label, error in self.failures.items())
        if self.unverified:
            lines.append("### Not verified (sources unreachable or blocked)")
            for label, detail in self.unverified.items():
                since = self.unverified_since.get(label)
                lines.append(f"- {label}" + (f" (since {since})" if since else "") + f": {detail}")
        matched = [label for label, items in self.differences.items() if not items and label not in self.unofficial]
        if matched:
            lines.append("### Matching the official schedule")
            lines.extend(f"- {label}" for label in matched)
        if self.unofficial:
            lines.append("### Unofficial comparison (official sources unavailable)")
            for label, detail in self.unofficial.items():
                outcome = "differences found" if self.differences.get(label) else "no differences"
                lines.append(f"- {label}: {outcome}. {detail}")
        if self.notices:
            lines.append("### Needs attention")
            lines.extend(f"- {notice}" for notice in self.notices)
        if self.notes:
            lines.append("### Notes")
            lines.extend(f"- {note}" for note in self.notes)
        return "\n".join(lines)


# Series whose next-season calendar is imported automatically once announced:
# scripts/fetch_next_season.py (F1, WEC, INDYCAR, INDY NXT) and
# scripts/fetch_feeder_data.py (F2, F3). IMSA stays checked: its importer
# accepts only known venues and, while imsa.com blocks GitHub's runners,
# depends on the Wikipedia backup, so a missing season is still reported.
AUTO_NEXT_SEASON = {"f1", "wec", "f2", "f3", "indycar", "indynxt"}


def page_season(html: str) -> int | None:
    """Season named in a page title ("F2 Calendar 2026"), if any."""
    title = re.search(r"<title>([^<]*)</title>", html, re.I)
    years = re.findall(r"\b(20\d\d)\b", title.group(1)) if title else []
    return int(years[-1]) if years else None


def seasons_to_check(data_root: Path, series: str, today: date) -> list[int]:
    """Every season that still has upcoming events (the running one and an
    announced next one). Completed seasons may no longer have an official page."""
    years = sorted(int(path.name) for path in (data_root / series).glob("[0-9][0-9][0-9][0-9]")
                   if (path / "calendar.json").is_file())
    active = [
        year for year in years
        if any(event.date >= today - timedelta(days=1)
               for event in calendar_events(load_calendar(data_root, series, year), lambda event: ""))
    ]
    return active


def check_season(data_root: Path, source: Source, season: int, today: date,
                 fetch: Callable[[str], str], report: Report) -> None:
    """Compare one season with the first reference that can be read and parsed."""
    label = f"{source.label} {season}"
    primary = Reference("official schedule page", source.url, source.parse, source.key, official=True)
    failed: list[str] = []
    primary_error: Exception | None = None
    for reference in (primary, *BACKUPS.get(source.series, ())):
        url = reference.url.format(season=season)
        try:
            html = fetch(url)
            shown = page_season(html) if reference is primary else None
            if shown is not None and shown != season:
                raise ParseError(f"official page shows {shown}, expected {season}")
            published = reference.parse(html, season)
            if not published:
                raise ParseError("no events found on the page")
            ours = calendar_events(load_calendar(data_root, source.series, season), reference.key)
        except Exception as error:  # noqa: BLE001 - every failure must be reported, never "no changes"
            failed.append(describe(url, error))
            if reference is primary:
                primary_error = error
            continue
        report.differences[label] = compare(ours, published, today, source.tolerance_days,
                                            reference="official" if reference.official else reference.name)
        if reference is not primary:
            used = f"compared {reference.name} race dates at {url} ({len(published)} found)"
            if reference.official:
                report.notes.append(f"{label}: {used}. Failed: {'; '.join(failed)}")
            else:
                report.unofficial[label] = f"{used[:1].upper()}{used[1:]}. Failed: {'; '.join(failed)}"
            if not unavailable(primary_error):
                report.notices.append(f"{label}: the official page could not be parsed ({failed[0]}); "
                                      "update its parser in scripts/check_schedules.py")
        return
    if unavailable(primary_error):
        report.unverified[label] = "; ".join(failed)
    else:
        report.failures[label] = "; ".join(failed)


def run_checks(data_root: Path, today: date, fetch: Callable[[str], str] = fetch_page) -> Report:
    report = Report({}, {}, [])
    for series, source in SOURCES.items():
        latest = latest_season(data_root, series)
        if latest is None:
            report.failures[source.label] = f"no calendar under {data_root / series}"
            continue
        if not load_calendar(data_root, series, latest):
            report.failures[f"{source.label} {latest}"] = "empty local calendar"
            continue
        seasons = seasons_to_check(data_root, series, today)
        if not seasons:
            report.notes.append(f"{series} {latest}: season complete, nothing to check")
        for season in seasons:
            check_season(data_root, source, season, today, fetch, report)
        check_next_season(data_root, series, source, latest, fetch, report)
    return report


def check_next_season(data_root: Path, series: str, source: Source, latest: int,
                      fetch: Callable[[str], str], report: Report) -> None:
    """Report an announced next-season calendar that is not in data/ yet."""
    upcoming = latest + 1
    if series in AUTO_NEXT_SEASON or (data_root / series / str(upcoming) / "calendar.json").is_file():
        return
    primary = Reference("official schedule page", source.url, source.parse, source.key, official=True)
    for reference in (primary, *BACKUPS.get(series, ())):
        url = reference.url.format(season=upcoming)
        try:
            html = fetch(url)
            if reference is primary and page_season(html) not in (
                    upcoming, None if "{season}" in source.url else -1):
                continue
            events = reference.parse(html, upcoming)
        except Exception:  # noqa: BLE001 - not announced yet (or this source is unavailable)
            continue
        if len(events) >= 3:
            where = "the official calendar" if reference.official else f"the calendar (per {reference.name})"
            report.notices.append(
                f"{source.label} {upcoming}: {where} ({len(events)} events) is published at {url}; "
                f"add data/{series}/{upcoming}/calendar.json"
            )
            return


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True, timeout=120).stdout


def find_issue() -> dict | None:
    """The tracking issue: the open one, else the newest closed one (it keeps
    the state while nothing needs attention)."""
    issues = json.loads(gh("issue", "list", "--state", "all", "--limit", "500",
                           "--json", "number,title,body,state"))
    tracked = [issue for issue in issues if issue.get("title") == ISSUE_TITLE]
    return max(tracked, key=lambda issue: (issue.get("state") == "OPEN", issue["number"]), default=None)


def issue_state(issue: dict | None) -> dict[str, str]:
    """First unverified day per calendar, as stored in the tracking issue."""
    found = STATE_MARKER.findall((issue or {}).get("body") or "")
    try:
        since = json.loads(found[-1])["unverifiedSince"] if found else {}
    except (KeyError, TypeError, ValueError):
        return {}
    return {str(label): str(day) for label, day in since.items()} if isinstance(since, dict) else {}


def issue_body(report: Report) -> str:
    state = json.dumps({"unverifiedSince": report.unverified_since}, sort_keys=True)
    # Event names come from external pages; never let them mention users.
    text = report.render().replace("@", "@\u2060")
    return ("The daily official schedule check (`scripts/check_schedules.py`) reported:\n\n"
            f"{text}\n\n<!-- schedule-check-state: {state} -->\n")


def sync_github_issue(report: Report, existing: dict | None) -> None:
    """Open (or reopen) the issue only when something needs attention; the
    state of unverified calendars is kept even in the closed issue."""
    body = issue_body(report)
    if existing is None:
        if report.needs_attention:
            print(gh("issue", "create", "--title", ISSUE_TITLE, "--body", body).strip())
        return
    number = str(existing["number"])
    is_open = existing.get("state", "OPEN") == "OPEN"
    if (existing.get("body") or "").strip() != body.strip():
        gh("issue", "edit", number, "--body", body)
        print(f"Updated issue #{number}")
    if report.needs_attention and not is_open:
        gh("issue", "reopen", number)
        print(f"Reopened issue #{number}")
    elif not report.needs_attention and is_open:
        gh("issue", "close", number, "--comment",
           "Nothing needs attention any more; the latest report is in the issue description.")
        print(f"Closed issue #{number}")


def gh_error(error: Exception) -> str:
    stderr = getattr(error, "stderr", None)
    return f"{error} {stderr.strip()}" if isinstance(stderr, str) and stderr.strip() else str(error)


def annotate(level: str, title: str, message: str) -> None:
    """GitHub Actions workflow command shown on the run page."""
    def escape(value: str) -> str:
        return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")

    print(f"::{level} title={escape(title).replace(':', '%3A').replace(',', '%2C')}::{escape(message)}")


def annotate_report(report: Report) -> None:
    for label, items in report.differences.items():
        if items:
            annotate("error", f"{label} schedule changed", "\n".join(items))
    for label, error in report.failures.items():
        annotate("error", f"{label} not checked", error)
    for label, detail in report.unverified.items():
        annotate("warning", f"{label} not verified today", detail)
    for label, detail in report.unofficial.items():
        annotate("warning", f"{label} compared with an unofficial source", detail)
    for notice in report.notices:
        annotate("warning", "Schedule check needs attention", notice)


def write_step_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(f"## Official schedule check\n\n{text}\n")
    except OSError as error:
        annotate("warning", "Step summary not written", str(error))


def outcome(report: Report) -> str:
    if report.exit_code == 1:
        return "Differences found."
    if report.exit_code == 2:
        return "Some calendars could not be checked."
    if report.notices:
        return "No differences found; see 'Needs attention'."
    if report.unverified:
        return "No differences found, but some calendars could not be verified today (sources unreachable)."
    if report.unofficial:
        return "No differences found, but some calendars could only be compared with unofficial sources."
    return "All checked calendars match the official schedules."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-root", type=Path, default=ROOT / "data")
    parser.add_argument("--today", type=date.fromisoformat, default=datetime.now(timezone.utc).date())
    parser.add_argument("--github-issue", action="store_true",
                        help="open/update/close the tracking issue when running in GitHub Actions")
    args = parser.parse_args(argv)
    report = run_checks(args.data_root, args.today)
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    sync = args.github_issue and in_actions
    if args.github_issue and not in_actions:
        print("--github-issue ignored outside GitHub Actions")
    issue = None
    if sync:
        try:
            issue = find_issue()
        except Exception as error:  # noqa: BLE001 - the tracking issue must never change the result
            # Without the stored state the issue is left alone rather than reset.
            sync = False
            annotate("warning", "Tracking issue not read", gh_error(error))
    report.track_unverified(issue_state(issue), args.today)
    text = report.render()
    print(text)
    print(outcome(report))
    if in_actions:
        annotate_report(report)
        write_step_summary(text)
    if sync:
        try:
            sync_github_issue(report, issue)
        except Exception as error:  # noqa: BLE001 - the tracking issue must never change the result
            annotate("warning", "Tracking issue not updated", gh_error(error))
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
