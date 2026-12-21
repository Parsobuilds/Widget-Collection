const fs = require('node:fs');
const main = 'android/app/src/main';
fs.cpSync('widget', main, {recursive:true});
const file = main + '/AndroidManifest.xml';
let xml = fs.readFileSync(file,'utf8');
if (!xml.includes('.AgendaWidget')) {
  xml = xml.replace('<application', '<uses-permission android:name="android.permission.READ_CALENDAR"/>\n    <application')
    .replace('</application>', `<receiver android:name=".AgendaWidget" android:label="Calendar" android:exported="false">
        <intent-filter>
          <action android:name="android.appwidget.action.APPWIDGET_UPDATE"/>
          <action android:name="android.intent.action.DATE_CHANGED"/>
          <action android:name="android.intent.action.TIMEZONE_CHANGED"/>
          <action android:name="android.intent.action.TIME_SET"/>
          <action android:name="android.intent.action.PROVIDER_CHANGED"/>
        </intent-filter>
        <meta-data android:name="android.appwidget.provider" android:resource="@xml/agenda"/>
      </receiver>
    </application>`);
  fs.writeFileSync(file,xml);
}
