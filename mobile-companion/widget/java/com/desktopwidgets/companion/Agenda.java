package com.desktopwidgets.companion;

import android.Manifest;
import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ContentUris;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.provider.CalendarContract;
import android.provider.CalendarContract.Calendars;
import android.provider.CalendarContract.Events;
import android.provider.CalendarContract.Instances;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;
import java.text.ParseException;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Calendar;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;

@CapacitorPlugin(
    name = "Agenda",
    permissions = {
        @Permission(alias = "read", strings = { Manifest.permission.READ_CALENDAR }),
        @Permission(alias = "write", strings = { Manifest.permission.WRITE_CALENDAR })
    }
)
public class Agenda extends Plugin {
    private static final long DAY_MS = 86400000L;
    private static final long HOUR_MS = 3600000L;
    private static final String DEFAULT_COLOR = "#E0662B";

    @PluginMethod
    public void launchDate(PluginCall call) {
        JSObject result = new JSObject();
        Activity activity = getActivity();
        if (activity != null) {
            Intent intent = activity.getIntent();
            if (intent != null) {
                String action = intent.getAction();
                if ("agenda".equals(action) || "agenda_add".equals(action)) {
                    result.put("action", action);
                    String date = intent.getStringExtra("date");
                    if (date != null) {
                        result.put("date", date);
                    }
                    intent.setAction(null);
                }
            }
        }
        call.resolve(result);
    }

    @PluginMethod
    public void events(PluginCall call) {
        if (getPermissionState("read") != PermissionState.GRANTED) {
            if (Boolean.TRUE.equals(call.getBoolean("ask", false))) {
                requestPermissionForAlias("read", call, "eventsPermCallback");
            } else {
                call.reject("Calendar access required");
            }
        } else {
            eventsPermCallback(call);
        }
    }

    @PermissionCallback
    private void eventsPermCallback(PluginCall call) {
        if (getPermissionState("read") != PermissionState.GRANTED) {
            call.reject("Calendar access required");
            return;
        }
        String startDate = call.getString("startDate");
        int daysCount = clampDays(optInt(call, "days", 14));
        boolean canWrite = getPermissionState("write") == PermissionState.GRANTED;
        getBridge().execute(() -> {
            Context context = getContext();
            if (context == null) {
                call.reject("Calendar unavailable");
                return;
            }
            try {
                JSObject result = new JSObject();
                result.put("days", read(context, startDate, daysCount));
                result.put("canWrite", canWrite);
                call.resolve(result);
                AgendaWidget.refresh(context);
            } catch (RuntimeException e) {
                call.reject("Unable to read calendar", e);
            }
        });
    }

    @PluginMethod
    public void listCalendars(PluginCall call) {
        if (getPermissionState("read") != PermissionState.GRANTED) {
            if (Boolean.TRUE.equals(call.getBoolean("ask", false))) {
                requestPermissionForAlias("read", call, "listCalendarsPermCallback");
            } else {
                call.reject("Calendar access required");
            }
        } else {
            listCalendarsPermCallback(call);
        }
    }

    @PermissionCallback
    private void listCalendarsPermCallback(PluginCall call) {
        if (getPermissionState("read") != PermissionState.GRANTED) {
            call.reject("Calendar access required");
            return;
        }
        getBridge().execute(() -> {
            Context context = getContext();
            if (context == null) {
                call.reject("Calendar unavailable");
                return;
            }
            String[] cols = {
                Calendars._ID,
                Calendars.CALENDAR_DISPLAY_NAME,
                Calendars.ACCOUNT_NAME,
                Calendars.CALENDAR_COLOR,
                Calendars.CALENDAR_ACCESS_LEVEL,
                Calendars.IS_PRIMARY
            };
            JSArray calendars = new JSArray();
            try (Cursor rows = context.getContentResolver().query(
                    Calendars.CONTENT_URI,
                    cols,
                    Calendars.VISIBLE + "=1",
                    null,
                    Calendars.IS_PRIMARY + " DESC, " + Calendars.CALENDAR_DISPLAY_NAME + " ASC")) {
                if (rows == null) {
                    call.reject("Unable to read calendars");
                    return;
                }
                while (rows.moveToNext()) {
                    JSObject cal = new JSObject();
                    cal.put("id", rows.getLong(0));
                    String name = rows.isNull(1) ? null : rows.getString(1);
                    cal.put("name", name == null || name.isEmpty() ? "Calendar" : name);
                    cal.put("accountName", rows.isNull(2) ? "" : rows.getString(2));
                    cal.put("color", rows.isNull(3) ? DEFAULT_COLOR : formatColor(rows.getInt(3)));
                    boolean writable = !rows.isNull(4) && rows.getInt(4) >= Calendars.CAL_ACCESS_CONTRIBUTOR;
                    cal.put("writable", writable);
                    boolean isPrimary = !rows.isNull(5) && rows.getInt(5) != 0;
                    cal.put("isPrimary", isPrimary);
                    calendars.put(cal);
                }
                JSObject result = new JSObject();
                result.put("calendars", calendars);
                call.resolve(result);
            } catch (RuntimeException e) {
                call.reject("Unable to read calendars", e);
            }
        });
    }

