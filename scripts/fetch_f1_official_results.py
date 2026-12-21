"""Overlay F1 classifications from the official formula1.com results pages."""

from __future__ import annotations

import html
import argparse
import io
import json
import os
import re
import sys
from collections import Counter
from html.parser import HTMLParser
from datetime import datetime, timedelta, timezone
from pathlib import Path

from http_retry import read

ROOT = Path(__file__).resolve().parents[1]
from seasons import results_season  # noqa: E402
from standings_progress import standings_behind  # noqa: E402
from result_status import no_classification  # noqa: E402

DATA = Path(os.environ.get("MOTORSPORT_DATA_ROOT", ROOT / "data"))
BASE = "https://www.formula1.com"
FIA = "https://www.fia.com"
HEADERS = {"User-Agent": "MotorSport-Calendar/0.1 (+https://github.com/SoY256/MotorSport-Calendar)"}
ROUTES = {
    "FP1": "practice/1",
    "FP2": "practice/2",
    "FP3": "practice/3",
    "Q": "qualifying",
    "SQ": "sprint-qualifying",
    "SPRINT": "sprint-results",
    "R": "race-result",
}

RACE_SLUGS = {'Australian': 'australia', 'Chinese': 'china', 'Japanese': 'japan',
    'Canadian': 'canada', 'Barcelona': 'barcelona-catalunya', 'Austrian': 'austria',
    'British': 'great-britain', 'Belgian': 'belgium', 'Hungarian': 'hungary',
    'Dutch': 'netherlands', 'Italian': 'italy', 'Spanish': 'spain',
    'Mexico City': 'mexico', 'Brazilian': 'brazil'}


def page_for_event(event: dict, pages: dict) -> tuple[str, str] | None:
    name = event['name'].split(' Grand Prix')[0]
    slug = RACE_SLUGS.get(name, name.lower().replace(' ', '-'))
    return next((page for page in pages.values() if page[1] == slug), None)


