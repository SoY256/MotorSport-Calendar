import 'package:clock/clock.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:secar/app/app.dart';
import 'package:secar/core/series_catalog.dart';
import 'package:secar/core/widgets/racing_ui.dart';
import 'package:secar/features/calendar/data/calendar_repository.dart';
import 'package:secar/features/calendar/domain/circuit_metadata.dart';
import 'package:secar/features/calendar/domain/race_event.dart';
import 'package:secar/features/calendar/presentation/calendar_providers.dart';
import 'package:secar/features/settings/domain/app_settings.dart';
import 'package:secar/features/settings/presentation/settings_controller.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:secar/features/settings/presentation/notification_settings.dart';

import 'support/bundle_snapshot.dart';

void main() {
  for (final brightness in Brightness.values) {
    testWidgetsAtBundleSnapshot(
      'completed events have a subtle distinct background in $brightness',
      (tester) async {
        final calendar = await tester.runAsync(
          () => AssetCalendarRepository().load(),
        );
        SharedPreferences.setMockInitialValues({});
        tester.platformDispatcher.platformBrightnessTestValue = brightness;
        addTearDown(tester.platformDispatcher.clearPlatformBrightnessTestValue);
        await tester.pumpWidget(
          ProviderScope(
            overrides: [
              calendarRepositoryProvider.overrideWithValue(
                _LoadedCalendarRepository(calendar!),
              ),
            ],
            child: const MotorsportCalendarApp(),
          ),
        );
        await tester.pumpAndSettle();
        final completed = find.byWidgetPredicate(
          (widget) =>
              widget is Card && widget.key.toString().contains('-completed'),
        );
        final upcoming = find.byWidgetPredicate(
          (widget) =>
              widget is Card && widget.key.toString().contains('-upcoming'),
        );
        await _scrollTo(tester, upcoming);
        expect(upcoming, findsWidgets);
        final upcomingColor = tester.widget<Card>(upcoming.first).color;
        // The list is built lazily: completed rounds exist once scrolled to.
        await _scrollTo(tester, completed);
        expect(completed, findsWidgets);
        expect(tester.widget<Card>(completed.first).color, isNotNull);
        expect(upcomingColor, isNull);
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox.shrink());
      },
    );
  }
  test('session reminders subtract lead time across day boundaries', () {
    final start = DateTime.utc(2026, 10, 10, 15);
    expect(NotificationPreferences.reminderTime(start, 0), start);
    expect(
      NotificationPreferences.reminderTime(start, 15),
      DateTime.utc(2026, 10, 10, 14, 45),
    );
    expect(
      NotificationPreferences.reminderTime(start, 120),
      DateTime.utc(2026, 10, 10, 13),
    );
    expect(
      NotificationPreferences.reminderTime(start, 2880),
      DateTime.utc(2026, 10, 8, 15),
    );
    expect(NotificationPreferences.leadLabel(1440, false), '1 day');
    expect(NotificationPreferences.leadLabel(2880, false), '2 days');
  });
  test('notification groups include qualifying and sprint sessions', () {
    expect(NotificationPreferences.kind('R2'), 'race');
    expect(NotificationPreferences.kind('QUALIFYING_1_GROUP_A'), 'qualifying');
    expect(NotificationPreferences.kind('TEST_SESSION_1'), 'practice');
    expect(NotificationPreferences.kind('FP3'), 'practice');
    expect(NotificationPreferences.kind('Q'), 'qualifying');
    expect(NotificationPreferences.kind('SQ'), 'qualifying');
    expect(NotificationPreferences.kind('R'), 'race');
    expect(NotificationPreferences.kind('SPRINT'), 'race');
  });
  test('fresh installations default to English', () {
    expect(AppSettings().language, AppLanguage.english);
  });

  test('lap records are selected by racing series', () {
    final spa = metadataForCircuit('Circuit de Spa-Francorchamps');
    expect(
      spa.lapRecordFor('f1', 'Circuit de Spa-Francorchamps'),
      contains('Sergio Pérez'),
    );
    expect(
      spa.lapRecordFor('f2', 'Circuit de Spa-Francorchamps'),
      contains('Rafael Câmara'),
    );
    expect(
      spa.lapRecordFor('wec', 'Circuit de Spa-Francorchamps'),
      contains('Stoffel Vandoorne'),
    );
    expect(spa.lapRecordFor('imsa', 'Circuit de Spa-Francorchamps'), isNull);
  });

  test(
    'WEC standings include complete Hypercar and LMGT3 classifications',
    () async {
      final standings = await AssetCalendarRepository().loadStandings(
        'wec',
        2026,
      );
      final hypercarDrivers = standings.drivers.where(
        (item) => item.category == 'HYPERCAR',
      );
      final lmgt3Drivers = standings.drivers.where(
        (item) => item.category == 'LMGT3',
      );
      final hypercarTeams = standings.teams.where(
        (item) => item.category == 'HYPERCAR',
      );
      final lmgt3Teams = standings.teams.where(
        (item) => item.category == 'LMGT3',
      );

      expect(hypercarDrivers.length, greaterThanOrEqualTo(51));
      expect(lmgt3Drivers.length, greaterThanOrEqualTo(58));
      expect(hypercarTeams, hasLength(8));
      expect(lmgt3Teams, hasLength(18));
      expect(
        standings.drivers.every((item) => item.nationality.isNotEmpty),
        isTrue,
      );
      expect(standings.drivers.any((item) => item.wins > 0), isTrue);
      expect(standings.teams.any((item) => item.wins > 0), isTrue);

      final hypercarById = {for (final item in hypercarDrivers) item.id: item};
      for (final id in [
        'rene-rast',
        'robin-frijns',
        'kamui-kobayashi',
        'mike-conway',
        'nyck-de-vries',
      ]) {
        expect(hypercarById[id], isNotNull);
        expect(hypercarById[id]!.points, greaterThan(0));
      }

      final manufacturers = {for (final item in hypercarTeams) item.name: item};
      expect(manufacturers['Toyota'], isNotNull);
      expect(manufacturers['BMW'], isNotNull);
      expect(manufacturers['Toyota']!.points, greaterThan(0));
      expect(manufacturers['BMW']!.points, greaterThan(0));
    },
  );

  test(
    'IMSA standings contain one fully illustrated row per driver and class',
    () async {
      final standings = await AssetCalendarRepository().loadStandings(
        'imsa',
        2026,
      );
      final driverKeys = standings.drivers
          .map((item) => '${item.category}:${item.id}')
          .toSet();
      final teamKeys = standings.teams
          .map((item) => '${item.category}:${item.id}')
          .toSet();

      expect(standings.drivers, hasLength(265));
      expect(driverKeys, hasLength(standings.drivers.length));
      expect(teamKeys, hasLength(standings.teams.length));
      expect(standings.drivers.every((item) => item.imageUrl != null), isTrue);
      expect(
        standings.drivers.every(
          (item) => item.imageUrl!.startsWith('assets/portraits/faces/'),
        ),
        isTrue,
      );
    },
  );

  test(
    'truncated remote standings cannot replace complete bundled data',
    () async {
      final repository = NetworkFirstCalendarRepository(
        fallback: AssetCalendarRepository(),
        client: MockClient(
          (_) async => http.Response(
            '{"data":[]}',
            200,
            headers: {'content-type': 'application/json'},
          ),
        ),
      );

      final standings = await repository.loadStandings('wec', 2026);

      final bundled = await AssetCalendarRepository().loadStandings(
        'wec',
        2026,
      );
      expect(standings.drivers, hasLength(bundled.drivers.length));
      expect(standings.teams, hasLength(26));
      expect(standings.drivers.any((item) => item.wins > 0), isTrue);
    },
  );

  test(
    'remote results for a different event fall back to bundled results',
    () async {
      final fallback = AssetCalendarRepository();
      final calendar = await fallback.load();
      final event = calendar.events.firstWhere(
        (item) => item.seriesId == 'f1' && item.round == 1,
      );
      final repository = NetworkFirstCalendarRepository(
        fallback: fallback,
        client: MockClient(
          (_) async => http.Response(
            '''{"data":{"eventId":"incomplete","sessions":[{"type":"R","name":"Race","startTimeUtc":"2026-01-01T00:00:00Z","results":[{"position":1,"positionText":"1","driver":{"id":"x","givenName":"Test","familyName":"Driver"},"team":{"name":"Test Team","color":"#000000"},"components":{}}]}]}}''',
            200,
            headers: {'content-type': 'application/json'},
          ),
        ),
      );

      final results = await repository.loadResults(event);

      expect(results.sessions, isNotEmpty);
      expect(
        results.sessions
            .expand((session) => session.results)
            .every((result) => (result.driver.nationality ?? '').isNotEmpty),
        isTrue,
      );
    },
  );

  test('empty same-event remote data cannot erase bundled results', () async {
    final fallback = AssetCalendarRepository();
    final calendar = await fallback.load();
    final event = calendar.events.firstWhere(
      (item) => item.seriesId == 'f1' && item.round == 13,
    );
    final bundled = await fallback.loadResults(event);
    final repository = NetworkFirstCalendarRepository(
      fallback: fallback,
      client: MockClient(
        (_) async => http.Response(
          '{"data":{"eventId":"${event.id}","sessions":[]}}',
          200,
          headers: {'content-type': 'application/json'},
        ),
      ),
    );

    final results = await repository.loadResults(event);

    expect(results.sessions, hasLength(bundled.sessions.length));
    expect(
      results.sessions.every((session) => session.results.isNotEmpty),
      isTrue,
    );
  });

  test('bundled F1 fallback contains every completed European run', () async {
    final repository = AssetCalendarRepository();
    final calendar = await repository.load();

    for (final round in [13, 14, 15]) {
      final event = calendar.events.firstWhere(
        (item) => item.seriesId == 'f1' && item.round == round,
      );
      final results = await repository.loadResults(event);

      expect(
        results.sessions.where((session) => session.results.isNotEmpty),
        isNotEmpty,
        reason: 'F1 round $round must not ship with an empty fallback',
      );
    }
  });

  test('missing F1 session results are loaded directly from Jolpica', () async {
    final event = RaceEvent(
      id: 'round_live',
      seriesId: 'f1',
      season: 2026,
      round: 1,
      name: 'Live Grand Prix',
      cancelled: false,
      circuit: const Circuit(name: 'Live Circuit'),
      sessions: [
        RaceSession(
          type: 'FP1',
          name: 'Practice 1',
          startTimeUtc: clock.now().toUtc().subtract(const Duration(hours: 3)),
          cancelled: false,
          durationMinutes: 60,
        ),
      ],
      resultsPath: 'events/live.json',
    );
    final repository = NetworkFirstCalendarRepository(
      fallback: _EmptyResultsRepository(event),
      client: MockClient((request) async {
        if (request.url.host == 'api.jolpi.ca') {
          return http.Response(
            '''{"data":{"code":"FP1","title":"Practice 1","timestamp":"2026-09-24T12:00:00Z","results":[{"position":1,"position_text":"1","driver":{"id":"driver","abbreviation":"DRV","given_name":"Test","family_name":"Driver","country_code":"POL"},"team":{"id":"team","name":"Test Team","primary_color":"E10600"},"time":"1:20.000","points":0,"status":"Finished","components":{}}]}}''',
            200,
            headers: {'content-type': 'application/json'},
          );
        }
        return http.Response('Not found', 404);
      }),
    );

    final results = await repository.loadResults(event);

    expect(results.sessions, hasLength(1));
    expect(results.sessions.single.type, 'FP1');
    expect(results.sessions.single.results.single.driver.familyName, 'Driver');
  });

  test(
    'official driver portraits are attached to supported standings',
    () async {
      final repository = AssetCalendarRepository();
      final expectedMinimum = {
        'f1': 20,
        'f2': 17,
        'f3': 24,
        'indycar': 30,
        'indynxt': 28,
      };
      for (final entry in expectedMinimum.entries) {
        final standings = await repository.loadStandings(entry.key, 2026);
        expect(
          standings.drivers.where((driver) => driver.imageUrl != null).length,
          greaterThanOrEqualTo(entry.value),
          reason: entry.key,
        );
      }
    },
  );

  testWidgetsAtBundleSnapshot('calendar fits a narrow phone without overflow', (
    tester,
  ) async {
    SharedPreferences.setMockInitialValues({});
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);

    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          calendarRepositoryProvider.overrideWithValue(
            AssetCalendarRepository(),
          ),
        ],
        child: const MotorsportCalendarApp(),
      ),
    );
    addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
    await tester.pump(const Duration(seconds: 1));
    await tester.tap(find.text('Calendar'));
    await tester.pump(const Duration(milliseconds: 500));

    expect(tester.takeException(), isNull);
  });

  testWidgetsAtBundleSnapshot(
    'settings tiles use logos without visible name captions',
    (tester) async {
      SharedPreferences.setMockInitialValues({});
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            calendarRepositoryProvider.overrideWithValue(
              AssetCalendarRepository(),
            ),
          ],
          child: const MotorsportCalendarApp(),
        ),
      );
      addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
      await tester.pump(const Duration(seconds: 1));
      await tester.tap(find.text('Settings'));
      await tester.pump(const Duration(seconds: 1));

      expect(find.text('iRacing'), findsNothing);
      expect(find.text('Le Mans Ultimate'), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgetsAtBundleSnapshot(
    'Android back restores visited views before asking to exit',
    (tester) async {
      SharedPreferences.setMockInitialValues({});
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            calendarRepositoryProvider.overrideWithValue(
              AssetCalendarRepository(),
            ),
          ],
          child: const MotorsportCalendarApp(),
        ),
      );
      addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
      await tester.pump(const Duration(seconds: 1));

      await tester.tap(find.byIcon(Icons.tune_outlined));
      await tester.pump(const Duration(milliseconds: 300));
      expect(
        tester.widget<NavigationBar>(find.byType(NavigationBar)).selectedIndex,
        4,
      );

      await tester.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.byIcon(Icons.emoji_events_outlined),
        ),
      );
      await tester.pump(const Duration(milliseconds: 500));

      await tester.binding.handlePopRoute();
      await tester.pump(const Duration(milliseconds: 300));
      expect(
        tester.widget<NavigationBar>(find.byType(NavigationBar)).selectedIndex,
        4,
      );

      await tester.binding.handlePopRoute();
      await tester.pump(const Duration(milliseconds: 300));
      expect(
        tester.widget<NavigationBar>(find.byType(NavigationBar)).selectedIndex,
        0,
      );

      await tester.binding.handlePopRoute();
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.byType(AlertDialog), findsOneWidget);
      expect(find.byType(TextButton), findsOneWidget);
      expect(find.byType(FilledButton), findsOneWidget);

      await tester.tap(find.byType(TextButton));
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.byType(AlertDialog), findsNothing);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgetsAtBundleSnapshot('portrait standings fit a narrow phone', (
    tester,
  ) async {
    SharedPreferences.setMockInitialValues({});
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          calendarRepositoryProvider.overrideWithValue(
            AssetCalendarRepository(),
          ),
        ],
        child: const MotorsportCalendarApp(),
      ),
    );
    addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 200)),
    );
    await tester.pump(const Duration(seconds: 1));
    await tester.tap(find.text('Standings'));
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 200)),
    );
    await tester.pump(const Duration(seconds: 1));
    expect(tester.takeException(), isNull);
  });

  testWidgetsAtBundleSnapshot(
    'one season at a time: list, details and standings per year',
    (tester) async {
      final calendar = await tester.runAsync(
        () => AssetCalendarRepository().load(),
      );
      expect(calendar!.events.map((event) => event.season).toSet(), {
        2026,
        2027,
      });
      SharedPreferences.setMockInitialValues({});
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            calendarRepositoryProvider.overrideWithValue(
              _LoadedCalendarRepository(calendar),
            ),
          ],
          child: const MotorsportCalendarApp(),
        ),
      );
      addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
      await tester.pump(const Duration(seconds: 1));
      final title = RegExp(r'^(SEASON|SEZON) (\d{4})$');
      String season() => find
          .textContaining(title)
          .evaluate()
          .map((element) => (element.widget as Text).data!)
          .first
          .split(' ')
          .last;

      // The season being raced is shown first; the next one is one tap away.
      expect(season(), '2026');
      expect(find.text('2026'), findsOneWidget);
      expect(find.text('2027'), findsOneWidget);
      await tester.tap(find.text('2027'));
      await tester.pump(const Duration(milliseconds: 500));
      expect(season(), '2027');

      await tester.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.byIcon(Icons.emoji_events_outlined),
        ),
      );
      for (var i = 0; i < 10; i++) {
        await tester.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 100)),
        );
        await tester.pump(const Duration(milliseconds: 100));
      }
      expect(find.textContaining(RegExp('starts on|rusza')), findsOneWidget);

      await tester.tap(find.text('2026'));
      for (var i = 0; i < 10; i++) {
        await tester.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 100)),
        );
        await tester.pump(const Duration(milliseconds: 100));
      }
      expect(find.text('Andrea Kimi Antonelli'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );
  test('saved GT Europe cup selections migrate to the merged series', () {
    expect(migrateSeriesIds({'f1', 'gtwc-sprint', 'gtwc-endurance'}), {
      'f1',
      'gtwc-europe',
    });
    expect(seriesLabel('igtc'), 'GT INTERNATIONAL');
  });

  testWidgetsAtBundleSnapshot(
    'GT3 championships can be switched on and off in settings',
    (tester) async {
      final calendar = await tester.runAsync(
        () => AssetCalendarRepository().load(),
      );
      expect(
        calendar!.events.map((event) => event.seriesId).toSet(),
        containsAll(gt3SeriesIds),
      );
      SharedPreferences.setMockInitialValues({});
      await tester.pumpWidget(
        ProviderScope(
          overrides: [
            calendarRepositoryProvider.overrideWithValue(
              _LoadedCalendarRepository(calendar),
            ),
          ],
          child: const MotorsportCalendarApp(),
        ),
      );
      await tester.pump(const Duration(seconds: 1));
      final container = ProviderScope.containerOf(
        tester.element(find.byType(MotorsportCalendarApp)),
      );
      expect(
        container.read(settingsProvider).motorsportCategories,
        containsAll(gt3SeriesIds),
      );

      await tester.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.byIcon(Icons.tune_outlined),
        ),
      );
      await tester.pump(const Duration(milliseconds: 500));
      await _scrollTo(tester, find.byKey(const ValueKey('gt3-all')));
      await tester.tap(find.byKey(const ValueKey('gt3-all')));
      await tester.pump(const Duration(milliseconds: 300));
      var selected = container.read(settingsProvider).motorsportCategories;
      expect(selected.intersection(gt3SeriesIds), isEmpty);
      expect(selected, contains('f1'));

      await _scrollTo(tester, find.byKey(const ValueKey('gt3-igtc')));
      await tester.tap(find.byKey(const ValueKey('gt3-igtc')));
      await tester.pump(const Duration(milliseconds: 300));
      selected = container.read(settingsProvider).motorsportCategories;
      expect(selected.intersection(gt3SeriesIds), {'igtc'});
      await tester.pumpWidget(const SizedBox.shrink());
    },
  );

  testWidgetsAtBundleSnapshot(
    'calendar, results, standings and settings work end to end',
    (tester) async {
      SharedPreferences.setMockInitialValues({'language': 'pl'});
      final repository = AssetCalendarRepository();
      final calendar = (await tester.runAsync(repository.load))!;
      final australian = calendar.events.firstWhere(
        (event) => event.seriesId == 'f1' && event.round == 1,
      );
      final australianResults = (await tester.runAsync(
        () => repository.loadResults(australian),
      ))!;
      expect(australianResults.sessions, isNotEmpty);
      expect(
        australianResults.sessions.any(
          (session) => session.type == 'R' && session.results.isNotEmpty,
        ),
        isTrue,
      );
      await tester.pumpWidget(
        ProviderScope(
          overrides: [calendarRepositoryProvider.overrideWithValue(repository)],
          child: const MotorsportCalendarApp(),
        ),
      );
      addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 500)),
      );
      await tester.pump(const Duration(seconds: 1));
      final container = ProviderScope.containerOf(
        tester.element(find.byType(MotorsportCalendarApp)),
      );
      container.read(settingsProvider.notifier).setLanguage(AppLanguage.polish);
      await tester.pump(const Duration(milliseconds: 300));

      await tester.tap(find.text('Kalendarz'));
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Miesiąc'), findsOneWidget);
      expect(find.text('Tydzień'), findsOneWidget);
      await tester.tap(find.text('Tydzień'));
      await tester.pump(const Duration(milliseconds: 300));
      await tester.tap(find.text('Lista'));
      await tester.pump(const Duration(milliseconds: 300));

      await tester.tap(find.text('Szczegóły'));
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 100)),
      );
      await tester.pump(const Duration(milliseconds: 500));
      expect(find.text('Szczegóły'), findsWidgets);
      await tester.tap(find.text('Lista'));
      await tester.pump(const Duration(milliseconds: 300));

      await _scrollTo(tester, find.text('Australian Grand Prix'));
      expect(find.text('Australian Grand Prix'), findsWidgets);
      expect(
        find.byWidgetPredicate(
          (widget) => widget is RacingFlag && widget.countryCode == 'AUS',
        ),
        findsWidgets,
      );
      _scrollToTop(tester);
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Wszystkie'), findsOneWidget);
      expect(find.text('INDYCAR'), findsWidgets);
      expect(find.text('INDY NXT'), findsWidgets);
      await tester.tap(find.text('IMSA').first);
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Australian Grand Prix'), findsNothing);
      await tester.tap(find.text('Wszystkie'));
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Ukryj ukończone wyścigi'), findsOneWidget);

      tester.widget<Switch>(find.byType(Switch).first).onChanged!(true);
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Ukryj ukończone wyścigi'), findsOneWidget);
      expect(find.text('Australian Grand Prix'), findsNothing);
      tester.widget<Switch>(find.byType(Switch).first).onChanged!(false);
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Ukryj ukończone wyścigi'), findsOneWidget);
      await _scrollTo(tester, find.text('Australian Grand Prix'));
      expect(find.text('Australian Grand Prix'), findsWidgets);

      await tester.ensureVisible(find.text('Australian Grand Prix').first);
      await tester.drag(find.byType(CustomScrollView), const Offset(0, 80));
      await tester.pump(const Duration(milliseconds: 300));
      await tester.tap(find.text('Australian Grand Prix').first);
      await tester.pump();
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 100)),
      );
      await tester.pump(const Duration(milliseconds: 500));
      expect(find.text('Szczegóły'), findsWidgets);
      await tester.tap(find.byType(DropdownButtonFormField<String>));
      await tester.pump(const Duration(milliseconds: 500));
      // The list's first match is the announced 2027 race.
      await tester.tap(find.textContaining('• Australian Grand Prix').last);
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 100)),
      );
      await tester.pump(const Duration(milliseconds: 500));
      expect(find.textContaining('Długość toru'), findsOneWidget);

      await tester.tap(find.byIcon(Icons.emoji_events_outlined));
      await tester.pump();
      await tester.runAsync(
        () => Future<void>.delayed(const Duration(milliseconds: 100)),
      );
      await tester.pump(const Duration(milliseconds: 500));
      expect(find.text('Andrea Kimi Antonelli'), findsOneWidget);
      expect(find.textContaining('PKT'), findsWidgets);
      expect(find.textContaining('Wygrane:'), findsNothing);

      await tester.tap(
        find.descendant(
          of: find.byType(NavigationBar),
          matching: find.byIcon(Icons.tune_outlined),
        ),
      );
      await tester.pump(const Duration(milliseconds: 500));
      expect(
        tester.widget<NavigationBar>(find.byType(NavigationBar)).selectedIndex,
        4,
      );
      await tester.pumpWidget(const SizedBox.shrink());
    },
  );

  testWidgetsAtBundleSnapshot(
    'details show completed session results before the weekend ends',
    (tester) async {
      SharedPreferences.setMockInitialValues({});
      final repository = _InProgressWeekendRepository();
      await tester.pumpWidget(
        ProviderScope(
          overrides: [calendarRepositoryProvider.overrideWithValue(repository)],
          child: const MotorsportCalendarApp(),
        ),
      );
      addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
      await tester.pump(const Duration(milliseconds: 500));

      await tester.tap(find.text('Details'));
      await tester.pumpAndSettle();

      expect(find.text('Qualifying'), findsOneWidget);
      final tile = tester.widget<ExpansionTile>(
        find.descendant(
          of: find.byKey(const ValueKey('event-session-test-weekend-Q')),
          matching: find.byType(ExpansionTile),
        ),
      );
      expect((tile.subtitle as Text).data, matches(RegExp(r' • \d{2}:\d{2}$')));
      expect(find.text('Scheduled sessions'), findsOneWidget);
      expect(find.text('Race'), findsWidgets);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgetsAtBundleSnapshot(
    'past sessions without a classification are not shown as scheduled',
    (tester) async {
      SharedPreferences.setMockInitialValues({});
      final repository = _InProgressWeekendRepository(
        seriesId: 'gtwc-america',
        extraSessions: [
          RaceSession(
            type: 'Q1',
            name: 'Qualifying 1',
            startTimeUtc: clock.now().toUtc().subtract(const Duration(days: 3)),
            cancelled: false,
            durationMinutes: 15,
          ),
        ],
      );
      await tester.pumpWidget(
        ProviderScope(
          overrides: [calendarRepositoryProvider.overrideWithValue(repository)],
          child: const MotorsportCalendarApp(),
        ),
      );
      addTearDown(() => tester.pumpWidget(const SizedBox.shrink()));
      await tester.pump(const Duration(milliseconds: 500));

      await tester.tap(find.text('Details'));
      await tester.pumpAndSettle();

      expect(
        find.text('Completed – no classification available'),
        findsOneWidget,
      );
      expect(find.text('Qualifying 1'), findsOneWidget);
      // Only the race that is still to come is scheduled.
      expect(find.text('Scheduled sessions'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );
}

class _InProgressWeekendRepository implements CalendarRepository {
  _InProgressWeekendRepository({
    String seriesId = 'f1',
    List<RaceSession> extraSessions = const [],
  }) {
    final now = clock.now().toUtc();
    event = RaceEvent(
      id: 'test-weekend',
      seriesId: seriesId,
      season: 2026,
      round: 1,
      name: 'Test Grand Prix',
      cancelled: false,
      circuit: const Circuit(
        name: 'Test Circuit',
        country: 'Poland',
        countryCode: 'POL',
      ),
      sessions: [
        ...extraSessions,
        RaceSession(
          type: 'Q',
          name: 'Qualifying',
          startTimeUtc: now.subtract(const Duration(hours: 2)),
          cancelled: false,
          durationMinutes: 60,
        ),
        RaceSession(
          type: 'R',
          name: 'Race',
          startTimeUtc: now.add(const Duration(hours: 2)),
          cancelled: false,
          durationMinutes: 120,
        ),
      ],
      resultsPath: 'events/test.json',
    );
  }

  late final RaceEvent event;

  @override
  Future<CalendarData> load() async => CalendarData(
    schemaVersion: 1,
    updatedAt: clock.now().toUtc(),
    events: [event],
  );

  @override
  Future<EventResults> loadResults(RaceEvent event) async => EventResults(
    eventId: event.id,
    sessions: [
      SessionResults(
        type: 'Q',
        name: 'Qualifying',
        startTimeUtc: event.sessions
            .firstWhere((session) => session.type == 'Q')
            .startTimeUtc,
        results: const [
          SessionResult(
            position: 1,
            positionText: '1',
            driver: DriverIdentity(
              id: 'test-driver',
              code: 'TST',
              givenName: 'Test',
              familyName: 'Driver',
              nationality: 'POL',
            ),
            teamName: 'Test Racing',
            teamColor: '#E10600',
            time: '1:20.000',
            points: null,
            status: null,
            category: null,
          ),
        ],
      ),
    ],
  );

  @override
  Future<StandingsData> loadStandings(String seriesId, int season) async =>
      const StandingsData(drivers: [], teams: []);
}

class _LoadedCalendarRepository extends AssetCalendarRepository {
  _LoadedCalendarRepository(this.data);
  final CalendarData data;
  @override
  Future<CalendarData> load() async => data;
}

class _EmptyResultsRepository implements CalendarRepository {
  const _EmptyResultsRepository(this.event);

  final RaceEvent event;

  @override
  Future<CalendarData> load() async => CalendarData(
    schemaVersion: 1,
    updatedAt: clock.now().toUtc(),
    events: [event],
  );

  @override
  Future<EventResults> loadResults(RaceEvent event) async =>
      EventResults(eventId: event.id, sessions: const []);

  @override
  Future<StandingsData> loadStandings(String seriesId, int season) async =>
      const StandingsData(drivers: [], teams: []);
}

Finder get _verticalList => find
    .byWidgetPredicate(
      (widget) =>
          widget is Scrollable && widget.axisDirection == AxisDirection.down,
    )
    .first;

/// Scrolls the lazily built page until [finder] has been built.
Future<void> _scrollTo(WidgetTester tester, Finder finder) async {
  for (var step = 0; step < 400 && finder.evaluate().isEmpty; step++) {
    await tester.drag(_verticalList, const Offset(0, -500));
    await tester.pump();
  }
  await tester.ensureVisible(finder.first);
  await tester.pump();
}

void _scrollToTop(WidgetTester tester) =>
    tester.state<ScrollableState>(_verticalList).position.jumpTo(0);