    @PluginMethod
    public void createEvent(PluginCall call) {
        if (getPermissionState("write") != PermissionState.GRANTED) {
            requestPermissionForAlias("write", call, "createEventPermCallback");
        } else {
            createEventPermCallback(call);
        }
    }

    @PermissionCallback
    private void createEventPermCallback(PluginCall call) {
        if (getPermissionState("write") != PermissionState.GRANTED) {
            call.reject("Calendar write access required");
            return;
        }
        String rawTitle = call.getString("title");
        if (rawTitle == null || rawTitle.trim().isEmpty()) {
            call.reject("Event title is required");
            return;
        }
        Long beginMs = optLong(call, "beginMs");
        if (beginMs == null) {
            call.reject("Start time is required");
            return;
        }
        boolean allDay = Boolean.TRUE.equals(call.getBoolean("allDay", false));
        Long endMsOpt = optLong(call, "endMs");
        long endMs = endMsOpt != null ? endMsOpt : (allDay ? beginMs + DAY_MS : beginMs + HOUR_MS);
        Long requestedCalId = optLong(call, "calendarId");
        String title = rawTitle.trim();
        String location = call.getString("location", "");
        String description = call.getString("description", "");

        getBridge().execute(() -> {
            Context context = getContext();
            if (context == null) {
                call.reject("Calendar unavailable");
                return;
            }
            try {
                long calId = (requestedCalId != null && requestedCalId > 0)
                        ? requestedCalId
                        : findPrimaryWritableCalendarId(context);
                if (calId <= 0) {
                    call.reject("No writable calendar found");
                    return;
                }
                ContentValues values = new ContentValues();
                values.put(Events.CALENDAR_ID, calId);
                values.put(Events.TITLE, title);
                if (allDay) {
                    long startUtc = alignToUtcMidnight(beginMs);
                    long endUtc = alignToUtcMidnight(endMs);
                    if (endUtc <= startUtc) {
                        endUtc = startUtc + DAY_MS;
                    }
                    values.put(Events.DTSTART, startUtc);
                    values.put(Events.DTEND, endUtc);
                    values.put(Events.ALL_DAY, 1);
                    values.put(Events.EVENT_TIMEZONE, "UTC");
                } else {
                    long startVal = beginMs;
                    long endVal = endMs <= startVal ? startVal + HOUR_MS : endMs;
                    values.put(Events.DTSTART, startVal);
                    values.put(Events.DTEND, endVal);
                    values.put(Events.ALL_DAY, 0);
                    values.put(Events.EVENT_TIMEZONE, TimeZone.getDefault().getID());
                }
                if (location != null) {
                    values.put(Events.EVENT_LOCATION, location);
                }
                if (description != null) {
                    values.put(Events.DESCRIPTION, description);
                }
                Uri inserted = context.getContentResolver().insert(Events.CONTENT_URI, values);
                if (inserted == null) {
                    call.reject("Unable to create event");
                    return;
                }
                long eventId = ContentUris.parseId(inserted);
                JSObject result = new JSObject();
                result.put("eventId", eventId);
                call.resolve(result);
                AgendaWidget.refresh(context);
            } catch (RuntimeException e) {
                call.reject("Unable to create event", e);
            }
        });
    }

    @PluginMethod
    public void updateEvent(PluginCall call) {
        if (getPermissionState("write") != PermissionState.GRANTED) {
            requestPermissionForAlias("write", call, "updateEventPermCallback");
        } else {
            updateEventPermCallback(call);
        }
    }

