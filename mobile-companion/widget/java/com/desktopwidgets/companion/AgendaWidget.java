package com.desktopwidgets.companion;

import android.app.PendingIntent;
import android.appwidget.*;
import android.content.*;
import android.os.Bundle;
import android.widget.RemoteViews;
import java.text.SimpleDateFormat;
import java.util.*;
import java.util.concurrent.*;
import org.json.*;

public class AgendaWidget extends AppWidgetProvider {
    private static final ExecutorService worker = Executors.newSingleThreadExecutor();
    private static final int FLAGS = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;

    @Override public void onReceive(Context c, Intent i) {
        super.onReceive(c, i);
        if ("select".equals(i.getAction())) {
            c.getSharedPreferences("agenda",0).edit().putString("day"+i.getIntExtra("id",0),
                i.getStringExtra("date")).apply();
        }
        PendingResult pending = goAsync();
        worker.execute(() -> {
            try { refresh(c); }
            finally { pending.finish(); }
        });
    }

    static void refresh(Context c) {
        AppWidgetManager manager = AppWidgetManager.getInstance(c);
        int[] ids = manager.getAppWidgetIds(new ComponentName(c, AgendaWidget.class));
        if (ids.length == 0) return;
        JSONObject days = null;
        String message = "Tap to allow calendar access";
        if (c.checkSelfPermission(android.Manifest.permission.READ_CALENDAR) == 0) {
            try { days = Agenda.read(c,7); }
            catch (RuntimeException ex) { message = "Calendar unavailable"; }
        }
        for (int id : ids) {
            RemoteViews card = new RemoteViews(c.getPackageName(), R.layout.agenda);
            Calendar day = Agenda.midnight();
            SimpleDateFormat iso = new SimpleDateFormat("yyyy-MM-dd",Locale.US);
            String today = iso.format(day.getTime());
            String selected = c.getSharedPreferences("agenda",0).getString("day"+id,today);
            if (days == null || !days.has(selected)) selected = today;
            card.removeAllViews(R.id.week);
            for (int n=0;n<7;n++,day.add(Calendar.DATE,1)) {
                String key = iso.format(day.getTime());
                RemoteViews cell = new RemoteViews(c.getPackageName(), R.layout.agenda_day);
                cell.setTextViewText(R.id.day,new SimpleDateFormat("EEE", Locale.UK).format(day.getTime()).substring(0,2)
                    + "\n" + day.get(Calendar.DATE));
                if (selected.equals(key)) {
                    cell.setInt(R.id.day,"setBackgroundResource",R.drawable.agenda_focus);
                    cell.setTextColor(R.id.day,0xfff59a63);
                    card.setTextViewText(R.id.heading,(n==0 ? "Today  \u00b7  " : "") +
                        new SimpleDateFormat("EEE d MMM",Locale.UK).format(day.getTime()));
                } else if (n==0) cell.setTextColor(R.id.day,0xfff59a63);
                Intent pick = new Intent(c,AgendaWidget.class).setAction("select")
                    .putExtra("id",id).putExtra("date",key);
                cell.setOnClickPendingIntent(R.id.day, PendingIntent.getBroadcast(c,id*10+n,pick,FLAGS));
                card.addView(R.id.week,cell);
            }
            Intent open = new Intent(c,MainActivity.class).setAction("agenda").putExtra("date",selected);
            card.setOnClickPendingIntent(android.R.id.background,PendingIntent.getActivity(c,id,open,FLAGS));
            Bundle options = manager.getAppWidgetOptions(id);
            int limit = Math.min(6, Math.max(1,(options.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT)-78)/32));
            JSONArray events = days == null ? null : days.optJSONArray(selected);
            int size = events == null ? 0 : events.length();
            card.removeAllViews(R.id.entries);
            for (int n=0;n<Math.min(limit,Math.max(1,size));n++) {
                JSONObject e = size==0 ? null : events.optJSONObject(n);
                RemoteViews row = new RemoteViews(c.getPackageName(),R.layout.agenda_event);
                row.setTextViewText(R.id.when,e==null ? "Agenda" : e.optString("time"));
                row.setTextViewText(R.id.title,e==null ? (days==null ? message : "No events") : e.optString("title"));
                card.addView(R.id.entries,row);
            }
            manager.updateAppWidget(id,card);
        }
    }
}
