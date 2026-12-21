"""Publish next-season calendars as soon as the organisers announce them.

The regular importers produce the season that is running. Before the next
season starts, its official calendar is often already published (F1, FIA
WEC, IMSA, INDYCAR and INDY NXT announce it during the current season). This
importer writes those calendars to ``data/<series>/<next season>/`` so the app
can show them; the regular importer takes the folder over once the season has
started. (F2 and F3 are imported by ``fetch_feeder_data.py``.)

Times that the organisers have not confirmed are marked ``timeTbc``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

from fetch_data import slugify, write_json
from fetch_wec_results import RACE_PAGE_ALIASES, official_timetable
from check_schedules import (
    COUNTRY_CODES, IMSA_WIKIPEDIA_URL, SOURCES, IndyRace, ParseError, SeasonNotShown, circuit_key, fetch_page,
    imsa_event_cards, imsa_wikipedia_schedule, indy_races, page_text, parse_wec, unavailable, venue_key,
)
from http_retry import read
from seasons import results_season

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "official-next-season-calendar"
# A calendar taken from the Wikipedia backup while the organiser's page is
# blocked; this importer still manages (and later replaces) it.
BACKUP_SOURCE = "wikipedia-next-season-calendar"
IMSA_WIKIPEDIA_ARTICLE = "https://en.wikipedia.org/wiki/{season}_IMSA_SportsCar_Championship"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; SecarCalendar/1.0; +https://github.com/SoY256/MotorSport-Calendar)"}

F1_SESSION_TYPES = {
    "Practice 1": ("FP1", 60),
    "Practice 2": ("FP2", 60),
    "Practice 3": ("FP3", 60),
    "Sprint Qualifying": ("SQ", 45),
    "Sprint": ("SPRINT", 60),
    "Qualifying": ("Q", 60),
    "Race": ("R", 120),
}
# Venues new to the calendar (others reuse the previous season's circuit).
F1_NEW_CIRCUITS = {
    "bahrain": ("Bahrain Grand Prix", "Bahrain International Circuit", "Sakhir", "Bahrain", "BHR"),
    "brazil": ("São Paulo Grand Prix", "Autódromo José Carlos Pace", "São Paulo", "Brazil", "BRA"),
    "mexico": ("Mexico City Grand Prix", "Autódromo Hermanos Rodríguez", "Mexico City", "Mexico", "MEX"),
    "portugal": ("Portuguese Grand Prix", "Algarve International Circuit", "Portimão", "Portugal", "PRT"),
    "turkey": ("Turkish Grand Prix", "Istanbul Park", "Istanbul", "Turkey", "TUR"),
}
WEC_NEW_EVENTS = {
    "qatar": ("Qatar 1812 km", "Lusail International Circuit", "Lusail", "Qatar", "QAT"),
    "silverstone": ("6 Hours of Silverstone", "Silverstone Circuit", "Silverstone", "United Kingdom", "GBR"),
    "bahrain": ("8 Hours of Bahrain", "Bahrain International Circuit", "Sakhir", "Bahrain", "BHR"),
}
WEC_RACE_MINUTES = {"24-hours": 1440, "8-hours": 480, "1812km": 600}
US_STATES = frozenset({
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
    "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky",
    "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota", "Mississippi",
    "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico",
    "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania",
    "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont",
    "Virginia", "Washington", "West Virginia", "Wisconsin", "Wyoming", "D.C.", "DC", "District of Columbia",
})
CANADIAN_PROVINCES = frozenset({
    "Alberta", "British Columbia", "Manitoba", "New Brunswick", "Newfoundland and Labrador",
    "Nova Scotia", "Ontario", "Prince Edward Island", "Quebec", "Québec", "Saskatchewan",
})
# INDYCAR and INDY NXT share venues; each also learns the other's circuit names.
IDENTITY_SERIES = {"indycar": ("indycar", "indynxt"), "indynxt": ("indynxt", "indycar")}


def get(url: str) -> str:
    return read(url, HEADERS, timeout=40, attempts=3).decode("utf-8", "replace")


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def document(data, url: str, updated: str, source: str = SOURCE) -> dict:
    return {"schemaVersion": 1, "lastSuccessfulUpdate": updated, "source": {"name": source, "url": url}, "data": data}


def managed_by_us(folder: Path) -> bool:
    """A season folder may be (re)written only if this importer created it."""
    calendar = folder / "calendar.json"
    if not calendar.is_file():
        return True
    try:
        return json.loads(calendar.read_text(encoding="utf-8"))["source"]["name"] in (SOURCE, BACKUP_SOURCE)
    except (KeyError, ValueError):
        return False


def circuit(name: str, locality: str, country: str, code: str) -> dict:
    return {"id": slugify(name), "name": name, "locality": locality, "country": country, "countryCode": code}


def previous_events(series_root: Path, season: int) -> list[dict]:
    path = series_root / str(season - 1) / "calendar.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))["data"]
    except (FileNotFoundError, KeyError, ValueError):
        return []


# --------------------------------------------------------------------------
# Formula 1 (formula1.com race hub pages)
# --------------------------------------------------------------------------


def f1_event(season: int, slug: str, page: str, previous: list[dict]) -> dict | None:
    blocks = re.findall(r'<script type="application/ld\+json">([\s\S]*?)</script>', page)
    data = next((json.loads(block) for block in blocks if '"subEvent"' in block), None)
    if not data:
        return None
    sessions_ld = data.get("subEvent", [])
    race = next((item for item in sessions_ld if item["name"].startswith("Race - ")), None)
    if race is None:
        return None
    name = race["name"].split(" - ", 1)[1].strip()
    visible = re.sub(r"<[^>]+>", " ", re.sub(r"<script[\s\S]*?</script>", " ", page))
    # Until the organiser confirms the timetable every time reads "TBC" and
    # the session list is a placeholder: keep only the race day.
    confirmed = "TBC" not in visible
    sessions = []
    for item in sessions_ld:
        label = item["name"].split(" - ", 1)[0].strip()
        if label not in F1_SESSION_TYPES or (not confirmed and label != "Race"):
            continue
        kind, minutes = F1_SESSION_TYPES[label]
        start = datetime.fromisoformat(item["startDate"].replace("Z", "+00:00"))
        session = {"type": kind, "name": label, "startTimeUtc": iso(start), "cancelled": False, "durationMinutes": minutes}
        if not confirmed:
            session["timeTbc"] = True
        sessions.append(session)
    location = data.get("location", {}).get("name", "")
    known = next((event for event in previous if event["name"] == name), None)
    if slug == "spain":
        madrid = "madrid" in location.lower()
        known = next(
            (event for event in previous if (event["circuit"]["name"] == "Madring") == madrid
             and event["circuit"]["countryCode"] == "ESP"),
            known,
        )
    if known:
        venue = {key: known["circuit"][key] for key in ("id", "name", "locality", "country", "countryCode")}
        name = known["name"] if slug != "spain" else name
    elif slug in F1_NEW_CIRCUITS:
        event_name, *details = F1_NEW_CIRCUITS[slug]
        name = name or event_name
        venue = circuit(*details)
    else:
        print(f"f1 {season} {slug}: unknown circuit, skipped", file=sys.stderr)
        return None
    return {"name": name, "circuit": venue, "sessions": sessions, "url": f"https://www.formula1.com/en/racing/{season}/{slug}"}


def f1_calendar(season: int, previous: list[dict]) -> list[dict]:
    hub = get(f"https://www.formula1.com/en/racing/{season}")
    slugs = sorted({slug for slug in re.findall(rf'href="/en/racing/{season}/([a-z0-9-]+)"', hub) if "testing" not in slug})
    if len(slugs) < 10:
        return []
    with ThreadPoolExecutor(max_workers=6) as pool:
        pages = dict(zip(slugs, pool.map(lambda slug: get(f"https://www.formula1.com/en/racing/{season}/{slug}"), slugs)))
    events = [event for slug in slugs if (event := f1_event(season, slug, pages[slug], previous))]
    return sorted(events, key=lambda event: event["sessions"][-1]["startTimeUtc"])


# --------------------------------------------------------------------------
# FIA WEC (fiawec.com season and race pages)
# --------------------------------------------------------------------------


def wec_calendar(season: int, previous: list[dict]) -> list[dict]:
    overview = get(f"https://www.fiawec.com/en/season/{season}")
    paths = sorted({
        path for path in re.findall(rf'href="(/en/race/[a-z0-9-]+-{season})"', overview) if "prologue" not in path
    })
    if len(paths) < 4:
        return []
    by_alias = {alias: name for name, alias in RACE_PAGE_ALIASES.items()}
    race_days = {event.name: event.date for event in parse_wec(overview, season)}
    events = []
    for path in paths:
        slug = path.rsplit("/", 1)[1].removesuffix(f"-{season}")
        page = get("https://www.fiawec.com" + path)
        sessions = official_timetable(page)
        if sum(1 for item in sessions if item["type"] == "R") != 1:
            day = race_days.get(slug)
            if day is None:
                continue
            # Race day announced, timetable not yet published.
            sessions = [{
                "type": "R", "name": "Race", "cancelled": False, "timeTbc": True,
                "startTimeUtc": f"{day.isoformat()}T12:00:00Z",
            }]
        alias = next((alias for alias in by_alias if alias in slug), None)
        known = next((event for event in previous if alias and event["name"] == by_alias[alias]), None)
        new = next((value for key, value in WEC_NEW_EVENTS.items() if key in slug), None)
        if known:
            name = known["name"]
            venue = {key: known["circuit"][key] for key in ("id", "name", "locality", "country", "countryCode")}
        elif new:
            name, *details = new
            venue = circuit(*details)
        else:
            print(f"wec {season} {slug}: unknown venue, skipped", file=sys.stderr)
            continue
        race_minutes = next((minutes for key, minutes in WEC_RACE_MINUTES.items() if key in slug), 360)
        for item in sessions:
            item["durationMinutes"] = race_minutes if item["type"] == "R" else 60
        events.append({"name": name, "circuit": venue, "sessions": sessions, "url": "https://www.fiawec.com" + path})
    return sorted(events, key=lambda event: event["sessions"][-1]["startTimeUtc"])


def imsa_event(season: int, race, minutes: int, previous: list[dict], url: str) -> dict:
    known = next((event for event in previous if circuit_key(event) == race.key), None)
    if known is None:
        raise ParseError(f"IMSA {season}: unknown venue {race.key}")
    # The source gives the weekend's last day. A 24-hour race starts the
    # preceding day; the time remains explicitly unconfirmed.
    day = race.date - timedelta(days=minutes // 1440)
    return {
        "name": known["name"],
        "circuit": {key: known["circuit"][key] for key in ("id", "name", "locality", "country", "countryCode")},
        "sessions": [{
            "type": "R", "name": "Race", "startTimeUtc": f"{day.isoformat()}T12:00:00Z",
            "cancelled": False, "timeTbc": True, "durationMinutes": minutes,
        }],
        "url": url,
    }


def imsa_calendar(season: int, previous: list[dict]) -> list[dict]:
    url = SOURCES["imsa"].url.format(season=season)
    cards = imsa_event_cards(fetch_page(url), season)
    if cards is None or len(cards) < 8:
        raise ParseError(f"IMSA {season}: incomplete WeatherTech calendar")
    events = []
    for race, article in cards:
        duration = re.search(r'href="#imsa-time-rush".*?</svg>(.*?)</span>', article, re.S)
        length = re.fullmatch(
            r"(?:(\d+)\s*HRS?)?(?:\s*(\d+)\s*MIN)?",
            page_text(duration.group(1)).upper() if duration else "",
        )
        minutes = (int(length.group(1) or 0) * 60 + int(length.group(2) or 0)) if length else 0
        link = re.search(r'href="(/events/[^"?]+)\?[^"]*\bseries=weathertech\b', article)
        if not minutes or link is None:
            raise ParseError(f"IMSA {season}: missing race duration or event link for {race.name}")
        events.append(imsa_event(season, race, minutes, previous, "https://www.imsa.com" + link.group(1)))
    return events


def race_minutes(text: str) -> int:
    """Race length from text such as "24 hours" or "1 hour, 40 minutes"."""
    hours = re.search(r"(\d+)\s*(?:hours?|hrs?)\b", text, re.I)
    minutes = re.search(r"(\d+)\s*(?:minutes?|mins?)\b", text, re.I)
    return (int(hours.group(1)) * 60 if hours else 0) + (int(minutes.group(1)) if minutes else 0)


def imsa_calendar_from_wikipedia(season: int, previous: list[dict]) -> list[dict]:
    """While imsa.com blocks GitHub's runners: race days and lengths from the
    Wikipedia season article (unofficial, published with its source; the
    official page replaces it as soon as it can be read)."""
    races = imsa_wikipedia_schedule(fetch_page(IMSA_WIKIPEDIA_URL.format(season=season)), season)
    if len(races) < 8:
        raise ParseError(f"IMSA {season}: incomplete calendar on Wikipedia")
    events = []
    for race, length in races:
        minutes = race_minutes(length)
        if not minutes:
            raise ParseError(f"IMSA {season}: missing race length for {race.name}")
        events.append(imsa_event(season, race, minutes, previous, IMSA_WIKIPEDIA_ARTICLE.format(season=season)))
    return events


# --------------------------------------------------------------------------
# INDYCAR and INDY NXT (indycar.com / indynxt.com schedule pages)
# --------------------------------------------------------------------------


def indy_country(region: str) -> tuple[str, str]:
    """Country name and ISO code for the state, province or country of a venue."""
    if region in US_STATES:
        return "United States", "USA"
    if region in CANADIAN_PROVINCES:
        return "Canada", "CAN"
    if region in COUNTRY_CODES:
        return region, COUNTRY_CODES[region]
    raise ParseError(f"unknown country {region!r}; extend US_STATES or COUNTRY_CODES")


def track_words(name: str, city: str) -> set[str]:
    """Distinctive words of a track name ("IMS Road Course" -> ims, road, course)."""
    return set(venue_key(name).split()) - set(venue_key(city).split()) - {"of", "the", "street", "streets"}


def known_indy_event(race: IndyRace, previous: list[dict]) -> dict | None:
    """Our earlier event at the venue of ``race``, so its circuit keeps the name
    the app knows ("Long Beach Street Circuit", not "Streets of Long Beach").

    Venues are matched by city; several venues in one city (Indianapolis road
    course and oval) by their distinctive track words. "Streets of <city>" is
    the street circuit of that city.
    """
    city = venue_key(race.city)
    candidates = [event for event in previous if venue_key(event["circuit"].get("locality", "")) == city]
    official = track_words(race.track, race.city)
    if not official:
        venues = {event["circuit"]["name"] for event in candidates}
        return candidates[0] if len(venues) == 1 else None

    def similarity(event: dict) -> float:
        ours = track_words(event["circuit"]["name"], race.city)
        return len(official & ours) / len(official | ours) if official | ours else 0.0

    best = max(candidates, key=similarity, default=None)
    return best if best is not None and similarity(best) > 0 else None


def base_name(name: str) -> str:
    """Event name without a doubleheader suffix ("Milwaukee 2", "Barber Race 1")."""
    return re.sub(r"\s+(?:Race\s+)?[1-9]$", "", name)


def indy_calendar(series: str, season: int, previous: list[dict]) -> list[dict]:
    url = SOURCES[series].url.format(season=season)
    try:
        races = indy_races(fetch_page(url), season)
    except SeasonNotShown:
        return []  # not announced yet
    if len(races) < 8:
        return []
    named = []
    for race in races:
        known = known_indy_event(race, previous)
        if known is not None:
            name = base_name(known["name"])
            venue = {key: known["circuit"][key] for key in ("id", "name", "locality", "country", "countryCode")}
        else:
            # A new venue: the place named by its event link ("/Schedule/2027/Kansas").
            slug = race.url.rstrip("/").rsplit("/", 1)[-1] if race.url else ""
            name = re.sub(r"-?Race\d$", "", slug).replace("-", " ").strip() or race.track
            venue = circuit(race.track, race.city, *indy_country(race.region))
        named.append((race, name, venue))
    events = []
    for race, name, venue in named:
        same_venue = [item for item in named if item[2]["id"] == venue["id"]]
        if len(same_venue) > 1:
            name = f"{name} Race {same_venue.index((race, name, venue)) + 1}"
        session = {"type": "R", "name": "Race", "startTimeUtc": iso(race.start), "cancelled": False}
        if race.time_tbc:
            session["timeTbc"] = True
        events.append({"name": name, "circuit": venue, "sessions": [session],
                       "url": urljoin(url, race.url) if race.url else url})
    return events


BUILDERS = {
    "f1": f1_calendar, "wec": wec_calendar, "imsa": imsa_calendar,
    "indycar": lambda season, previous: indy_calendar("indycar", season, previous),
    "indynxt": lambda season, previous: indy_calendar("indynxt", season, previous),
}
# Used only while the organiser's page is unreachable or blocked and no
# official calendar of that season has been published yet.
BACKUP_BUILDERS = {"imsa": imsa_calendar_from_wikipedia}


def official_calendar(folder: Path) -> bool:
    try:
        return json.loads((folder / "calendar.json").read_text(encoding="utf-8"))["source"]["name"] == SOURCE
    except (FileNotFoundError, KeyError, ValueError):
        return False


def publish(series: str, season: int, events: list[dict], data_root: Path) -> None:
    folder = data_root / series / str(season)
    updated = iso(datetime.now(timezone.utc))
    first_url = events[0]["url"]
    source = BACKUP_SOURCE if "wikipedia.org" in first_url else SOURCE
    calendar = []
    for round_number, event in enumerate(events, start=1):
        event_id = f"{series}-{season}-{round_number}"
        results_path = f"events/{round_number:02d}-{slugify(event['name'])}.json"
        calendar.append({
            "id": event_id, "seriesId": series, "season": season, "round": round_number,
            "name": event["name"], "cancelled": False, "circuit": event["circuit"],
            "sessions": event["sessions"], "resultsPath": results_path,
        })
        result = folder / results_path
        if not result.is_file():
            write_json(result, document({"eventId": event_id, "sessions": []}, event["url"], updated, source))
    for stale in (folder / "events").glob("*.json"):
        if stale.relative_to(folder).as_posix() not in {event["resultsPath"] for event in calendar}:
            stale.unlink()
    if source == BACKUP_SOURCE:
        calendar_url = first_url
    elif series in ("imsa", "indycar", "indynxt"):
        calendar_url = SOURCES[series].url.format(season=season)
    else:
        calendar_url = first_url.rsplit("/", 1)[0]
    write_json(folder / "calendar.json", document(calendar, calendar_url, updated, source))
    for name in ("standings_drivers.json", "standings_teams.json"):
        if not (folder / name).is_file():
            write_json(folder / name, document([], first_url, updated, source))
    print(f"{series} {season}: {len(calendar)} rounds (next season"
          + (", from Wikipedia while the official page is blocked)" if source == BACKUP_SOURCE else ")"))


def main() -> int:
    data_root = Path(os.environ.get("MOTORSPORT_DATA_ROOT", ROOT / "assets" / "data"))
    now = datetime.now(timezone.utc)
    for series, builder in BUILDERS.items():
        series_root = data_root / series
        season = results_season(series_root, now.year, now) + 1
        folder = series_root / str(season)
        if not managed_by_us(folder):
            continue
        previous = [event for name in IDENTITY_SERIES.get(series, (series,))
                    for event in previous_events(data_root / name, season)]
        try:
            events = builder(season, previous)
        except Exception as error:  # an unpublished or unreachable calendar is not an error
            backup = BACKUP_BUILDERS.get(series)
            if backup is None or not unavailable(error) or official_calendar(folder):
                print(f"{series} {season}: next season unavailable ({error})", file=sys.stderr)
                continue
            try:
                events = backup(season, previous)
            except Exception as backup_error:  # noqa: BLE001 - not on the backup either
                print(f"{series} {season}: next season unavailable ({error}; backup: {backup_error})",
                      file=sys.stderr)
                continue
        if events:
            publish(series, season, events, data_root)
        else:
            print(f"{series} {season}: calendar not published yet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