    @PermissionCallback
    private void updateEventPermCallback(PluginCall call) {
        if (getPermissionState("write") != PermissionState.GRANTED) {
            call.reject("Calendar write access required");
            return;
        }
        Long eventId = optLong(call, "eventId");
        if (eventId == null || eventId <= 0) {
            call.reject("Valid eventId is required");
            return;
        }
        ContentValues values = new ContentValues();
        Long calId = optLong(call, "calendarId");
        if (calId != null && calId > 0) {
            values.put(Events.CALENDAR_ID, calId);
        }
        if (hasKey(call, "title")) {
            String title = call.getString("title");
            if (title != null) {
                values.put(Events.TITLE, title.trim());
            }
        }
        if (hasKey(call, "location")) {
            String loc = call.getString("location");
            values.put(Events.EVENT_LOCATION, loc == null ? "" : loc);
        }
        if (hasKey(call, "description")) {
            String desc = call.getString("description");
            values.put(Events.DESCRIPTION, desc == null ? "" : desc);
        }
        Boolean allDayOpt = hasKey(call, "allDay") ? call.getBoolean("allDay") : null;
        Long beginMs = optLong(call, "beginMs");
        Long endMs = optLong(call, "endMs");

        if (allDayOpt != null) {
            if (Boolean.TRUE.equals(allDayOpt)) {
                values.put(Events.ALL_DAY, 1);
                values.put(Events.EVENT_TIMEZONE, "UTC");
                if (beginMs != null) {
                    long startUtc = alignToUtcMidnight(beginMs);
                    long endUtc = endMs != null ? alignToUtcMidnight(endMs) : startUtc + DAY_MS;
                    if (endUtc <= startUtc) {
                        endUtc = startUtc + DAY_MS;
                    }
                    values.put(Events.DTSTART, startUtc);
                    values.put(Events.DTEND, endUtc);
                    values.putNull(Events.DURATION);
                } else if (endMs != null) {
                    values.put(Events.DTEND, alignToUtcMidnight(endMs));
                    values.putNull(Events.DURATION);
                }
            } else {
                values.put(Events.ALL_DAY, 0);
                values.put(Events.EVENT_TIMEZONE, TimeZone.getDefault().getID());
                if (beginMs != null) {
                    values.put(Events.DTSTART, beginMs);
                    if (endMs != null) {
                        long endVal = endMs <= beginMs ? beginMs + HOUR_MS : endMs;
                        values.put(Events.DTEND, endVal);
                        values.putNull(Events.DURATION);
                    }
                } else if (endMs != null) {
                    values.put(Events.DTEND, endMs);
                    values.putNull(Events.DURATION);
                }
            }
        } else {
            if (beginMs != null) {
                values.put(Events.DTSTART, beginMs);
            }
            if (endMs != null) {
                values.put(Events.DTEND, endMs);
                values.putNull(Events.DURATION);
            }
        }

        if (values.size() == 0) {
            call.reject("No fields to update");
            return;
        }

        getBridge().execute(() -> {
            Context context = getContext();
            if (context == null) {
                call.reject("Calendar unavailable");
                return;
            }
            try {
                Uri uri = ContentUris.withAppendedId(Events.CONTENT_URI, eventId);
                int updated = context.getContentResolver().update(uri, values, null, null);
                JSObject result = new JSObject();
                result.put("updated", updated);
                call.resolve(result);
                AgendaWidget.refresh(context);
            } catch (RuntimeException e) {
                call.reject("Unable to update event", e);
            }
        });
    }

    @PluginMethod
    public void deleteEvent(PluginCall call) {
        if (getPermissionState("write") != PermissionState.GRANTED) {
            requestPermissionForAlias("write", call, "deleteEventPermCallback");
        } else {
            deleteEventPermCallback(call);
        }
    }

    @PermissionCallback
    private void deleteEventPermCallback(PluginCall call) {
        if (getPermissionState("write") != PermissionState.GRANTED) {
            call.reject("Calendar write access required");
            return;
        }
        Long eventId = optLong(call, "eventId");
        if (eventId == null || eventId <= 0) {
            call.reject("Valid eventId is required");
            return;
        }
        getBridge().execute(() -> {
            Context context = getContext();
            if (context == null) {
                call.reject("Calendar unavailable");
                return;
            }
            try {
                Uri uri = ContentUris.withAppendedId(Events.CONTENT_URI, eventId);
                int deleted = context.getContentResolver().delete(uri, null, null);
                JSObject result = new JSObject();
                result.put("deleted", deleted);
                call.resolve(result);
                AgendaWidget.refresh(context);
            } catch (RuntimeException e) {
                call.reject("Unable to delete event", e);
            }
        });
    }

