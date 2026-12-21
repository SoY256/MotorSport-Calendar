"""Fetch the official Formula 2 and Formula 3 calendars, results and standings.

A season's rounds come from its race hub (``/en/racing/<season>``) and the
round pages, so a new season needs no code change: the season being raced is
imported, and the next one as soon as the organiser publishes its hub. Each
round keeps the event name and venue our data already uses for its circuit
(else those of the Formula 1 weekend it supports); the app keys circuit maps,
flags and lap records by them.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from http_retry import read
from seasons import parse_time, results_season

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(os.environ.get("MOTORSPORT_DATA_ROOT", ROOT / "assets" / "data"))
NOW = datetime.now(timezone.utc)
UPDATED = NOW.isoformat().replace("+00:00", "Z")
HEADERS = {"User-Agent": "MotorSport-Calendar/0.1 (+https://github.com/SoY256/MotorSport-Calendar)"}
SITES = {"f2": "https://www.fiaformula2.com", "f3": "https://www.fiaformula3.com"}
SIBLING = {"f2": "f3", "f3": "f2"}
VENUE_KEYS = ("id", "name", "locality", "country", "countryCode")

# Nationalities for result rows without a country code, verified against the
# official F2/F3 entry lists and result sheets.
DRIVER_NATIONALITIES = {
    "Nikola Tsolov": "Bulgarian", "Gabriele Mini": "Italian", "Rafael Câmara": "Brazilian",
    "Alexander Dunne": "Irish", "Noel Leon": "Mexican", "Kush Maini": "Indian", "Dino Beganovic": "Swedish",
    "Laurens van Hoepen": "Dutch", "Martinius Stenshorne": "Norwegian", "Tasanapol Inthraphuvasak": "Thai",
    "Joshua Dürksen": "Paraguayan", "Rafael Villagomez": "Mexican", "Ritomo Miyata": "Japanese",
    "Oliver Goethe": "German", "Sebastian Montoya": "Colombian", "Colton Herta": "American",
    "Roman Bilinski": "Polish", "Freddie Slater": "British", "Ugo Ugochukwu": "American",
    "Théophile Naël": "French", "Ernesto Rivera": "Mexican", "Brando Badoer": "Italian",
    "Noah Stromsted": "Danish", "Hiyu Yamakoshi": "Japanese", "Maciej Gladysz": "Polish",
    "Bruno Del Pino": "Spanish", "Pedro Clerot": "Brazilian", "Tuukka Taponen": "Finnish",
    "Taito Kato": "Japanese", "Jin Nakamura": "Japanese", "Mattia Colnaghi": "Italian",
    "James Wharton": "Australian", "Enzo Deligny": "French", "Louis Sharp": "New Zealander",
    "Gerrard Xie": "Chinese", "Kanato Le": "Japanese", "Alessandro Giusti": "French",
    "Yevan David": "Sri Lankan", "Matteo De Palo": "Italian", "Nicola Lacorte": "Italian",
    "Brad Benavides": "American", "Christian Ho": "Singaporean", "John Bennett": "British",
    "Emerson Fittipaldi": "Brazilian", "Nico Varrone": "Argentine", "Nicolas Varrone": "Argentine",
    "Mari Boya": "Spanish", "Cian Shields": "British", "Alex Powell": "American", "Fionn McLaughlin": "Irish",
    "Fernando Barrichello": "Brazilian", "Jose Garfias": "Mexican", "Nandhavud Bhirombhakdi": "Thai",
    "Ricardo Escotto": "Mexican", "Patrick Heuzenroeder": "Australian", "Woohyun Shin": "South Korean",
    "Salim Hanna": "Colombian",
}


def slug(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return "-".join(re.findall(r"[a-z0-9]+", plain))


def write(path: Path, data: object, url: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schemaVersion": 1, "lastSuccessfulUpdate": UPDATED, "source": {"name": "official-formula-series", "url": url}, "data": data}
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def page(url: str) -> str:
    return read(url, HEADERS, timeout=45).decode("utf-8").replace('\\"', '"')


def api_key(html: str) -> str:
    match = re.search(r'"key":\{"public":"([^"]+)"', html)
    if not match:
        raise RuntimeError("Official page does not expose the public results API key")
    return match.group(1)


def embedded_array(html: str, key: str) -> list[dict]:
    marker = f'"{key}":['
    start = html.find(marker)
    if start < 0:
        raise RuntimeError(f"Official page does not contain {key}")
    value, _ = json.JSONDecoder().raw_decode(html[start + len(marker) - 1:])
    if not isinstance(value, list):
        raise RuntimeError(f"Official {key} payload is not a list")
    return value


def official_portraits(series: str) -> dict[str, str]:
    number = 2 if series == "f2" else 3
    html = page(f"https://www.fiaformula{number}.com/en/drivers")
    portraits: dict[str, str] = {}
    pattern = r'href="/en/drivers/([^"]+)"[\s\S]*?<img src="([^"]+right\.webp)" alt="" role="presentation"'
    for profile, image in re.findall(pattern, html, re.I):
        portraits[slug(profile)] = image.replace("&amp;", "&")
    return portraits


def official_sessions(series: str, html: str) -> list[dict]:
    """Load every classification listed by the official race hub.

    The race page server-renders only the currently selected classification.
    The complete session list contains stable links to the same public API used
    by the page, so query each completed session explicitly instead of assuming
    that changing a page query parameter changes the server-rendered result.
    """
    key = api_key(html)
    sessions = embedded_array(html, "meetingSessions")
    loaded: list[dict] = []
    for session in sessions:
        item = dict(session)
        if item.get("state") != "completed":
            item["results"] = []
            loaded.append(item)
            continue
        value = str(item.get("value") or "")
        parsed = urlparse(value)
        query = parse_qs(parsed.query)
        meeting = query.get("meeting", [None])[0]
        number = query.get("session", [item.get("sessionNumber")])[0]
        kind = str(item.get("sessionType") or "").lower()
        if not meeting or not number or kind not in {"practice", "qualifying", "race"}:
            raise RuntimeError(f"Incomplete official session link: {value}")
        url = f"https://api.formula1.com/v2/core-fom-results/{series}/{kind}?meeting={meeting}&session={number}"
        payload = json.loads(read(url, {**HEADERS, "apikey": key}, timeout=45))
        official = payload.get("sessionResults")
        if not isinstance(official, dict):
            raise RuntimeError(f"Official API returned no classification for {value}")
        loaded.append(official)
    return loaded


def session_type(item: dict) -> str:
    short = str(item.get("shortName") or "")
    session = str(item.get("session") or "")
    if short == "Sprint Race":
        return "SPRINT"
    if short == "Feature Race":
        return "R"
    if short.startswith("Feature Race "):
        return f"R{short.rsplit(' ', 1)[-1]}"
    if "Qualifying" in short:
        number = re.search(r"(\d+)$", short)
        if number:
            return f"Q{number.group(1)}"
        if "Group A" in short:
            return "QA"
        if "Group B" in short:
            return "QB"
        return "Q"
    if "Practice" in short:
        return "FP1"
    raise RuntimeError(f"Unknown official session type: {short or session}")


def utc(session: dict, fallback_date: str) -> str:
    value = session.get("startTime") or f"{fallback_date}T12:00:00"
    if time_tbc(session):
        # Unpublished timetables use local midnight; anchor to local noon so
        # the UTC date stays on the correct day while the time is unknown.
        value = value[:10] + "T12:00:00"
    offset = session.get("gmtOffset") or "+00:00"
    parsed = datetime.fromisoformat(value + offset)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def time_tbc(session: dict) -> bool:
    return str(session.get("startTime") or "").endswith("T00:00:00")


def classified_position(raw: dict, position: int) -> int | None:
    """The official feed numbers unclassified cars 666 ("NC", "DNF", ...)."""
    display = str(raw.get("displayPosition") or "")
    number = int(raw.get("positionNumber") or position)
    return number if display.isdigit() and number < 600 else None


def result_row(raw: dict, position: int) -> dict:
    team_name = raw.get("teamName") or ""
    colour = raw.get("teamColourCode") or "777777"
    return {
        "position": classified_position(raw, position), "positionText": raw.get("displayPosition") or str(position),
        "driver": {"id": slug(f"{raw.get('driverFirstName', '')}-{raw.get('driverLastName', '')}"), "code": raw.get("driverTLA"), "givenName": raw.get("driverFirstName"), "familyName": raw.get("driverLastName"), "nationality": raw.get("driverCountryCode") or raw.get("countryCode") or DRIVER_NATIONALITIES.get(f"{raw.get('driverFirstName', '')} {raw.get('driverLastName', '')}")},
        "team": {"id": slug(team_name), "name": team_name, "color": f"#{colour.lstrip('#')}"},
        "carNumber": raw.get("racingNumber"), "time": raw.get("displayTime") or raw.get("raceTime") or raw.get("gapToLeader"),
        "laps": int(raw["lapsCompleted"]) if str(raw.get("lapsCompleted", "")).isdigit() else None,
        "points": raw.get("racePoints"), "status": raw.get("completionStatusCode"), "classified": raw.get("completionStatusCode") == "OK", "components": {},
    }


def timed_lap(raw: dict) -> tuple[float, str, str] | None:
    value = str(raw.get("classifiedTime") or "")
    match = re.fullmatch(r"(\d+):(\d{2})\.(\d{3})", value)
    if not match:
        return None
    seconds = int(match.group(1)) * 60 + int(match.group(2)) + int(match.group(3)) / 1000
    driver = f"{raw.get('driverFirstName', '')} {raw.get('driverLastName', '')}".strip()
    return seconds, value, driver


def round_slugs(hub: str, season: int) -> list[str]:
    """Round pages linked from a season's race hub ("F2 Calendar 2026")."""
    title = re.search(r"<title>([^<]*)</title>", hub, re.I)
    if title is None or str(season) not in title.group(1):
        raise RuntimeError(f"the race hub does not show the {season} calendar")
    slugs = list(dict.fromkeys(re.findall(rf'href="/en/racing/{season}/([a-z0-9-]+)"', hub)))
    if not slugs:
        raise RuntimeError(f"no {season} rounds on the race hub")
    return slugs


