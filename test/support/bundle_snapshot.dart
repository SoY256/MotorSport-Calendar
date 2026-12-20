import 'dart:convert';
import 'dart:io';

import 'package:clock/clock.dart';
import 'package:flutter_test/flutter_test.dart';

/// When the offline data bundle was frozen (`assets/data/manifest.json`).
final DateTime bundleSnapshot = DateTime.parse(
  (jsonDecode(File('assets/data/manifest.json').readAsStringSync())
          as Map<String, dynamic>)['lastSuccessfulUpdate']
      as String,
);

/// [testWidgets] that runs as if it were [bundleSnapshot], the way
/// `scripts/validate_data.py` judges the bundle, so a test of bundled data
/// cannot start failing as real time passes. The app reads time through
/// `clock`, which still advances with the fake time the test pumps.
void testWidgetsAtBundleSnapshot(
  String description,
  WidgetTesterCallback callback, {
  Object? tags,
}) {
  testWidgets(description, (tester) {
    final fakeTime = clock;
    final offset = bundleSnapshot.difference(fakeTime.now());
    return withClock(
      Clock(() => fakeTime.now().add(offset)),
      () => callback(tester),
    );
  }, tags: tags);
}
