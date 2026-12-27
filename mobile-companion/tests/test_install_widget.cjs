const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const {
  installWidget,
  PERMISSIONS,
  RECEIVERS,
  WORK_MANAGER_DEP,
} = require('../install-widget.cjs');

const SAMPLE_MANIFEST = `<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
    <uses-permission android:name="android.permission.INTERNET" />
    <application
        android:allowBackup="true"
        android:label="@string/app_name">
        <activity android:name=".MainActivity" android:exported="true" />
    </application>
</manifest>
`;

const SAMPLE_GRADLE = `apply plugin: 'com.android.application'

android {
    namespace "com.desktopwidgets.companion"
    compileSdk 35
}

dependencies {
    implementation fileTree(include: ['*.jar'], dir: 'libs')
    implementation "androidx.appcompat:appcompat:$androidxAppCompatVersion"
    implementation project(':capacitor-android')
}
`;

function countOccurrences(text, needle) {
  return text.split(needle).length - 1;
}

function runFreshTwiceTest() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'dw-install-widget-'));
  try {
    const androidDir = path.join(tmp, 'android');
    const mainDir = path.join(androidDir, 'app', 'src', 'main');
    const widgetDir = path.join(__dirname, '..', 'widget');

    fs.mkdirSync(mainDir, { recursive: true });
    fs.writeFileSync(path.join(mainDir, 'AndroidManifest.xml'), SAMPLE_MANIFEST, 'utf8');
    fs.writeFileSync(path.join(androidDir, 'app', 'build.gradle'), SAMPLE_GRADLE, 'utf8');

    installWidget({ widgetDir, androidDir });
    const manifestPass1 = fs.readFileSync(path.join(mainDir, 'AndroidManifest.xml'), 'utf8');
    const gradlePass1 = fs.readFileSync(path.join(androidDir, 'app', 'build.gradle'), 'utf8');

    installWidget({ widgetDir, androidDir });
    const manifestPass2 = fs.readFileSync(path.join(mainDir, 'AndroidManifest.xml'), 'utf8');
    const gradlePass2 = fs.readFileSync(path.join(androidDir, 'app', 'build.gradle'), 'utf8');

    assert.equal(manifestPass2, manifestPass1, 'Second run must not alter AndroidManifest.xml');
    assert.equal(gradlePass2, gradlePass1, 'Second run must not alter build.gradle');

    for (const perm of PERMISSIONS) {
      assert.equal(
        countOccurrences(manifestPass2, `android:name="${perm}"`),
        1,
        `Permission ${perm} must appear exactly once`
      );
    }

    for (const receiver of RECEIVERS) {
      assert.equal(
        countOccurrences(manifestPass2, `android:name="${receiver.name}"`),
        1,
        `Receiver ${receiver.name} must appear exactly once`
      );
    }

    assert.equal(
      countOccurrences(gradlePass2, WORK_MANAGER_DEP),
      1,
      'WorkManager dependency must appear exactly once'
    );
    assert.match(
      gradlePass2,
      /dependencies\s*\{[\s\S]*implementation "androidx\.work:work-runtime:2\.9\.1"[\s\S]*\}/,
      'WorkManager dependency must live inside dependencies { ... }'
    );

    assert.ok(
      fs.existsSync(path.join(mainDir, 'java', 'com', 'desktopwidgets', 'companion', 'CompanionBridge.java')),
      'CompanionBridge.java must be copied into android/app/src/main'
    );
    assert.ok(
      fs.existsSync(path.join(mainDir, 'res', 'xml', 'widget_vitals.xml')),
      'widget_vitals.xml must be copied into android/app/src/main'
    );
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

function runUpgradeFromLegacyManifestTest() {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'dw-install-widget-upgrade-'));
  try {
    const androidDir = path.join(tmp, 'android');
    const mainDir = path.join(androidDir, 'app', 'src', 'main');
    const widgetDir = path.join(__dirname, '..', 'widget');

    const legacyManifest = SAMPLE_MANIFEST
      .replace(
        '<application',
        '<uses-permission android:name="android.permission.READ_CALENDAR"/>\n    <application'
      )
      .replace(
        '</application>',
        '      <receiver android:name=".AgendaWidget" android:label="Calendar" android:exported="false"/>\n    </application>'
      );

    fs.mkdirSync(mainDir, { recursive: true });
    fs.writeFileSync(path.join(mainDir, 'AndroidManifest.xml'), legacyManifest, 'utf8');
    fs.writeFileSync(path.join(androidDir, 'app', 'build.gradle'), SAMPLE_GRADLE, 'utf8');

    installWidget({ widgetDir, androidDir });
    installWidget({ widgetDir, androidDir });

    const manifest = fs.readFileSync(path.join(mainDir, 'AndroidManifest.xml'), 'utf8');
    for (const perm of PERMISSIONS) {
      assert.equal(
        countOccurrences(manifest, `android:name="${perm}"`),
        1,
        `Upgrade path must keep exactly one ${perm}`
      );
    }
    for (const receiver of RECEIVERS) {
      assert.equal(
        countOccurrences(manifest, `android:name="${receiver.name}"`),
        1,
        `Upgrade path must keep exactly one ${receiver.name}`
      );
    }
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

runFreshTwiceTest();
runUpgradeFromLegacyManifestTest();
console.log('test_install_widget.cjs: all assertions passed');