def meeting(html: str) -> dict:
    """The round's meeting record (venue, dates, sessions) embedded in its page."""
    start = html.find('{"meetingSessions":')
    if start < 0:
        raise RuntimeError("Official round page has no meeting record")
    record, _ = json.JSONDecoder().raw_decode(html[start:])
    return record


def load_events(path: Path) -> list[dict]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))["data"]
    except (FileNotFoundError, KeyError, ValueError):
        return []


def known_venues(series: str) -> dict[str, tuple[str, dict]]:
    """Event name and venue our data uses per circuit name: the series' own
    calendars (newest season first), then the other feeder series."""
    venues: dict[str, tuple[str, dict]] = {}
    for name in (series, SIBLING[series]):
        for path in sorted((OUT / name).glob("*/calendar.json"), reverse=True):
            for event in load_events(path):
                circuit = event["circuit"]
                venues.setdefault(circuit["name"], (event["name"], {key: circuit[key] for key in VENUE_KEYS}))
    return venues


def f1_weekend(season: int, first: date, last: date) -> dict | None:
    """The Formula 1 event whose race day falls on a feeder round's weekend."""
    matches = []
    for event in load_events(OUT / "f1" / str(season) / "calendar.json"):
        days = [session["startTimeUtc"][:10] for session in event.get("sessions", [])]
        if (not event.get("cancelled") and days
                and first - timedelta(days=1) <= date.fromisoformat(max(days)) <= last + timedelta(days=1)):
            matches.append(event)
    return matches[0] if len(matches) == 1 else None


