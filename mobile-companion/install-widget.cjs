const fs = require('node:fs');
const path = require('node:path');

const PERMISSIONS = [
  'android.permission.READ_CALENDAR',
  'android.permission.WRITE_CALENDAR',
  'android.permission.POST_NOTIFICATIONS',
];

const RECEIVERS = [
  {
    name: '.AgendaWidget',
    xml: `      <receiver android:name=".AgendaWidget" android:label="Calendar" android:exported="false">
        <intent-filter>
          <action android:name="android.appwidget.action.APPWIDGET_UPDATE"/>
          <action android:name="android.intent.action.DATE_CHANGED"/>
          <action android:name="android.intent.action.TIMEZONE_CHANGED"/>
          <action android:name="android.intent.action.TIME_SET"/>
          <action android:name="android.intent.action.PROVIDER_CHANGED"/>
        </intent-filter>
        <meta-data android:name="android.appwidget.provider" android:resource="@xml/agenda"/>
      </receiver>`,
  },
  {
    name: '.LocalAiWidget',
    xml: `      <receiver android:name=".LocalAiWidget" android:label="Local AI" android:exported="false">
        <intent-filter>
          <action android:name="android.appwidget.action.APPWIDGET_UPDATE"/>
        </intent-filter>
        <meta-data android:name="android.appwidget.provider" android:resource="@xml/widget_local_ai"/>
      </receiver>`,
  },
  {
    name: '.TodoWidget',
    xml: `      <receiver android:name=".TodoWidget" android:label="To-Do &amp; Focus" android:exported="false">
        <intent-filter>
          <action android:name="android.appwidget.action.APPWIDGET_UPDATE"/>
        </intent-filter>
        <meta-data android:name="android.appwidget.provider" android:resource="@xml/widget_todo"/>
      </receiver>`,
  },
  {
    name: '.UsageWidget',
    xml: `      <receiver android:name=".UsageWidget" android:label="AI Usage" android:exported="false">
        <intent-filter>
          <action android:name="android.appwidget.action.APPWIDGET_UPDATE"/>
        </intent-filter>
        <meta-data android:name="android.appwidget.provider" android:resource="@xml/widget_usage"/>
      </receiver>`,
  },
  {
    name: '.VitalsWidget',
    xml: `      <receiver android:name=".VitalsWidget" android:label="PC Vitals" android:exported="false">
        <intent-filter>
          <action android:name="android.appwidget.action.APPWIDGET_UPDATE"/>
        </intent-filter>
        <meta-data android:name="android.appwidget.provider" android:resource="@xml/widget_vitals"/>
      </receiver>`,
  },
];

const WORK_MANAGER_DEP = 'implementation "androidx.work:work-runtime:2.9.1"';

function escapeRegex(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function patchManifest(xml) {
  let out = xml;
  for (const perm of PERMISSIONS) {
    const permRe = new RegExp(`android:name\\s*=\\s*["']${escapeRegex(perm)}["']`);
    if (!permRe.test(out)) {
      if (!out.includes('<application')) {
        throw new Error('AndroidManifest.xml is missing <application> tag');
      }
      out = out.replace(
        '<application',
        `<uses-permission android:name="${perm}"/>\n    <application`
      );
    }
  }
  for (const receiver of RECEIVERS) {
    const recvRe = new RegExp(`android:name\\s*=\\s*["']${escapeRegex(receiver.name)}["']`);
    if (!recvRe.test(out)) {
      if (!out.includes('</application>')) {
        throw new Error('AndroidManifest.xml is missing </application> closing tag');
      }
      out = out.replace('</application>', `${receiver.xml}\n    </application>`);
    }
  }
  return out;
}

function patchBuildGradle(gradle) {
  if (/androidx\.work:work-runtime\b/.test(gradle)) {
    return gradle;
  }
  const depsMatch = gradle.match(/dependencies\s*\{/);
  if (!depsMatch) {
    throw new Error('android/app/build.gradle is missing dependencies { ... } block');
  }
  const insertAt = depsMatch.index + depsMatch[0].length;
  return (
    gradle.slice(0, insertAt) +
    `\n    ${WORK_MANAGER_DEP}` +
    gradle.slice(insertAt)
  );
}

function installWidget(options = {}) {
  const widgetDir = options.widgetDir || path.join(__dirname, 'widget');
  const androidDir = options.androidDir || path.join(__dirname, 'android');
  const mainDir = path.join(androidDir, 'app', 'src', 'main');

  fs.cpSync(widgetDir, mainDir, { recursive: true });

  const manifestPath = path.join(mainDir, 'AndroidManifest.xml');
  const manifestBefore = fs.readFileSync(manifestPath, 'utf8');
  const manifestAfter = patchManifest(manifestBefore);
  if (manifestAfter !== manifestBefore) {
    fs.writeFileSync(manifestPath, manifestAfter, 'utf8');
  }

  const gradlePath = path.join(androidDir, 'app', 'build.gradle');
  if (fs.existsSync(gradlePath)) {
    const gradleBefore = fs.readFileSync(gradlePath, 'utf8');
    const gradleAfter = patchBuildGradle(gradleBefore);
    if (gradleAfter !== gradleBefore) {
      fs.writeFileSync(gradlePath, gradleAfter, 'utf8');
    }
  }
}

if (require.main === module) {
  installWidget();
}

module.exports = {
  installWidget,
  patchManifest,
  patchBuildGradle,
  PERMISSIONS,
  RECEIVERS,
  WORK_MANAGER_DEP,
};
