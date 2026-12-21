# Secar

Flutter application backed by small, versioned JSON files generated from upstream motorsport APIs.

## Motorsport data backend

The app never consumes Jolpica responses directly. `scripts/fetch_data.py` adapts the upstream API to schema version 1 and publishes files atomically under:

```text
data/
├── manifest.json
├── series.json
└── f1/<year>/
    ├── calendar.json
    ├── standings_drivers.json
    ├── standings_teams.json
    └── events/<round>-<event>.json
```

All timestamps are UTC. Every document includes `schemaVersion`, `lastSuccessfulUpdate`, and `source`. If downloading or validation fails, the previously published `data/` directory remains untouched.

Run locally:

```bash
python -m unittest discover -s tests -v
python scripts/fetch_data.py --year 2026
```

On Windows, Python has no time-zone database; install it once with `python -m pip install tzdata` (the INDYCAR and INDY NXT schedules give US Eastern times).

GitHub Actions runs the same tests and refreshes data every six hours. Because GitHub's cron is best effort (it fires only every few hours in practice), the workflows hand over to a fresh run before they end whenever a session is due within eight hours. During a session they wait for the expected finish and then poll the official timing sources every minute, refreshing only the series that is awaiting a classification, until the result is published. The workflow can also be started manually with an optional season year.

Portraits are uniform head-and-shoulders crops of official studio photos (F1/F2/F3, FIA WEC, ELMS, IMSA, INDYCAR, INDY NXT, GT World Challenge) built by `scripts/official_headshots.py --collect --build` into `assets/portraits/faces/<series>/`; `scripts/enrich_driver_portraits.py` links them by driver name and drivers without a verified face fall back to initials.

