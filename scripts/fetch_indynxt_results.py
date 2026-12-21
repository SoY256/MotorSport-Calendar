"""Store completed INDY NXT classifications from the official API.

The season is the latest one that has started (``seasons.results_season``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from datetime import datetime, timezone

from fetch_indycar_results import (
    ROOT, completed_events, display_lap_time, get, matched_official_events, slug, sync_race_times,
)
from seasons import results_season

API = "https://www.indynxt.com/api/results"
SERIES_ID = "09341e09-3216-4f89-a45f-db697d72ee13"
DRIVER_COUNTRIES = {
    "enzo-fittipaldi": "BRA", "nikita-johnson": "USA", "tymek-kucharczyk": "POL", "max-taylor": "USA",
    "lochie-hughes": "AUS", "alessandro-de-tullio": "USA", "myles-rowe": "USA", "jack-beeton": "AUS",
    "matteo-nannini": "ITA", "jm-correa": "USA", "josh-pierson": "USA", "max-garcia": "USA",
    "seb-murray": "GBR", "salvador-de-alba": "MEX", "niels-koolen": "NLD", "bryce-aron": "USA",
    "jordan-missig": "USA", "nicolas-stati": "AUS", "colin-kaminsky": "USA", "james-roe": "IRL",
    "alexander-koreiba": "USA", "nicholas-monteiro": "BRA", "carson-etter": "USA", "ricardo-escotto": "MEX",
    "nolan-allaer": "USA", "jacob-abel": "USA", "bart-harrison": "USA", "yuven-sundaramoorthy": "USA",
}
TEAM_COLORS = {"hmd-motorsports": "#202A44", "andretti-global": "#E31B23", "abel-motorsports": "#111111",
               "cape-motorsports-powered-by-ecr": "#00A3E0", "chip-ganassi-racing": "#0B5BA7",
               "a-j-foyt-enterprises": "#D71920", "cusick-morgan-motorsports": "#8BC34A", "juncos-hollinger-racing": "#4A148C"}


def main() -> None:
    data_root = Path(os.environ.get("MOTORSPORT_DATA_ROOT", ROOT / "assets" / "data"))
    season = results_season(data_root / "indynxt", datetime.now(timezone.utc).year)
    root = data_root / "indynxt" / str(season)
    calendar_path = root / "calendar.json"
    calendar_doc = json.loads(calendar_path.read_text(encoding="utf-8"))
    completed = completed_events(API, SERIES_ID, season)
    events = calendar_doc["data"]
    sync_race_times("indynxt", season, events)
    updated = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    entrant_points: dict[str, float] = {}
    driver_teams: dict[str, str] = {}
    team_names: dict[str, str] = {}
    for event, race, details in matched_official_events(API, events, completed):
        timed = [row for row in details.get("records", []) if row.get("BestLapTime")]
        if timed:
            fastest = min(timed, key=lambda row: row["BestLapTime"])
            event["circuit"]["lapRecord"] = (
                f"{display_lap_time(fastest['BestLapTime'])} • {fastest['DriverName']} ({season})")
        rows = []
        for raw in details.get("records", []):
            team = raw.get("TeamName") or ""
            team_id = slug(team)
            driver_teams[raw.get("DriverName") or ""] = team_id
            team_names[team_id] = team
            entrant_points[team_id] = entrant_points.get(team_id, 0) + float(raw.get("PointsEarned") or 0)
            rows.append({
                "position": raw.get("PositionFinish"), "positionText": str(raw.get("PositionFinish") or "–"),
                "driver": {"id": slug(raw.get("DriverName") or "driver"), "code": "", "givenName": raw.get("FirstName"), "familyName": raw.get("LastName"), "nationality": DRIVER_COUNTRIES.get(slug(raw.get("DriverName") or ""))},
                "team": {"id": team_id, "name": team, "color": TEAM_COLORS.get(team_id, "#607D8B")}, "carNumber": raw.get("CarNumber"),
                "time": raw.get("ElapsedTime") or raw.get("Difference"), "laps": raw.get("LapsComplete"),
                "points": raw.get("PointsEarned"), "status": raw.get("Status"), "classified": raw.get("Status") == "Running", "components": {},
            })
        if not rows:
            raise RuntimeError(f"No official records for {details.get('EventName')}")
        payload = {"schemaVersion": 1, "lastSuccessfulUpdate": updated,
                   "source": {"name": "official-indynxt", "url": f"{API}/EventsSessionDetails?id={race['EventsSessionID']}"},
                   "data": {"eventId": event["id"], "sessions": [{"type": "R", "name": "Race", "startTimeUtc": event["sessions"][-1]["startTimeUtc"], "results": rows}]}}
        (root / event["resultsPath"]).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    calendar_doc["lastSuccessfulUpdate"] = updated
    calendar_path.write_text(json.dumps(calendar_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    point_summary_url = f"{API}/YearPointSummary?year={season}&id={SERIES_ID}"
    point_summary = get(point_summary_url)
    drivers = []
    for raw in point_summary.get("DriverList", []):
        name = raw.get("DriverName") or "Unknown"
        parts = name.rsplit(" ", 1)
        drivers.append({"position": raw.get("OverallPosition"), "points": raw.get("TotalPoints", 0),
                        "wins": raw.get("TotalWins", 0), "id": slug(name), "code": "",
                        "givenName": parts[0], "familyName": parts[-1] if len(parts) > 1 else "",
                        "nationality": DRIVER_COUNTRIES.get(slug(name)), "teamIds": [driver_teams[name]] if name in driver_teams else [],
                        "teamNames": [team_names[driver_teams[name]]] if name in driver_teams else [],
                        "teamColors": [TEAM_COLORS.get(driver_teams[name], "#607D8B")] if name in driver_teams else []})
    driver_doc = {"schemaVersion": 1, "lastSuccessfulUpdate": updated,
                  "source": {"name": "official-indynxt", "url": point_summary_url}, "data": drivers}
    (root / "standings_drivers.json").write_text(json.dumps(driver_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    teams = [{"position": position, "points": points, "wins": 0, "id": team_id,
              "name": team_names.get(team_id, team_id.replace("-", " ").title()), "color": TEAM_COLORS.get(team_id, "#607D8B"), "nationality": None}
             for position, (team_id, points) in enumerate(sorted(entrant_points.items(), key=lambda item: item[1], reverse=True), 1)]
    team_doc = {"schemaVersion": 1, "lastSuccessfulUpdate": updated,
                "source": {"name": "derived-from-official-indynxt-results", "url": "https://www.indynxt.com/Results"}, "data": teams}
    (root / "standings_teams.json").write_text(json.dumps(team_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
