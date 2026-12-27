package com.desktopwidgets.companion;

import android.Manifest;
import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.view.View;
import android.widget.RemoteViews;
import java.text.SimpleDateFormat;
import java.util.Calendar;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

public class AgendaWidget extends AppWidgetProvider {
    private static final ExecutorService worker = Executors.newSingleThreadExecutor();
    private static final int FLAGS = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;
    private static final int COLOR_ACCENT = 0xFFF59A63;
    private static final int COLOR_TITLE = 0xFFF4F7FB;
    private static final int COLOR_SECONDARY = 0xFFD0D7E3;

    @Override
    public void onReceive(Context c, Intent i) {
        super.onReceive(c, i);
        String action = i == null ? null : i.getAction();
        if ("select".equals(action)) {
            int widgetId = i.getIntExtra("id", 0);
            String date = i.getStringExtra("date");
            if (date != null) {
                c.getSharedPreferences("agenda", Context.MODE_PRIVATE)
                    .edit()
                    .putString("day" + widgetId, date)
                    .apply();
            }
        }
        if ("select".equals(action)
                || "refresh".equals(action)
                || AppWidgetManager.ACTION_APPWIDGET_UPDATE.equals(action)
                || AppWidgetManager.ACTION_APPWIDGET_OPTIONS_CHANGED.equals(action)
                || Intent.ACTION_DATE_CHANGED.equals(action)
                || Intent.ACTION_TIMEZONE_CHANGED.equals(action)
                || Intent.ACTION_TIME_CHANGED.equals(action)
                || Intent.ACTION_PROVIDER_CHANGED.equals(action)) {
            PendingResult pending = goAsync();
            worker.execute(() -> {
                try {
                    refresh(c);
                } finally {
                    pending.finish();
                }
            });
        }
    }

