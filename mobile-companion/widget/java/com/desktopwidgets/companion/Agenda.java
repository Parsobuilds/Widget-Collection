package com.desktopwidgets.companion;

import android.Manifest;
import android.content.Context;
import android.database.Cursor;
import android.provider.CalendarContract.Instances;
import com.getcapacitor.*;
import com.getcapacitor.annotation.*;
import java.text.SimpleDateFormat;
import java.util.*;

@CapacitorPlugin(name="Agenda", permissions=@Permission(alias="read", strings=Manifest.permission.READ_CALENDAR))
public class Agenda extends Plugin {
    @PluginMethod public void launchDate(PluginCall call) {
        android.content.Intent intent = getActivity().getIntent();
        JSObject result = new JSObject();
        if ("agenda".equals(intent.getAction())) {
            result.put("date", intent.getStringExtra("date"));
            intent.setAction(null);
        }
        call.resolve(result);
    }

    @PluginMethod public void events(PluginCall call) {
        if (getPermissionState("read") != PermissionState.GRANTED) {
            if (call.getBoolean("ask", false)) requestPermissionForAlias("read", call, "granted");
            else call.reject("Calendar access required");
        } else granted(call);
    }

    @PermissionCallback private void granted(PluginCall call) {
        if (getPermissionState("read") != PermissionState.GRANTED) {
            call.reject("Calendar access required");
            return;
        }
        getBridge().execute(() -> {
            try {
                JSObject result = new JSObject();
                result.put("days", read(getContext(), 14));
                call.resolve(result);
                AgendaWidget.refresh(getContext());
            } catch (RuntimeException e) { call.reject("Unable to read calendar"); }
        });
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
        Calendar day = midnight();
        long start = day.getTimeInMillis();
        SimpleDateFormat date = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        SimpleDateFormat utc = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        utc.setTimeZone(TimeZone.getTimeZone("UTC"));
        SimpleDateFormat time = new SimpleDateFormat("HH:mm", Locale.UK);
        JSObject days = new JSObject();
        for (int i=0; i<count; i++) {
            days.put(date.format(day.getTime()), new JSArray());
            day.add(Calendar.DATE, 1);
        }
        // All-day boundaries are UTC dates. Include the adjacent UTC days.
        String[] cols = {Instances.BEGIN, Instances.END, Instances.ALL_DAY, Instances.TITLE};
        try (Cursor rows = Instances.query(context.getContentResolver(), cols,
                start-86400000L, day.getTimeInMillis()+86400000L)) {
            if (rows == null) throw new IllegalStateException();
            while (rows.moveToNext()) {
                long begin = rows.getLong(0), end = rows.getLong(1);
                boolean all = rows.getInt(2) != 0;
                SimpleDateFormat fmt = all ? utc : date;
                String first = fmt.format(new Date(begin));
                String last = fmt.format(new Date(Math.max(begin,end-1)));
                for (Iterator<String> keys=days.keys(); keys.hasNext();) {
                    String key = keys.next();
                    if (key.compareTo(first)<0 || key.compareTo(last)>0) continue;
                    JSObject event = new JSObject();
                    event.put("title", rows.isNull(3) ? "Busy" : rows.getString(3));
                    event.put("time", all ? "All day" : key.equals(first) ? time.format(new Date(begin)) : "Ongoing");
                    days.optJSONArray(key).put(event);
                }
            }
        }
        return days;
    }
}