def round_venue(record: dict, known: dict[str, tuple[str, dict]], f1_event: dict | None) -> tuple[str, dict]:
    """Event name and venue of a round, named as our data names its circuit."""
    f1_circuit = f1_event["circuit"] if f1_event else None
    for circuit_name in (f1_circuit["name"] if f1_circuit else None, record.get("circuitOfficialName")):
        if circuit_name in known:
            name, venue = known[circuit_name]
            return name, dict(venue)
    if f1_event:
        return f1_event["name"], {"id": slug(f1_circuit["name"]), **{key: f1_circuit[key] for key in VENUE_KEYS[1:]}}
    print(f"{record.get('meetingName')}: no Formula 1 weekend, using the official meeting record", file=sys.stderr)
    return record["meetingName"], {
        "id": slug(record["circuitOfficialName"]), "name": record["circuitOfficialName"],
        "locality": record.get("meetingLocation"), "country": record.get("meetingCountryName"),
        "countryCode": record.get("meetingCountryCode"),
    }


def build(series: str, season: int, hub: str) -> None:
    """Write one season's calendar, results and standings (after every page
    has been read, so a failed request never leaves a partial season)."""
    base = f"{SITES[series]}/en/racing/{season}"
    rounds = []
    for race_slug in round_slugs(hub, season):
        url = f"{base}/{race_slug}"
        html = page(url)
        record = meeting(html)
        if not record.get("isTestEvent"):
            rounds.append((record["meetingStartDate"], url, html, record))
    if not rounds:
        raise RuntimeError(f"{series} {season}: no race rounds on {base}")
    known = known_venues(series)
    folder = OUT / series / str(season)
    documents: dict[Path, tuple[object, str]] = {}
    events = []
    driver_metadata: dict[str, dict] = {}
    for number, (start, url, html, record) in enumerate(sorted(rounds, key=lambda item: item[0]), 1):
        end = record["meetingEndDate"]
        f1_event = f1_weekend(season, date.fromisoformat(start), date.fromisoformat(end))
        name, circuit_data = round_venue(record, known, f1_event)
        sessions = official_sessions(series, html)
        calendar_sessions, result_sessions = [], []
        fastest_lap: tuple[float, str, str] | None = None
        for item in sessions:
            short = item.get("shortName", "")
            classification = session_type(item)
            stamp = utc(item, start)
            calendar_sessions.append({"type": classification, "name": short or item.get("session", "Session"), "startTimeUtc": stamp, "startTimeTrack": item.get("startTime"), "trackTimeZone": item.get("timezone"), "cancelled": False})
            if time_tbc(item):
                calendar_sessions[-1]["timeTbc"] = True
            # The feed repeats a car without names when its driver was replaced.
            named = [raw for raw in item.get("results", [])
                     if f"{raw.get('driverFirstName') or ''}{raw.get('driverLastName') or ''}".strip()]
            rows = [result_row(raw, index) for index, raw in enumerate(named, 1)]
            for raw in item.get("results", []):
                candidate = timed_lap(raw)
                if candidate is not None and (fastest_lap is None or candidate[0] < fastest_lap[0]):
                    fastest_lap = candidate
            for result in rows:
                driver_metadata[result["driver"]["id"]] = {
                    "nationality": result["driver"].get("nationality"),
                    "teamId": result["team"]["id"],
                    "code": result["driver"].get("code") or "",
                }
            if rows:
                result_sessions.append({"type": classification, "name": short, "startTimeUtc": stamp, "results": rows})
        if not calendar_sessions:
            # Round announced, timetable not published yet: only its race day is known.
            calendar_sessions = [{"type": "R", "name": "Feature Race", "startTimeUtc": f"{end}T12:00:00Z",
                                  "cancelled": False, "timeTbc": True}]
        filename = f"{number:02d}-{slug(name)}.json"
        event_id = f"{series}-{season}-{number}"
        if fastest_lap is not None:
            circuit_data["lapRecord"] = f"{fastest_lap[1]} • {fastest_lap[2]} ({season})"
        events.append({"id": event_id, "seriesId": series, "season": season, "round": number, "name": name, "cancelled": False,
                       "circuit": circuit_data,
                       "sessions": calendar_sessions, "resultsPath": f"events/{filename}"})
        documents[folder / "events" / filename] = ({"eventId": event_id, "sessions": result_sessions}, url)
    documents[folder / "calendar.json"] = (events, base)

    standings_url = f"{SITES[series]}/en/standings/{season}/drivers"
    teams_url = standings_url.replace("drivers", "teams")
    drivers: list[dict] = []
    teams: list[dict] = []
    # A season that has not started yet has no standings to read.
    if any(parse_time(session["startTimeUtc"]) <= NOW for event in events for session in event["sessions"]):
        portraits = official_portraits(series)
        for raw in embedded_array(page(standings_url), "standings"):
            given, family = raw.get("driverFirstName", ""), raw.get("driverLastName", "")
            driver_id = slug(f"{given}-{family}")
            metadata = driver_metadata.get(driver_id, {})
            drivers.append({
                "position": int(raw["displayPosition"]),
                "points": raw.get("championshipPoints", 0),
                "wins": 0,
                "id": driver_id,
                "code": raw.get("driverTLA") or metadata.get("code", ""),
                "givenName": given,
                "familyName": family,
                "nationality": metadata.get("nationality"),
                "teamIds": [metadata["teamId"]] if metadata.get("teamId") else [],
                "imageUrl": portraits.get(driver_id),
            })
        teams = [{
            "position": int(raw["displayPosition"]),
            "points": raw.get("championshipPoints", 0),
            "wins": 0,
            "id": slug(raw["teamName"]),
            "name": raw["teamName"],
            "nationality": None,
            "color": f"#{(raw.get('teamColourCode') or '777777').lstrip('#')}",
        } for raw in embedded_array(page(teams_url), "standings")]
    documents[folder / "standings_drivers.json"] = (drivers, standings_url)
    documents[folder / "standings_teams.json"] = (teams, teams_url)
    for path, (data, url) in documents.items():
        write(path, data, url)
    print(f"{series} {season}: {len(events)} rounds")


def main() -> None:
    for series, site in SITES.items():
        season = results_season(OUT / series, NOW.year)
        build(series, season, page(f"{site}/en/racing/{season}"))
        upcoming = season + 1
        try:
            # One attempt: the hub answers an error until the calendar is published.
            hub = read(f"{site}/en/racing/{upcoming}", HEADERS, timeout=30, attempts=1).decode("utf-8")
            round_slugs(hub.replace('\\"', '"'), upcoming)
        except RuntimeError as error:
            print(f"{series} {upcoming}: calendar not published yet ({error})")
            continue
        try:
            build(series, upcoming, hub.replace('\\"', '"'))
        except Exception as error:  # noqa: BLE001 - the running season is already written
            print(f"{series} {upcoming}: next season not imported ({error})", file=sys.stderr)


if __name__ == "__main__":
    main()