The bundled 2026 WEC and IMSA calendars are curated from the official [FIA WEC](https://www.fiawec.com/) and [IMSA](https://www.imsa.com/) schedules by `scripts/seed_endurance_data.py`. Announced F1, WEC, IMSA, INDYCAR and INDY NXT next-season calendars are imported by `scripts/fetch_next_season.py`. The IMSA importer and daily checker both request the HTML at `https://www.imsa.com/<season>/schedule` (no trailing slash) and read the WeatherTech tab. The importer marks unconfirmed start times as TBC.

The 2026 INDYCAR and INDY NXT calendars come from the official [INDYCAR](https://www.indycar.com/) and [INDY NXT](https://www.indynxt.com/) sites and were published by `scripts/seed_indy_data.py`. Later seasons are read from the official schedule pages (`/Schedule?year=<season>`, race times in US Eastern time): a venue we already know keeps its circuit name and event name (matched by city, and by the distinctive words of the track name where a city has several venues), a new venue takes the official track name and the place in its event link, and races at the same venue in one season are named "… Race 1/2". `scripts/fetch_indycar_results.py` and `scripts/fetch_indynxt_results.py` import the classifications and standings of the latest season that has started, and set that season's race times from the official schedule on every run (paired by city, race number and closest date), so time changes and postponements are followed; an unavailable schedule only keeps the previous times.

`scripts/fetch_feeder_data.py` reads every F2 and F3 round from the season's race hub (`/en/racing/<season>`) and its round pages: the season being raced, and the next one as soon as the hub is published (until then the hub answers an error). A round keeps the event name and venue our data already uses for its circuit, otherwise those of the Formula 1 weekend it supports, so circuit maps, flags and lap records stay consistent across seasons.

The GT3 championships are shown as GT Europe (GT World Challenge Europe, Endurance and Sprint Cup rounds in one series with overall, Gold/Silver/Bronze and Endurance/Sprint Cup standings), GT America, GT Asia, GT Australia, GT International (Intercontinental GT Challenge) and British GT. They are imported by `scripts/fetch_gt3_results.py` from the official SRO websites on every refresh: calendar, timetable (local and GMT times), every session classification and class standings. Classifications come from the SRO HTML tables or the official timing PDFs (Natsoft in Australia and at Bathurst, the Suzuka timing service, the ADAC 24h Nürburgring result, of which only the GT3 class SP 9 is kept). Only GT3 cars are kept; GT4 sessions, rows and standings are skipped. Sessions missing from a published timetable are added from the official results index, and a classification whose entry list does not match the race grid (a support race filed under the wrong session) is rejected. `scripts/gt3_headshots.py` builds face crops for GT3 drivers into `assets/portraits/faces/gt3/` from official studio portraits (the driver's own SRO profile, their profile on another SRO championship, ELMS/Asian Le Mans/WEC, or a verified crop from another series) and, as a last resort, the lead image of the driver's Wikipedia article (exact name match, sharp single face, reviewed by eye); those Wikimedia Commons sources are listed in `data/sources/gt3_wikimedia_portraits.json`. Each GT3 championship can be switched on or off individually in Settings → GT3 championships.

Data is stored per season in `data/<series>/<season>/`. The importers produce the latest season that has started; `scripts/fetch_next_season.py` publishes the next season's calendar as soon as F1, FIA WEC, IMSA, INDYCAR or INDY NXT announce it (times not yet confirmed are marked TBC), `scripts/fetch_feeder_data.py` does the same for F2 and F3, and the GT3 importer follows the SRO sites when they switch to the next season. A new season therefore needs no code change. Its standings stay empty until the first race has been classified: the opening weekend's practice and qualifying results are published before them, and an empty table only fails validation once the season's first classified race is more than 48 hours old. The manifest lists every season in `publishedSeasons`; the app shows all of them in the calendar and the current one in standings (`availableSeasons` keeps only the current season for older app versions). `python scripts/audit_results.py [--online]` checks every published classification (missing sessions, position gaps, duplicate cars, foreign entry lists, standings order, and F1 winners against the Jolpica archive).

Each event shows the fastest race lap of the series' latest meeting at the circuit ("1:46.396 • crew (2026)"), written by the importers from the official timing (F1: all-time race lap record; GT Asia and British GT best laps come from the TSL Timing race PDFs, as the SRO tables only give race times). Rounds still to come get the fastest lap the same series set at that circuit in an earlier meeting (`scripts/carry_lap_records.py`); for circuits not raced in the published seasons, earlier official records with their sources are kept in `data/sources/earlier_lap_records.json`.

FIA WEC classifications are read from Al Kamel's official timing documents, listed in the public season manifest (`https://files.alkamelcloud.com/wec/manifests/results_<season>.json`) since the timing site became a JavaScript app in October 2026. Published data is protected against failing or lagging sources: an importer that finds no timing documents fails instead of writing empty results, a series whose new output lost most of its classifications keeps its published data, and standings never go back to a table with fewer points than one published in the last 12 hours (a job that started before a race cannot overwrite the updated standings when it publishes later). After a race the F1 lane keeps polling formula1.com every minute until the standings include it; F1 wins are counted from the official race classifications. GT3 sessions that the organiser classifies only in timing PDFs missing from the timetable (Bathurst's combined qualifying and Pole Battle, the 24h N?rburgring qualifying) are added from the PDFs; sessions without any official classification are shown as completed, not as scheduled.

An empty source response is not proof that a session has no classification. For an untimed F1 practice, the importer verifies the FIA lap-times and race-control reports (including the chequered flag) and records `classificationStatus: "not-issued"` with the reason and source instead of inventing standings or polling indefinitely. The app explains this outcome; `result_status.py` keeps it distinct from actual results and preserves it across empty refreshes and concurrent publication. F1 refresh staging copies the published season first, retries empty historical sessions, and never lets an empty secondary response erase verified results.

Event details list every session in reverse chronological order, including scheduled sessions and sessions without a classification. Only the newest classified race is expanded by default; before any race result is available, the newest published session is expanded instead. All other sessions start collapsed and can be opened individually. The defaults reset when changing events or receiving a newer race classification.

Newly announced events can appear online after an app was installed. Their result documents are fetched independently of the bundled fallback: a missing local asset cannot block valid online results in any series. When neither source is available, the app shows a recoverable download error rather than a filesystem error. The GT3 importer also filters GT2/GT4-only events at calendar level, not only from classification rows. In particular, the [Greater Bay Area SRO GT Cup regulations](https://www.macau.grandprix.gov.mo/uploads/media/page/regulations/2026/Greater_Bay_Area_GT_Cup_GT4.pdf) specify GT4 cars; that cup is not a GT3 championship round.

Because these curated calendars (F2/F3, WEC, IMSA, INDYCAR, INDY NXT) are not rebuilt from a live API like F1, the `Check official schedules` workflow runs `scripts/check_schedules.py` once per day and when its checking/import code changes. It compares the upcoming events of every unfinished season in `data/` with the official FIA WEC, F2, F3, IMSA, INDYCAR and INDY NXT schedule pages (INDYCAR and INDY NXT by the venue's city) and reports in a single `Official schedule changed` issue. The run fails only when something needs fixing: an event was cancelled, added or moved (exit 1), an official page changed so that it can no longer be parsed or was removed (exit 2), or a calendar could not be verified for 14 days in a row (exit 2). A source that is temporarily unreachable or blocks GitHub's runners (HTTP 401/403/408/425/429/5xx, bot-protection pages, timeouts, network errors) only produces a warning on the run. An official page that changed while a backup still verified the calendar opens the issue without failing the run, as does an announced IMSA next-season calendar that is missing locally (the other series import theirs automatically; IMSA's import accepts only venues we already know and, while imsa.com blocks GitHub, depends on the Wikipedia backup, so its announcement is also detected from the backups below). The issue is opened (or reopened) only while something needs attention and closed once nothing does; its description always holds the latest report and the first unverified day of each calendar, even while closed. Completed seasons are not fetched from potentially retired archive pages, but next-season discovery still runs. Run it locally with `PYTHONPATH=scripts python scripts/check_schedules.py`. Result importers match official classifications to calendar events by venue and race day, never by position, so a changed calendar cannot shift results onto the wrong round.

imsa.com answers GitHub-hosted runners with HTTP 403. For IMSA, the checker therefore uses the first of these sources that can be read and parsed: the official schedule page, IMSA's WeatherTech competitor page (weekend dates by city), the English Wikipedia season article (Schedule table via the MediaWiki API) and RacingCalendar.net. Comparisons with Wikipedia or RacingCalendar.net are labelled unofficial (a warning on the run); a difference found there still fails the run. While the official page is blocked and no official next-season calendar has been published, `scripts/fetch_next_season.py` takes the next IMSA season from the same Wikipedia article (race days and lengths, times TBC, venues we already know only) with the source `wikipedia-next-season-calendar` and the article's URL; the official page replaces it as soon as it can be read, and an official calendar is never replaced by the backup.

## Flutter application

The application uses a feature-first structure with Riverpod, a shared light/dark design system, responsive phone/desktop navigation, and a complete offline season snapshot. It includes:

- the complete season calendar with an option to show or hide past events;
- session results for completed rounds and driver/constructor standings;
- Polish and English interfaces;
- event times displayed either in the user's local time or the circuit's local time.

It tries the versioned GitHub data first, checking freshness independently for each series and season. A missing, malformed or older feed keeps only its own bundled fallback without blocking other updates. A valid newer calendar replaces that series-season's event list, so removed rounds do not reappear from the offline snapshot. Newly published seasons do not need to be newer than an unrelated bundled series.

During the app session, later outages and overlapping older responses retain the last verified online calendar instead of reviving an older bundled snapshot. Restarting offline still uses the bundled snapshot. App CI validates that snapshot at its recorded timestamps, not against live results first published after it was bundled. Widget, visual-regression and store-screenshot tests of bundled data likewise run at the snapshot time (`test/support/bundle_snapshot.dart`; the app reads time through `package:clock`), so they cannot start failing as real time passes.

Standings keep the incomplete-table safeguards but accept a complete, newer official correction even when points or wins decrease. Neither the driver nor the team document may be older than its bundled counterpart, and at least one must be newer; undated legacy feeds retain the conservative points/wins checks. Official F1 standings changes refresh those timestamps. Duration enrichment preserves positive published session lengths and estimates only missing or invalid values, so official race lengths are not overwritten by event-name guesses.

Track-local displays use the year and wall-clock fields in the circuit timestamp, independently of the phone's time zone and daylight-saving transitions. Driver portraits use only the verified bundled face crops; obsolete remote-image cropping and zoom paths are not used.

```bash
flutter pub get
flutter analyze
flutter test
flutter run
```

On Windows, `run_app.bat` starts the web version using the bundled Flutter SDK. The debug Android package is created at `build/app/outputs/flutter-apk/app-debug.apk`.

CI verifies formatting, static analysis, widget and visual-regression tests, and both web and Android builds.

## Publishing to Google Play

Releases are published through the Google Play Developer API, without a browser login:

```powershell
python -m pip install google-auth requests cryptography
powershell -File scripts/release_android.ps1 -Notes "What changed"
```

Keep the existing upload keystore outside every checkout: `key.properties` in `SECAR_SIGNING_DIR` and, for a relative `storeFile`, the keystore under its `app` subfolder. The signing-directory default is `%USERPROFILE%\.secar\signing`; it is never read from the main checkout automatically. `SECAR_SIGNING_DIR`, `SECAR_FLUTTER`, `PUB_CACHE` and `GRADLE_USER_HOME` accept process or persistent user environment settings. The release script resolves drive aliases in the Pub cache and uses an isolated, non-incremental Kotlin compilation so a moved worktree cannot reuse stale cross-drive compiler state. An existing `android/key.properties` is never overwritten, and the temporary signing file is removed after success or failure.

The script builds the bundle for the version in `pubspec.yaml`, checks it is signed with the Secar upload key, uploads it to the closed testing track (Alpha) at 100% and sends it for Google's review (`-BuildOnly` builds and verifies the signed bundle without calling Google Play; `-NoCommit` validates and discards instead; `python scripts/publish_play.py --check` lists the tracks). It authenticates as the `secar-play-publisher@secar-publishing.iam.gserviceaccount.com` service account (Google Cloud project `secar-publishing`). Release publishing needs app-scoped read and testing-release access; store-listing publishing additionally needs "Manage store presence" (which Google couples with policy-declaration access). Neither script needs administrator, production-release or financial-report access. Its key is stored outside the repository in `%USERPROFILE%\.secar\play-publisher.json` (or `SECAR_PLAY_KEY`); never commit it. To revoke access, remove the user in Play Console > Users and permissions or delete the key in Google Cloud.

### Store listing and promotion assets

The PL/EN descriptions are in `play_store/listing-<locale>.txt`. Localized screenshots and feature graphics are generated from the actual Flutter app and bundled published data, not concept art. They do not claim live timing, immediate classifications or available e-sports integrations.

```powershell
flutter test test\play_store_screenshots_test.dart --dart-define=STORE_VIDEO=true
python scripts\create_play_store_assets.py --video --ffmpeg "D:\path\to\ffmpeg.exe"
python scripts\publish_store_listing.py
python scripts\publish_store_listing.py --commit
```

Capture files stay in `.tmp/marketing-captures`; only final JPEGs, previews and the short MP4s belong in `play_store/`. The compositor uses Pillow and the bundled licensed fonts. Screenshots are 1080x1920 RGB JPEGs; feature graphics are 1024x500. The video is a 1080x1920, 24 fps demonstration with actual in-app scrolling and localized captions, without music or broadcast footage.

The listing publisher reuses the existing Play credentials, validates text and images, backs up the old copy and graphics under ignored `release/store-backups`, and verifies content hashes and ordering before and after commit. `--expect-backup <metadata.json>` refuses concurrent edits. `--commit` sends the store changes for review: this app's Play configuration rejects the API's `changesNotSentForReview` parameter, so API commits cannot be treated as unsubmitted drafts. It never uploads a bundle or changes release tracks, prices, countries or permissions. The publisher account's ability to edit store listings must be verified separately from its release permissions.

Accessibility descriptions are prepared in each locale's `alt-text.txt`. The Developer API does not expose image alt text; use the descriptions if an alt-text field is available in Play Console. The current asset viewer exposes private organizational tags instead, which are not a substitute for public alt text and do not influence ranking. A store video requires a real YouTube URL, not an MP4 upload: public or unlisted, age-unrestricted, embeddable and ad-free. Approved links are saved as `play_store/<locale>/video-url.txt`. Unchanged image hashes are retained on subsequent edits so their ordering, IDs and any Console-only metadata are not needlessly replaced. Community/media copy is in `promotion-<locale>.txt`; preparing it does not authorize posting, messaging or paid advertising.

## Circuit assets

The bundled circuit layout SVGs come from the open-source [F1DB](https://github.com/f1db/f1db) project and are used under CC BY 4.0. A copy of the license is included at `assets/circuits/F1DB-LICENSE.txt`.

Additional endurance layouts are adapted from the open [Pixelsonly Racing Circuits](https://github.com/pixelsonly/pixelsonly-racing-circuits) collection; per-file Wikimedia licensing and attribution is included at `assets/circuits/PIXELSONLY-ASSET-LICENSES.md`. Selected IndyCar layouts come from the public iRacing track-map CDN and are used for circuit identification only.

The GT3 circuit layouts are F1DB maps (CC BY 4.0), the Pixelsonly Sonoma map (CC BY-SA 4.0) and outlines traced from OpenStreetMap raceway geometry (© OpenStreetMap contributors, ODbL 1.0); sources, licences and OSM way/relation ids are listed in `assets/circuits/GT-CIRCUIT-SOURCES.md`.

F1, FIA WEC and IMSA marks remain trademarks of their respective owners. Their Wikimedia logo files are used only to identify the selected series. The iRacing logo is sourced from Wikimedia Commons under CC BY 4.0; the Le Mans Ultimate artwork is sourced from its official Steam media.