class Tables(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_table = self.in_row = self.in_cell = False
        self.cell: list[str] = []
        self.row: list[str] = []
        self.rows: list[list[str]] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "table" and not self.rows:
            self.in_table = True
        elif self.in_table and tag == "tr":
            self.in_row = True
            self.row = []
        elif self.in_row and tag in {"td", "th"}:
            self.in_cell = True
            self.cell = []

    def handle_data(self, data: str) -> None:
        if self.in_cell:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.in_cell and tag in {"td", "th"}:
            text = " ".join(" ".join(self.cell).replace("\xa0", " ").split())
            self.row.append(html.unescape(text))
            self.in_cell = False
        elif self.in_row and tag == "tr":
            if self.row:
                self.rows.append(self.row)
            self.in_row = False
        elif self.in_table and tag == "table":
            self.in_table = False


def fetch(url: str) -> str:
    separator = '&' if '?' in url else '?'
    url = f'{url}{separator}refresh={int(datetime.now(timezone.utc).timestamp())}'
    return read(url, {**HEADERS, 'Cache-Control': 'no-cache'}, timeout=10, attempts=2).decode("utf-8", "replace")


def race_pages(year: int) -> dict[int, tuple[str, str]]:
    body = fetch(f"{BASE}/en/results/{year}/races")
    matches = re.findall(
        rf'/en/results/{year}/races/(\d+)/([^/"?]+)/race-result', body
    )
    unique: list[tuple[str, str]] = []
    for item in matches:
        if item not in unique:
            unique.append(item)
    return {index + 1: (race_id, slug) for index, (race_id, slug) in enumerate(unique)}


def metadata(root: Path) -> tuple[dict[str, dict], dict[str, dict]]:
    drivers = json.loads((root / "standings_drivers.json").read_text(encoding="utf-8"))["data"]
    by_code = {driver.get("code"): driver for driver in drivers if driver.get("code")}
    teams: dict[str, dict] = {}
    for event_path in (root / "events").glob("*.json"):
        event = json.loads(event_path.read_text(encoding="utf-8"))["data"]
        for session in event.get("sessions", []):
            for result in session.get("results", []):
                team = result.get("team", {})
                if team.get("name"):
                    teams[team["name"].casefold()] = team
    return by_code, teams


def official_rows(body: str, session_type: str, drivers: dict[str, dict], teams: dict[str, dict]) -> list[dict]:
    parser = Tables()
    parser.feed(body)
    rows: list[dict] = []
    for cells in parser.rows[1:]:
        if len(cells) < 5 or not cells[1].isdigit():
            continue
        position = int(cells[0]) if cells[0].isdigit() else None
        number = int(cells[1]) if cells[1].isdigit() else None
        words = cells[2].split()
        code = words[-1] if words and len(words[-1]) == 3 else None
        known = drivers.get(code or "", {})
        given = known.get("givenName") or (words[0] if words else "")
        family = known.get("familyName") or " ".join(words[1:-1])
        official_team = cells[3]
        team = teams.get(official_team.casefold(), {})
        if not team:
            aliases = {
                "red bull racing": "red bull",
                "racing bulls": "rb f1 team",
                "cadillac": "cadillac f1 team",
            }
            team = teams.get(aliases.get(official_team.casefold(), ""), {})

        if session_type in {"R", "SPRINT"}:
            laps = int(cells[4]) if cells[4].isdigit() else None
            result_time = cells[5] if len(cells) > 5 else None
            points_text = cells[-1] if cells[-1].replace(".", "", 1).isdigit() else None
            points = float(points_text) if points_text is not None else None
        elif session_type in {"Q", "SQ"}:
            candidates = [value for value in cells[4:] if re.match(r"^(?:\d+:)?\d+\.\d+$", value)]
            result_time = candidates[-1] if candidates else None
            laps = None
            points = None
        else:
            result_time = cells[4]
            laps = int(cells[5]) if len(cells) > 5 and cells[5].isdigit() else None
            points = None
        rows.append({
            "position": position,
            "positionText": cells[0],
            "driver": {
                "id": known.get("id") or f"f1-{code or number}",
                "code": code,
                "givenName": given,
                "familyName": family,
                "nationality": known.get("nationality"),
            },
            "team": {
                "id": team.get("id"),
                "name": team.get("name") or official_team,
                "color": team.get("color"),
            },
            "carNumber": number,
            "time": result_time,
            "laps": laps,
            "points": points,
            "status": None,
            "classified": position is not None,
            "components": {},
        })
    return rows


def untimed_practice(lap_times: str, race_control: str, session_type: str, year: int) -> bool:
    ordinal = {"FP1": "First", "FP2": "Second", "FP3": "Third"}.get(session_type)
    if ordinal is None:
        return False
    lap_times = lap_times.split("©", 1)[0]
    race_control = race_control.split("©", 1)[0]
    if (
        f"{ordinal} Practice Session Lap Times" not in lap_times
        or str(year) not in lap_times[:200]
        or str(year) not in race_control[:200]
        or "Race Control Messages" not in race_control
        or "CHEQUERED FLAG" not in race_control
        or "NO TIME" not in lap_times
    ):
        return False
    # Pit-lap durations (e.g. "2 P 31:07.424") are not classified lap times.
    timed = re.findall(r"\b\d+\s+(P\s+)?((?:\d+:){0,2}\d{2}\.\d{3})\b", lap_times)
    return not any(not pit for pit, _time in timed)


def fia_practice_notice(
    event: dict, scheduled: dict, year: int, index_cache: dict[str, str]
) -> dict | None:
    """Only a finished FIA timing report can establish that no ranking was issued.
    An empty formula1.com page alone is never treated as a terminal outcome."""
    kind = scheduled["type"]
    if kind not in {"FP1", "FP2", "FP3"}:
        return None
    slug = event["name"].lower().replace(" ", "-")
    slug = {"brazilian-grand-prix": "sao-paulo-grand-prix"}.get(slug, slug)
    url = f"{FIA}/events/fia-formula-one-world-championship/season-{year}/{slug}/eventtiming-information"
    if url not in index_cache:
        index_cache[url] = fetch(url)
    index = index_cache[url]
    prefix = re.compile(rf"/{year}_\d+_[a-z]+_f1_p{kind[-1]}_timing_", re.I)
    links = [
        html.unescape(link)
        for link in re.findall(r'href="([^"]+\.pdf)"', index, re.I)
        if prefix.search(link) and link.startswith(f"{FIA}/sites/default/files/")
    ]
    if any("classification" in link.lower() for link in links):
        return None
    laps = next((link for link in links if "laptimes" in link.lower()), None)
    control = next((link for link in links if "racecontrolmessages" in link.lower()), None)
    if laps is None or control is None:
        return None

    import pdfplumber

    def text(link: str) -> str:
        content = read(link, HEADERS, timeout=15, attempts=2)
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            return "\n".join(page.extract_text() or "" for page in pdf.pages)

    if not untimed_practice(text(laps), text(control), kind, year):
        return None
    return {
        "type": kind, "name": scheduled["name"], "startTimeUtc": scheduled["startTimeUtc"],
        "results": [], "classificationStatus": "not-issued", "classificationReason": "no-timed-laps",
        "source": {"name": "fia-official-timing", "url": laps},
        "evidenceUrls": [url, control],
    }


def race_wins(root: Path) -> tuple[Counter, Counter]:
    """Grand Prix wins per driver code and team name from the official race
    classifications (the standings pages list points only, and Jolpica's
    wins lag hours behind)."""
    drivers: Counter = Counter()
    teams: Counter = Counter()
    for event_path in (root / "events").glob("*.json"):
        document = json.loads(event_path.read_text(encoding="utf-8"))["data"]
        for session in document.get("sessions", []):
            if session.get("type") != "R" or session.get("source", {}).get("name") != "formula1-official":
                continue
            winner = next((row for row in session.get("results", []) if row.get("position") == 1), None)
            if winner:
                drivers[winner["driver"].get("code")] += 1
                teams[(winner.get("team") or {}).get("name", "").casefold()] += 1
    return drivers, teams


def official_standings(root: Path) -> None:
    year = int(root.name)
    driver_path = root / "standings_drivers.json"
    driver_document = json.loads(driver_path.read_text(encoding="utf-8"))
    previous_drivers = json.dumps(driver_document["data"], sort_keys=True)
    drivers = {item.get("code"): item for item in driver_document["data"]}
    driver_wins, team_wins = race_wins(root)
    parser = Tables()
    parser.feed(fetch(f"{BASE}/en/results/{year}/drivers"))
    ordered_drivers: list[dict] = []
    for cells in parser.rows[1:]:
        if len(cells) < 5 or not cells[0].isdigit():
            continue
        match = re.search(r"([A-Z]{3})$", cells[1])
        if not match or match.group(1) not in drivers:
            continue
        item = drivers[match.group(1)]
        item["position"] = int(cells[0])
        item["points"] = float(cells[4])
        item["wins"] = max(int(item.get("wins") or 0), driver_wins.get(match.group(1), 0))
        ordered_drivers.append(item)
    if ordered_drivers:
        if json.dumps(ordered_drivers, sort_keys=True) != previous_drivers:
            driver_document["lastSuccessfulUpdate"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        driver_document["data"] = ordered_drivers
        driver_document["source"] = {"name": "formula1-official", "url": f"{BASE}/en/results/{year}/drivers"}
        driver_path.write_text(json.dumps(driver_document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    team_path = root / "standings_teams.json"
    team_document = json.loads(team_path.read_text(encoding="utf-8"))
    previous_teams = json.dumps(team_document["data"], sort_keys=True)
    aliases = {
        "red bull racing": "red bull",
        "racing bulls": "rb f1 team",
        "cadillac": "cadillac f1 team",
        "alpine": "alpine f1 team",
    }
    teams = {item["name"].casefold(): item for item in team_document["data"]}
    bundled_team_path = ROOT / "assets" / "data" / "f1" / str(year) / "standings_teams.json"
    if bundled_team_path.is_file():
        for item in json.loads(bundled_team_path.read_text(encoding="utf-8"))["data"]:
            teams.setdefault(item["name"].casefold(), item)
    parser = Tables()
    parser.feed(fetch(f"{BASE}/en/results/{year}/team"))
    ordered_teams: list[dict] = []
    for cells in parser.rows[1:]:
        if len(cells) < 3 or not cells[0].isdigit():
            continue
        key = cells[1].casefold()
        item = teams.get(key) or teams.get(aliases.get(key, ""))
        if item is None:
            continue
        item["position"] = int(cells[0])
        item["points"] = float(cells[2])
        wins = team_wins.get(key) or team_wins.get(item["name"].casefold(), 0)
        item["wins"] = max(int(item.get("wins") or 0), wins)
        ordered_teams.append(item)
    if ordered_teams:
        if json.dumps(ordered_teams, sort_keys=True) != previous_teams:
            team_document["lastSuccessfulUpdate"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        team_document["data"] = ordered_teams
        team_document["source"] = {"name": "formula1-official", "url": f"{BASE}/en/results/{year}/team"}
        team_path.write_text(json.dumps(team_document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(live: bool = False) -> None:
    # The latest season that has started (the next one only has a calendar).
    year = results_season(DATA / "f1", datetime.now(timezone.utc).year)
    root = DATA / "f1" / str(year)
    calendar = json.loads((root / "calendar.json").read_text(encoding="utf-8"))["data"]
    pages = race_pages(year)
    drivers, teams = metadata(root)
    fia_indexes: dict[str, str] = {}
    for event in calendar:
        if event.get("round") is None or event.get("cancelled"):
            continue
        page = page_for_event(event, pages)
        if page is None:
            continue
        race_id, slug = page
        path = root / event["resultsPath"]
        document = json.loads(path.read_text(encoding="utf-8"))
        sessions = {session["type"]: session for session in document["data"].get("sessions", [])}
        changed = False
        for scheduled in event.get("sessions", []):
            if scheduled.get("cancelled") or scheduled.get("timeTbc"):
                continue
            session_type = scheduled["type"]
            route = ROUTES.get(session_type)
            if route is None:
                continue
            target = sessions.get(session_type)
            # Existing classifications have already been verified. During the
            # live weekend query only completed, still-missing sessions so the
            # five-minute job reaches F1 quickly and does not hammer old pages.
            if live and target is not None and (
                target.get("results") and target.get("source", {}).get("name") == "formula1-official"
                or no_classification(target)
            ):
                continue
            start = datetime.fromisoformat(
                scheduled["startTimeUtc"].replace("Z", "+00:00")
            )
            if start > datetime.now(timezone.utc):
                continue
            if live and datetime.now(timezone.utc) - start > timedelta(days=3):
                continue
            try:
                body = fetch(f"{BASE}/en/results/{year}/races/{race_id}/{slug}/{route}")
            except RuntimeError as error:
                print(f"{event['name']} {session_type}: official source unavailable ({error})", file=sys.stderr)
                continue
            rows = official_rows(body, session_type, drivers, teams)
            if not rows:
                end = start + timedelta(minutes=int(scheduled.get("durationMinutes") or 60))
                if (
                    end <= datetime.now(timezone.utc)
                    and session_type in {"FP1", "FP2", "FP3"}
                    and "No results available" in body
                    and not (target and (target.get("results") or no_classification(target)))
                ):
                    try:
                        notice = fia_practice_notice(event, scheduled, year, fia_indexes)
                    except (RuntimeError, ValueError, OSError) as error:
                        print(f"{event['name']} {session_type}: FIA evidence unavailable ({error})", file=sys.stderr)
                        notice = None
                    if notice:
                        if target is None:
                            document["data"].setdefault("sessions", []).append(notice)
                        else:
                            target.clear()
                            target.update(notice)
                        sessions[session_type] = notice
                        changed = True
                        print(f"{event['name']} {session_type}: FIA confirms no timed laps; no classification issued")
                continue
            if target is None:
                target = {
                    "type": session_type,
                    "name": scheduled["name"],
                    "startTimeUtc": scheduled["startTimeUtc"],
                    "results": [],
                }
                document["data"].setdefault("sessions", []).append(target)
            target["results"] = rows
            target.pop("classificationStatus", None)
            target.pop("classificationReason", None)
            target.pop("evidenceUrls", None)
            target["source"] = {"name": "formula1-official", "url": f"{BASE}/en/results/{year}/races/{race_id}/{slug}/{route}"}
            document["updatedAt"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            changed = True
            print(f"{event['name']} {session_type}: {len(rows)} official rows")
        if changed:
            document["lastSuccessfulUpdate"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            document["source"] = {"name": "formula1-official", "url": f"{BASE}/en/results/{year}/races/{race_id}/{slug}/race-result"}
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # After the classifications, so a race imported just now counts. The live
    # lane fetches the standings only until they include the latest race.
    if not live or standings_behind(root):
        official_standings(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--live', action='store_true', help='Only recent sessions; never wait for standings or other series')
    main(parser.parse_args().live)
