"""Store completed IMSA classifications from official Alkamel JSON."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote, urljoin

from http_retry import read
from seasons import results_season

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://imsa.results.alkamelcloud.com/"
HEADERS = {"User-Agent": "MotorSport-Calendar/0.1 (+https://github.com/SoY256/MotorSport-Calendar)"}
SEASON = 2026
MANUFACTURER_COLORS = {"Acura": "#E40521", "Aston Martin": "#006F62", "BMW": "#0066B1",
                       "Cadillac": "#D4AF37", "Chevrolet": "#F2C500", "Corvette": "#F2C500",
                       "Ferrari": "#E10600", "Ford": "#003478", "Lamborghini": "#DDB321",
                       "Lexus": "#222222", "Mercedes-AMG": "#00A19C", "Porsche": "#D5001C"}
TEAM_COLORS = {"Crowdstrike Racing by APR": "#E31B23", "Inter Europol Competition": "#C7D300",
               "AO Racing": "#E91E63", "United Autosports USA": "#0057B8",
               "Bryan Herta Autosport with PR1/Mathiasen": "#00A3E0", "Tower Motorsports": "#1E3A5F",
               "TDS Racing": "#D71920", "Pratt Miller Motorsports": "#F2C500", "Era Motorsport": "#1769AA",
               "Intersport Racing": "#F57C00", "JDC-Miller MotorSports": "#F2C500", "Af Corse Usa": "#E10600"}


def fetch(url: str) -> bytes:
    return read(url, HEADERS)


def timing_season() -> str:
    return f"{SEASON - 2000}_{SEASON}"


def completed_event_codes() -> list[str]:
    html = fetch(f"{BASE}?season={timing_season()}").decode("utf-8", "replace")
    codes = set(re.findall(r'<option[^>]+value="(\d+_[^"]+)"', html, re.I))
    excluded = ("(AEC)", "Test", "ROAR")
    return sorted(
        code for code in codes
        if not any(label in code for label in excluded)
        and not re.fullmatch(r"\d+_20\d{2}", code)
    )


def slug(value: str) -> str:
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return "-".join(re.findall(r"[a-z0-9]+", plain))


def result_url(event_code: str) -> str:
    html = fetch(f"{BASE}?season={timing_season()}&evvent={quote(event_code)}").decode("utf-8", "replace")
    hrefs = re.findall(r'href="([^"]+/\d{8,}_Race/(?:[^"/]+/)?03_Results_Race_[^"/]+\.JSON)"', html, re.I)
    if not hrefs:
        raise RuntimeError(f"No IMSA race JSON for {event_code}")
    weathertech = [href for href in hrefs if "WeatherTech" in href]
    if not weathertech:
        raise RuntimeError(f"No IMSA WeatherTech race JSON for {event_code}")
    official = [href for href in weathertech if "Unofficial" not in href]
    return urljoin(BASE, (official or weathertech)[-1])


VENUE_STOPWORDS = {"at", "car", "circuit", "course", "international", "mc", "motor", "of", "raceway",
                   "rc", "speedway", "sports", "street", "the"}
MATCH_WINDOW_DAYS = 2


def venue_tokens(value: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    plain = re.sub(r"\([^)]*\)", " ", re.sub(r"^\d+_", "", plain))
    return set(re.findall(r"[a-z0-9]+", plain)) - VENUE_STOPWORDS


def race_date(url: str) -> date | None:
    """Local race day encoded in Alkamel paths such as ``/202610031210_Race/``."""
    found = re.search(r"/(\d{8})\d{0,4}_Race/", url)
    return datetime.strptime(found.group(1), "%Y%m%d").date() if found else None


def calendar_event(calendar: list[dict], event_code: str, url: str) -> dict | None:
    """Match an Alkamel event to the calendar by venue and race day, never position.

    The official index interleaves support series and test days; positional
    ``zip(calendar, events)`` shifted every later classification after a
    cancelled or inserted round.  The venue in the event code must be part of
    the calendar circuit/locality, and the race day in the result path must be
    within two days of our race session (local vs. UTC dates).
    """
    official_venue = venue_tokens(event_code)
    official_day = race_date(url)
    matches = []
    for event in calendar:
        ours = venue_tokens(f"{event['circuit']['name']} {event['circuit'].get('locality', '')}")
        if not official_venue or not official_venue <= ours:
            continue
        ours_day = datetime.fromisoformat(event["sessions"][-1]["startTimeUtc"].replace("Z", "+00:00")).date()
        if official_day is None or abs((ours_day - official_day).days) <= MATCH_WINDOW_DAYS:
            matches.append(event)
    if len(matches) > 1:
        raise RuntimeError(f"Ambiguous IMSA calendar event for {event_code}: {[event['name'] for event in matches]}")
    return matches[0] if matches else None


def manufacturer_color(vehicle: str) -> str:
    return next((color for make, color in MANUFACTURER_COLORS.items() if make.lower() in vehicle.lower()), "#EF6C00")


def entrant_color(team: str, vehicle: str) -> str:
    return TEAM_COLORS.get(team, manufacturer_color(vehicle))


def deduplicate_standings(entries: list[dict], kind: str) -> list[dict]:
    """Keep one official championship row per class and competitor.

    Alkamel exposes the same IWSC points file from several links on an event
    page.  A driver may legitimately appear in more than one class, so the
    class is part of the identity; repeated links within the same class are
    not separate standings entries.
    """
    unique: dict[tuple[str, str], dict] = {}
    for entry in entries:
        category = entry.get("category", "").replace("GTDPRO", "GTD PRO")
        competitor = entry.get("id") if kind == "drivers" else entry.get("id")
        key = (category, str(competitor or ""))
        existing = unique.get(key)
        if existing is None or float(entry.get("points", 0)) > float(existing.get("points", 0)):
            entry["category"] = category
            unique[key] = entry
    return list(unique.values())


def main() -> None:
    global SEASON
    data_root = Path(os.environ.get("MOTORSPORT_DATA_ROOT", ROOT / "assets" / "data"))
    SEASON = results_season(data_root / "imsa", datetime.now(timezone.utc).year)
    root = data_root / "imsa" / str(SEASON)
    calendar_path = root / "calendar.json"
    calendar_doc = json.loads(calendar_path.read_text(encoding="utf-8"))
    calendar = calendar_doc["data"]
    events = []
    for event_code in completed_event_codes():
        try:
            events.append((event_code, result_url(event_code)))
        except RuntimeError:
            # The official index also contains support series. Only an event
            # exposing an IMSA WeatherTech race classification belongs here.
            continue
    updated = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    driver_countries: dict[str, str] = {}
    driver_teams: dict[str, tuple[str, str, str]] = {}
    car_teams: dict[tuple[str, str], tuple[str, str, str]] = {}
    driver_wins: dict[tuple[str, str], int] = {}
    team_wins: dict[tuple[str, str], int] = {}
    matched_ids: dict[str, str] = {}
    for event_code, url in events:
        event = calendar_event(calendar, event_code, url)
        if event is None:
            print(f"Skipping {event_code}: no matching calendar event")
            continue
        if event["id"] in matched_ids:
            raise RuntimeError(f"{event_code} and {matched_ids[event['id']]} both match {event['name']}")
        matched_ids[event["id"]] = event_code
        raw = json.loads(fetch(url).decode("utf-8-sig"))
        fastest = raw.get("fastest_lap") or {}
        if fastest.get("time") and fastest.get("driver_surname"):
            driver = f"{fastest.get('driver_firstname', '')} {fastest['driver_surname']}".strip()
            event["circuit"]["lapRecord"] = f"{fastest['time']} • {driver} ({SEASON})"
        rows = []
        winning_classes: set[str] = set()
        for item in raw.get("classification", []):
            drivers = item.get("drivers") or []
            for driver in drivers:
                full_name = f"{driver.get('firstname', '')} {driver.get('surname', '')}".strip()
                if driver.get("country"):
                    driver_countries[full_name] = driver["country"]
            names = " / ".join(f"{driver.get('firstname', '')} {driver.get('surname', '')}".strip() for driver in drivers)
            team = item.get("team") or ""
            manufacturer = item.get("vehicle") or ""
            team_color = entrant_color(team, manufacturer)
            item_category = (item.get("class") or "").replace("GTDPRO", "GTD PRO")
            car_teams[(item_category, str(item.get("number") or ""))] = (slug(team), team, team_color)
            for driver in drivers:
                full_name = f"{driver.get('firstname', '')} {driver.get('surname', '')}".strip()
                driver_teams[full_name] = (slug(team), team, team_color)
            if item_category not in winning_classes:
                winning_classes.add(item_category)
                team_wins[(item_category, str(item.get("number") or ""))] = team_wins.get((item_category, str(item.get("number") or "")), 0) + 1
                for driver in drivers:
                    full_name = f"{driver.get('firstname', '')} {driver.get('surname', '')}".strip()
                    driver_wins[(item_category, full_name)] = driver_wins.get((item_category, full_name), 0) + 1
            rows.append({
                "position": item.get("position"), "positionText": str(item.get("position") or "–"),
                "driver": {"id": slug(names), "code": item.get("number"), "givenName": names, "familyName": "",
                           "nationality": ",".join(driver.get("country") for driver in drivers if driver.get("country")) or None},
                "team": {"id": slug(team), "name": team, "color": manufacturer_color(manufacturer)}, "carNumber": item.get("number"),
                "time": item.get("elapsed_time") or item.get("gap_first"),
                "laps": int(item["laps"]) if str(item.get("laps", "")).isdigit() else None,
                "points": None, "status": item.get("status"), "classified": not item.get("not_finished", False),
                "components": {"car": item.get("vehicle"), "category": (item.get("class") or "").replace("GTDPRO", "GTD PRO")},
            })
        if not rows:
            raise RuntimeError(f"No IMSA rows for {event_code}")
        payload = {"schemaVersion": 1, "lastSuccessfulUpdate": updated,
                   "source": {"name": "imsa-alkamel-official-timing", "url": url},
                   "data": {"eventId": event["id"], "sessions": [{"type": "R", "name": "Race", "startTimeUtc": event["sessions"][-1]["startTimeUtc"], "results": rows}]}}
        (root / event["resultsPath"]).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{event['name']}: {len(rows)}")

    calendar_doc["lastSuccessfulUpdate"] = updated
    calendar_path.write_text(json.dumps(calendar_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if not events:
        raise RuntimeError("No completed official IMSA events found")
    standings_html = fetch(f"{BASE}?season={timing_season()}&evvent={quote(events[-1][0])}").decode("utf-8", "replace")
    for kind, pattern, filename in (
        ("drivers", r'href="([^"]+IWSC[^\"]+Drivers\.json)"', "standings_drivers.json"),
        ("teams", r'href="([^"]+IWSC[^\"]+Teams\.json)"', "standings_teams.json"),
    ):
        entries = []
        for href in dict.fromkeys(re.findall(pattern, standings_html, re.I)):
            source = json.loads(fetch(urljoin(BASE, href)).decode("utf-8-sig"))
            category = source.get("championship", {}).get("name", "").replace("IWSC ", "").replace(f" {kind.upper()}", "")
            for item in source.get("classification", []):
                name = item.get("key") or "Unknown"
                normalized_category = category.replace("GTDPRO", "GTD PRO")
                base = {"points": item.get("total_points", 0), "wins": driver_wins.get((normalized_category, name), 0) if kind == "drivers" else team_wins.get((normalized_category, str(name)), 0), "category": category}
                if kind == "drivers":
                    parts = name.rsplit(" ", 1)
                    team_id, team_name, team_color = driver_teams.get(name, ("", "", ""))
                    base.update({"id": slug(name), "code": "", "givenName": parts[0], "familyName": parts[-1] if len(parts) > 1 else "", "nationality": driver_countries.get(name), "teamIds": [team_id] if team_id else [], "teamNames": [team_name] if team_name else [], "teamColors": [team_color] if team_color else []})
                else:
                    team_id, team_name, team_color = car_teams.get((normalized_category, str(name)), (slug(name), name, "#607D8B"))
                    base.update({"id": team_id, "name": f"{team_name} · #{name}" if team_name != name else name, "color": team_color, "nationality": None})
                entries.append(base)
        entries = deduplicate_standings(entries, kind)
        entries.sort(key=lambda item: (item.get("category", ""), -float(item["points"])))
        category_positions: dict[str, int] = {}
        for item in entries:
            category = item["category"].replace("GTDPRO", "GTD PRO")
            item["category"] = category
            category_positions[category] = category_positions.get(category, 0) + 1
            item["position"] = category_positions[category]
        if not entries:
            # Alkamel occasionally publishes the race classification before
            # the championship-points JSON links. Keep the last verified
            # standings in the staged data instead of replacing them with an
            # empty document; race results can still be published immediately.
            print(f"No IMSA {kind} standings links yet; retaining previous standings")
            continue
        standings_doc = {"schemaVersion": 1, "lastSuccessfulUpdate": updated,
                         "source": {"name": "imsa-alkamel-official-points", "url": BASE}, "data": entries}
        (root / filename).write_text(json.dumps(standings_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