    @PluginMethod
    public void openNative(PluginCall call) {
        String rawMode = call.getString("mode", "insert");
        String mode = rawMode == null ? "insert" : rawMode.trim().toLowerCase(Locale.US);
        Intent intent;
        if ("edit".equals(mode) || "view".equals(mode)) {
            Long eventId = optLong(call, "eventId");
            if (eventId == null || eventId <= 0) {
                call.reject("Valid eventId is required");
                return;
            }
            Uri uri = ContentUris.withAppendedId(Events.CONTENT_URI, eventId);
            intent = new Intent("edit".equals(mode) ? Intent.ACTION_EDIT : Intent.ACTION_VIEW)
                    .setData(uri);
        } else {
            intent = new Intent(Intent.ACTION_INSERT)
                    .setData(Events.CONTENT_URI);
        }

        Long beginMs = optLong(call, "beginMs");
        Long endMs = optLong(call, "endMs");
        Boolean allDay = call.getBoolean("allDay");
        String title = call.getString("title");
        String location = call.getString("location");
        String description = call.getString("description");

        if (beginMs != null) {
            intent.putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, beginMs);
        }
        if (endMs != null) {
            intent.putExtra(CalendarContract.EXTRA_EVENT_END_TIME, endMs);
        }
        if (allDay != null) {
            intent.putExtra(CalendarContract.EXTRA_EVENT_ALL_DAY, allDay);
        }
        if (title != null) {
            intent.putExtra(Events.TITLE, title);
        }
        if (location != null) {
            intent.putExtra(Events.EVENT_LOCATION, location);
        }
        if (description != null) {
            intent.putExtra(Events.DESCRIPTION, description);
        }