    static void refresh(Context c) {
        AppWidgetManager manager = AppWidgetManager.getInstance(c);
        int[] ids = manager.getAppWidgetIds(new ComponentName(c, AgendaWidget.class));
        if (ids == null || ids.length == 0) {
            return;
        }
        JSONObject days = null;
        String message = "Tap to allow calendar access";
        if (c.checkSelfPermission(Manifest.permission.READ_CALENDAR) == PackageManager.PERMISSION_GRANTED) {
            try {
                days = Agenda.read(c, 7);
            } catch (RuntimeException ex) {
                message = "Calendar unavailable";
            }
        }
        SimpleDateFormat iso = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        SimpleDateFormat weekdayFmt = new SimpleDateFormat("EEE", Locale.UK);
        SimpleDateFormat headingFmt = new SimpleDateFormat("EEE d MMM", Locale.UK);

        for (int id : ids) {
            RemoteViews card = new RemoteViews(c.getPackageName(), R.layout.agenda);
            Calendar day = Agenda.midnight();
            String today = iso.format(day.getTime());
            String selected = c.getSharedPreferences("agenda", Context.MODE_PRIVATE)
                    .getString("day" + id, today);
            if (days == null || !days.has(selected)) {
                selected = today;
            }

            card.removeAllViews(R.id.week);
            for (int n = 0; n < 7; n++, day.add(Calendar.DATE, 1)) {
                String key = iso.format(day.getTime());
                RemoteViews cell = new RemoteViews(c.getPackageName(), R.layout.agenda_day);
                String shortDay = weekdayFmt.format(day.getTime());
                if (shortDay.length() > 2) {
                    shortDay = shortDay.substring(0, 2);
                }
                cell.setTextViewText(R.id.day, shortDay + "\n" + day.get(Calendar.DATE));

                JSONArray dayEvents = days == null ? null : days.optJSONArray(key);
                boolean hasEvents = dayEvents != null && dayEvents.length() > 0;
                cell.setViewVisibility(R.id.dot, hasEvents ? View.VISIBLE : View.INVISIBLE);

                if (selected.equals(key)) {
                    cell.setInt(R.id.day_cell, "setBackgroundResource", R.drawable.agenda_focus);
                    cell.setTextColor(R.id.day, COLOR_ACCENT);
                    card.setTextViewText(
                        R.id.heading,
                        (n == 0 ? "Today  \u00b7  " : "") + headingFmt.format(day.getTime())
                    );
                } else if (n == 0) {
                    cell.setTextColor(R.id.day, COLOR_ACCENT);
                } else {
                    cell.setTextColor(R.id.day, COLOR_SECONDARY);
                }

                Intent pick = new Intent(c, AgendaWidget.class)
                        .setAction("select")
                        .putExtra("id", id)
                        .putExtra("date", key);
                cell.setOnClickPendingIntent(
                    R.id.day_cell,
                    PendingIntent.getBroadcast(c, id * 100 + n, pick, FLAGS)
                );
                card.addView(R.id.week, cell);
            }

            Intent open = new Intent(c, MainActivity.class)
                    .setAction("agenda")
                    .putExtra("date", selected)
                    .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            PendingIntent openPi = PendingIntent.getActivity(c, id * 100 + 30, open, FLAGS);
            card.setOnClickPendingIntent(android.R.id.background, openPi);
            card.setOnClickPendingIntent(R.id.heading, openPi);

            Intent add = new Intent(c, MainActivity.class)
                    .setAction("agenda_add")
                    .putExtra("date", selected)
                    .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            PendingIntent addPi = PendingIntent.getActivity(c, id * 100 + 40, add, FLAGS);
            card.setOnClickPendingIntent(R.id.add_btn, addPi);

            Intent refreshIntent = new Intent(c, AgendaWidget.class)
                    .setAction("refresh")
                    .putExtra("id", id);
            PendingIntent refreshPi = PendingIntent.getBroadcast(c, id * 100 + 20, refreshIntent, FLAGS);
            card.setOnClickPendingIntent(R.id.refresh_btn, refreshPi);

            Bundle options = manager.getAppWidgetOptions(id);
            int minHeight = options == null ? 110 : options.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT, 110);
            int limit = Math.min(6, Math.max(1, (minHeight - 76) / 28));

            JSONArray events = days == null ? null : days.optJSONArray(selected);
            int size = events == null ? 0 : events.length();
            card.removeAllViews(R.id.entries);

            if (size == 0) {
                RemoteViews emptyRow = new RemoteViews(c.getPackageName(), R.layout.agenda_event);
                emptyRow.setTextViewText(R.id.when, "Agenda");
                emptyRow.setTextViewText(R.id.title, days == null ? message : "No events");
                emptyRow.setTextColor(R.id.title, COLOR_SECONDARY);
                card.addView(R.id.entries, emptyRow);
            } else if (size > limit) {
                int visible = Math.max(0, limit - 1);
                for (int n = 0; n < visible; n++) {
                    JSONObject e = events.optJSONObject(n);
                    if (e != null) {
                        card.addView(R.id.entries, buildEventRow(c, e));
                    }
                }
                int remaining = size - visible;
                RemoteViews moreRow = new RemoteViews(c.getPackageName(), R.layout.agenda_event);
                moreRow.setViewVisibility(R.id.when, View.GONE);
                moreRow.setTextViewText(R.id.title, "+" + remaining + " more");
                moreRow.setTextColor(R.id.title, COLOR_ACCENT);
                moreRow.setOnClickPendingIntent(R.id.event_row, openPi);
                card.addView(R.id.entries, moreRow);
            } else {
                for (int n = 0; n < size; n++) {
                    JSONObject e = events.optJSONObject(n);
                    if (e != null) {
                        card.addView(R.id.entries, buildEventRow(c, e));
                    }
                }
            }

            manager.updateAppWidget(id, card);
        }
    }

    private static RemoteViews buildEventRow(Context c, JSONObject event) {
        RemoteViews row = new RemoteViews(c.getPackageName(), R.layout.agenda_event);
        row.setTextViewText(R.id.when, event.optString("time", ""));
        row.setTextViewText(R.id.title, event.optString("title", "Busy"));
        row.setTextColor(R.id.title, COLOR_TITLE);
        return row;
    }
}
