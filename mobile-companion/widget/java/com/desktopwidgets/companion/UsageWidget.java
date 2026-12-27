package com.desktopwidgets.companion;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.view.View;
import android.widget.RemoteViews;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

public class UsageWidget extends AppWidgetProvider {
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor();
    private static final String ACTION_REFRESH = "refresh";
    private static final int MAX_ROWS = 4;
    private static final int COLOR_RUST_HIGHLIGHT = 0xFFF59A63;
    private static final int COLOR_DANGER = 0xFFF85149;

    @Override
    public void onReceive(Context context, Intent intent) {
        super.onReceive(context, intent);
        PendingResult pending = goAsync();
        WORKER.execute(() -> {
            try {
                refresh(context);
            } finally {
                pending.finish();
            }
        });
    }

    static void refresh(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, UsageWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject usage = CompanionHttp.fetchAndCache(context, "/api/usage-monitor", CompanionHttp.CACHE_USAGE);
        long ts = CompanionHttp.readCacheTimestamp(context, CompanionHttp.CACHE_USAGE);
        render(context, manager, ids, usage, ts);
    }

    static void refreshFromCache(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, UsageWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject usage = CompanionHttp.readCache(context, CompanionHttp.CACHE_USAGE);
        long ts = CompanionHttp.readCacheTimestamp(context, CompanionHttp.CACHE_USAGE);
        render(context, manager, ids, usage, ts);
    }

    private static void render(
        Context context,
        AppWidgetManager manager,
        int[] ids,
        JSONObject usage,
        long ts
    ) {
        String hostUrl = CompanionHttp.getHost(context);
        List<JSONObject> selected = selectTopRows(usage);
        String age = CompanionHttp.formatAge(ts);

        for (int id : ids) {
            RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.widget_usage);
            views.setTextViewText(R.id.usage_updated, age);

            PendingIntent openIntent = CompanionHttp.navigatePendingIntent(
                context, 3000 + id, "Usage", null, null
            );
            views.setOnClickPendingIntent(R.id.usage_root, openIntent);
            views.setOnClickPendingIntent(R.id.usage_header, openIntent);
            views.setOnClickPendingIntent(R.id.usage_empty, openIntent);

            PendingIntent refreshPi = PendingIntent.getBroadcast(
                context,
                3100 + id,
                new Intent(context, UsageWidget.class).setAction(ACTION_REFRESH),
                CompanionHttp.PENDING_FLAGS
            );
            views.setOnClickPendingIntent(R.id.btn_usage_refresh, refreshPi);

            views.removeAllViews(R.id.usage_rows);
            if (selected.isEmpty()) {
                views.setViewVisibility(R.id.usage_empty, View.VISIBLE);
                String msg = hostUrl.isEmpty()
                    ? "Connect app to view usage quotas"
                    : (usage == null ? "Offline \u00b7 tap refresh" : "No quota data available");
                views.setTextViewText(R.id.usage_empty, msg);
            } else {
                views.setViewVisibility(R.id.usage_empty, View.GONE);
                for (JSONObject item : selected) {
                    RemoteViews row = new RemoteViews(context.getPackageName(), R.layout.widget_usage_row);
                    String name = formatRowName(item);
                    double pct = item.optDouble("percent_used", 0.0);
                    int pctInt = (int) Math.max(0, Math.min(100, Math.round(pct)));
                    String reset = item.optString("reset_text", "");
                    row.setTextViewText(R.id.usage_row_name, name);
                    row.setTextViewText(R.id.usage_row_reset, reset);
                    row.setTextViewText(R.id.usage_row_pct, pctInt + "%");
                    row.setTextColor(R.id.usage_row_pct, pct >= 85.0 ? COLOR_DANGER : COLOR_RUST_HIGHLIGHT);
                    row.setProgressBar(R.id.usage_row_bar, 100, pctInt, false);
                    views.addView(R.id.usage_rows, row);
                }
            }
            manager.updateAppWidget(id, views);
        }
    }

    private static List<JSONObject> selectTopRows(JSONObject usage) {
        List<JSONObject> result = new ArrayList<>();
        if (usage == null) {
            return result;
        }
        JSONArray rows = usage.optJSONArray("rows");
        if (rows == null || rows.length() == 0) {
            return result;
        }
        Set<String> favs = new HashSet<>();
        JSONArray favArr = usage.optJSONArray("favourites");
        if (favArr != null) {
            for (int i = 0; i < favArr.length(); i++) {
                String f = favArr.optString(i, "");
                if (!f.isEmpty()) {
                    favs.add(f);
                }
            }
        }

        List<JSONObject> starred = new ArrayList<>();
        List<JSONObject> others = new ArrayList<>();
        for (int i = 0; i < rows.length(); i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row == null || row.isNull("percent_used")) {
                continue;
            }
            double pct = row.optDouble("percent_used", Double.NaN);
            if (Double.isNaN(pct)) {
                continue;
            }
            String key = row.optString("star_key", "");
            if (key.isEmpty()) {
                key = row.optString("provider_id", row.optString("provider", ""))
                    + ":" + row.optString("model_id", "");
            }
            if (favs.contains(key)) {
                starred.add(row);
            } else {
                others.add(row);
            }
        }

        Collections.sort(others, (a, b) -> Double.compare(
            b.optDouble("percent_used", 0.0),
            a.optDouble("percent_used", 0.0)
        ));

        for (JSONObject row : starred) {
            if (result.size() >= MAX_ROWS) {
                break;
            }
            result.add(row);
        }
        for (JSONObject row : others) {
            if (result.size() >= MAX_ROWS) {
                break;
            }
            result.add(row);
        }
        return result;
    }

    private static String formatRowName(JSONObject row) {
        String display = row.optString("display_name", row.optString("model_id", "Model")).trim();
        String provider = row.optString("provider_label", "").trim();
        if (!provider.isEmpty() && !display.toLowerCase(Locale.US).contains(provider.toLowerCase(Locale.US))) {
            return provider + " \u00b7 " + display;
        }
        return display;
    }
}