        Activity activity = getActivity();
        Context context = getContext();
        try {
            if (activity != null) {
                activity.startActivity(intent);
            } else if (context != null) {
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                context.startActivity(intent);
            } else {
                call.reject("Unable to open calendar app");
                return;
            }
            JSObject result = new JSObject();
            result.put("opened", true);
            call.resolve(result);
        } catch (ActivityNotFoundException e) {
            call.reject("No calendar app installed");
        } catch (RuntimeException e) {
            call.reject("Unable to open calendar app", e);
        }
    }

    static Calendar midnight() {
        Calendar day = Calendar.getInstance();
        day.set(Calendar.HOUR_OF_DAY, 0);
        day.set(Calendar.MINUTE, 0);
        day.set(Calendar.SECOND, 0);
        day.set(Calendar.MILLISECOND, 0);
        return day;
    }

    static JSObject read(Context context, int count) {
        return read(context, null, count);
    }

    static JSObject read(Context context, String startDate, int count) {
        int clamped = clampDays(count);
        Calendar day = parseStartDay(startDate);
        long start = day.getTimeInMillis();
        SimpleDateFormat date = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        SimpleDateFormat utc = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        utc.setTimeZone(TimeZone.getTimeZone("UTC"));
        SimpleDateFormat time = new SimpleDateFormat("HH:mm", Locale.UK);
        JSObject days = new JSObject();
        List<String> dayKeys = new ArrayList<>(clamped);
        for (int i = 0; i < clamped; i++) {
            String key = date.format(day.getTime());
            days.put(key, new JSArray());
            dayKeys.add(key);
            day.add(Calendar.DATE, 1);
        }
        String[] cols = {
            Instances.BEGIN,
            Instances.END,
            Instances.ALL_DAY,
            Instances.TITLE,
            Instances.EVENT_ID,
            Instances.CALENDAR_ID,
            Instances.DESCRIPTION,
            Instances.EVENT_LOCATION,
            Instances.DISPLAY_COLOR,
            Instances.CALENDAR_DISPLAY_NAME,
            Instances.CALENDAR_ACCESS_LEVEL
        };
        Uri.Builder uriBuilder = Instances.CONTENT_URI.buildUpon();
        ContentUris.appendId(uriBuilder, start - DAY_MS);
        ContentUris.appendId(uriBuilder, day.getTimeInMillis() + DAY_MS);
        try (Cursor rows = context.getContentResolver().query(
                uriBuilder.build(),
                cols,
                Instances.VISIBLE + "=1",
                null,
                Instances.ALL_DAY + " DESC, " + Instances.BEGIN + " ASC")) {
            if (rows == null) {
                throw new IllegalStateException("Calendar provider unavailable");
            }
            while (rows.moveToNext()) {
                long begin = rows.getLong(0);
                long end = rows.getLong(1);
                boolean all = rows.getInt(2) != 0;
                String rawTitle = rows.isNull(3) ? null : rows.getString(3);
                String title = (rawTitle == null || rawTitle.trim().isEmpty()) ? "Busy" : rawTitle;
                long eventId = rows.getLong(4);
                long calendarId = rows.getLong(5);
                String description = rows.isNull(6) ? "" : rows.getString(6);
                String location = rows.isNull(7) ? "" : rows.getString(7);
                String color = rows.isNull(8) ? DEFAULT_COLOR : formatColor(rows.getInt(8));
                String calendarName = rows.isNull(9) ? "" : rows.getString(9);
                boolean writable = !rows.isNull(10) && rows.getInt(10) >= Calendars.CAL_ACCESS_CONTRIBUTOR;

                SimpleDateFormat fmt = all ? utc : date;
                String first = fmt.format(new Date(begin));
                String last = fmt.format(new Date(Math.max(begin, end - 1)));
                String endTimeStr = (!all && end > begin) ? time.format(new Date(end)) : "";

                for (String key : dayKeys) {
                    if (key.compareTo(first) < 0 || key.compareTo(last) > 0) {
                        continue;
                    }
                    JSObject event = new JSObject();
                    event.put("eventId", eventId);
                    event.put("calendarId", calendarId);
                    event.put("calendarName", calendarName);
                    event.put("color", color);
                    event.put("title", title);
                    event.put("time", all ? "All day" : (key.equals(first) ? time.format(new Date(begin)) : "Ongoing"));
                    event.put("endTime", endTimeStr);
                    event.put("beginMs", begin);
                    event.put("endMs", end);
                    event.put("allDay", all);
                    event.put("location", location);
                    event.put("description", description);
                    event.put("writable", writable);
                    JSArray bucket = (JSArray) days.optJSONArray(key);
                    if (bucket != null) {
                        bucket.put(event);
                    }
                }
            }
        }
        return days;
    }

    private static int clampDays(int days) {
        return Math.max(1, Math.min(45, days));
    }

    private static Calendar parseStartDay(String startDate) {
        if (startDate == null || startDate.trim().isEmpty()) {
            return midnight();
        }
        SimpleDateFormat iso = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        iso.setLenient(false);
        try {
            Date parsed = iso.parse(startDate.trim());
            if (parsed != null) {
                Calendar cal = Calendar.getInstance();
                cal.setTime(parsed);
                cal.set(Calendar.HOUR_OF_DAY, 0);
                cal.set(Calendar.MINUTE, 0);
                cal.set(Calendar.SECOND, 0);
                cal.set(Calendar.MILLISECOND, 0);
                return cal;
            }
        } catch (ParseException ignored) {
        }
        return midnight();
    }

    private static long alignToUtcMidnight(long ms) {
        if (ms % DAY_MS == 0) {
            return ms;
        }
        Calendar local = Calendar.getInstance();
        local.setTimeInMillis(ms);
        Calendar utc = Calendar.getInstance(TimeZone.getTimeZone("UTC"));
        utc.clear();
        utc.set(local.get(Calendar.YEAR), local.get(Calendar.MONTH), local.get(Calendar.DAY_OF_MONTH), 0, 0, 0);
        utc.set(Calendar.MILLISECOND, 0);
        return utc.getTimeInMillis();
    }

    private static long findPrimaryWritableCalendarId(Context context) {
        String[] cols = { Calendars._ID };
        String selection = Calendars.VISIBLE + "=1 AND "
                + Calendars.CALENDAR_ACCESS_LEVEL + ">=" + Calendars.CAL_ACCESS_CONTRIBUTOR;
        String order = Calendars.IS_PRIMARY + " DESC, " + Calendars._ID + " ASC";
        try (Cursor rows = context.getContentResolver().query(
                Calendars.CONTENT_URI, cols, selection, null, order)) {
            if (rows != null && rows.moveToFirst()) {
                return rows.getLong(0);
            }
        }
        return -1L;
    }

    private static String formatColor(int color) {
        return String.format(Locale.US, "#%06X", color & 0x00FFFFFF);
    }

    private static boolean hasKey(PluginCall call, String name) {
        JSObject data = call.getData();
        return data != null && data.has(name);
    }

    private static Long optLong(PluginCall call, String name) {
        JSObject data = call.getData();
        if (data == null || data.isNull(name)) {
            return null;
        }
        Object raw = data.opt(name);
        if (raw instanceof Number) {
            return ((Number) raw).longValue();
        }
        if (raw instanceof String) {
            try {
                return Long.parseLong(((String) raw).trim());
            } catch (NumberFormatException ignored) {
            }
        }
        return null;
    }

    private static int optInt(PluginCall call, String name, int fallback) {
        JSObject data = call.getData();
        if (data == null || data.isNull(name)) {
            return fallback;
        }
        Object raw = data.opt(name);
        if (raw instanceof Number) {
            return ((Number) raw).intValue();
        }
        if (raw instanceof String) {
            try {
                return Integer.parseInt(((String) raw).trim());
            } catch (NumberFormatException ignored) {
            }
        }
        return fallback;
    }
}
