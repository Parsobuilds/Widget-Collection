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
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

public class LocalAiWidget extends AppWidgetProvider {
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor();
    private static final String ACTION_REFRESH = "refresh";
    private static final String ACTION_UNLOAD_LOCAL = "unload_local";

    private static final int[] SLOT_IDS = {
        R.id.local_ai_host_0,
        R.id.local_ai_host_1,
        R.id.local_ai_host_2
    };
    private static final int[] NAME_IDS = {
        R.id.local_ai_host_0_name,
        R.id.local_ai_host_1_name,
        R.id.local_ai_host_2_name
    };
    private static final int[] VRAM_IDS = {
        R.id.local_ai_host_0_vram,
        R.id.local_ai_host_1_vram,
        R.id.local_ai_host_2_vram
    };
    private static final int[] MODELS_IDS = {
        R.id.local_ai_host_0_models,
        R.id.local_ai_host_1_models,
        R.id.local_ai_host_2_models
    };
    private static final int[] BAR_IDS = {
        R.id.local_ai_host_0_bar,
        R.id.local_ai_host_1_bar,
        R.id.local_ai_host_2_bar
    };

    private static final class HostEntry {
        final String name;
        final String modelsSummary;
        final String vramLabel;
        final int vramPct;

        HostEntry(String name, String modelsSummary, String vramLabel, int vramPct) {
            this.name = name;
            this.modelsSummary = modelsSummary;
            this.vramLabel = vramLabel;
            this.vramPct = vramPct;
        }
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        super.onReceive(context, intent);
        String action = intent == null ? null : intent.getAction();
        PendingResult pending = goAsync();
        WORKER.execute(() -> {
            try {
                if (ACTION_UNLOAD_LOCAL.equals(action)) {
                    JSONObject body = new JSONObject();
                    try {
                        body.put("host_id", "local");
                    } catch (JSONException ignored) {
                    }
                    CompanionHttp.postJson(context, "/api/local-models/unload-all", body);
                }
                refresh(context);
            } finally {
                pending.finish();
            }
        });
    }

    static void refresh(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, LocalAiWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject data = CompanionHttp.fetchAndCache(context, "/api/local-models", CompanionHttp.CACHE_LOCAL_AI);
        long ts = CompanionHttp.readCacheTimestamp(context, CompanionHttp.CACHE_LOCAL_AI);
        render(context, manager, ids, data, ts);
    }

    static void refreshFromCache(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, LocalAiWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject data = CompanionHttp.readCache(context, CompanionHttp.CACHE_LOCAL_AI);
        long ts = CompanionHttp.readCacheTimestamp(context, CompanionHttp.CACHE_LOCAL_AI);
        render(context, manager, ids, data, ts);
    }

    private static void render(Context context, AppWidgetManager manager, int[] ids, JSONObject data, long ts) {
        List<HostEntry> entries = parseHosts(data);
        String hostUrl = CompanionHttp.getHost(context);
        String age = CompanionHttp.formatAge(ts);
        String statusText;
        if (hostUrl.isEmpty()) {
            statusText = "Open app to pair sync server";
        } else if (data == null) {
            statusText = "Offline \u00b7 tap refresh";
        } else {
            statusText = entries.size() + (entries.size() == 1 ? " host" : " hosts")
                + (age.isEmpty() ? "" : " \u00b7 " + age);
        }

        for (int id : ids) {
            RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.widget_local_ai);
            views.setTextViewText(R.id.local_ai_status, statusText);

            PendingIntent openIntent = CompanionHttp.navigatePendingIntent(
                context, 1000 + id, "Desktop", "localai", null
            );
            views.setOnClickPendingIntent(R.id.local_ai_title, openIntent);
            views.setOnClickPendingIntent(R.id.local_ai_status, openIntent);
            views.setOnClickPendingIntent(R.id.local_ai_empty, openIntent);

            PendingIntent refreshPi = PendingIntent.getBroadcast(
                context,
                1100 + id,
                new Intent(context, LocalAiWidget.class).setAction(ACTION_REFRESH),
                CompanionHttp.PENDING_FLAGS
            );
            views.setOnClickPendingIntent(R.id.btn_local_ai_refresh, refreshPi);

            PendingIntent unloadPi = PendingIntent.getBroadcast(
                context,
                1200 + id,
                new Intent(context, LocalAiWidget.class).setAction(ACTION_UNLOAD_LOCAL),
                CompanionHttp.PENDING_FLAGS
            );
            views.setOnClickPendingIntent(R.id.btn_unload_local, unloadPi);

            if (entries.isEmpty()) {
                for (int slotId : SLOT_IDS) {
                    views.setViewVisibility(slotId, View.GONE);
                }
                views.setViewVisibility(R.id.local_ai_empty, View.VISIBLE);
                views.setTextViewText(
                    R.id.local_ai_empty,
                    hostUrl.isEmpty() ? "Connect app to view local models" : "No active local AI models"
                );
            } else {
                views.setViewVisibility(R.id.local_ai_empty, View.GONE);
                for (int i = 0; i < SLOT_IDS.length; i++) {
                    if (i < entries.size()) {
                        HostEntry entry = entries.get(i);
                        views.setViewVisibility(SLOT_IDS[i], View.VISIBLE);
                        views.setTextViewText(NAME_IDS[i], entry.name);
                        views.setTextViewText(VRAM_IDS[i], entry.vramLabel);
                        views.setTextViewText(MODELS_IDS[i], entry.modelsSummary);
                        views.setProgressBar(BAR_IDS[i], 100, entry.vramPct, false);
                        views.setOnClickPendingIntent(SLOT_IDS[i], openIntent);
                    } else {
                        views.setViewVisibility(SLOT_IDS[i], View.GONE);
                    }
                }
            }
            manager.updateAppWidget(id, views);
        }
    }

    private static List<HostEntry> parseHosts(JSONObject data) {
        List<HostEntry> out = new ArrayList<>();
        if (data == null) {
            return out;
        }
        JSONArray hostsArr = data.optJSONArray("hosts");
        if (hostsArr != null) {
            for (int i = 0; i < hostsArr.length() && out.size() < SLOT_IDS.length; i++) {
                JSONObject host = hostsArr.optJSONObject(i);
                if (host != null) {
                    out.add(parseHostObject(host, "Host " + (i + 1)));
                }
            }
            return out;
        }
        JSONObject hostsObj = data.optJSONObject("hosts");
        if (hostsObj != null) {
            for (Iterator<String> it = hostsObj.keys(); it.hasNext() && out.size() < SLOT_IDS.length;) {
                String key = it.next();
                JSONObject host = hostsObj.optJSONObject(key);
                if (host != null) {
                    out.add(parseHostObject(host, key));
                }
            }
            return out;
        }
        if (data.has("models") || data.has("loaded_models") || data.has("active_models")) {
            out.add(parseHostObject(data, data.optString("host", "Local")));
        }
        return out;
    }

    private static HostEntry parseHostObject(JSONObject host, String fallbackName) {
        String name = firstNonEmpty(
            host.optString("name", ""),
            host.optString("label", ""),
            host.optString("host", ""),
            host.optString("id", ""),
            host.optString("host_id", ""),
            fallbackName
        );
        boolean online = host.optBoolean("online", host.optBoolean("reachable", true));

        double vramPct = extractDouble(host, "vram_pct", "vram_percent");
        double vramUsed = extractDouble(host, "vram_used_gb", "vram_used");
        double vramTotal = extractDouble(host, "vram_total_gb", "vram_total");
        JSONObject gpuObj = host.optJSONObject("gpu");
        if (gpuObj == null) {
            gpuObj = host.optJSONObject("vram");
        }
        if (gpuObj != null) {
            if (Double.isNaN(vramPct)) {
                vramPct = extractDouble(gpuObj, "vram_pct", "pct", "percent");
            }
            if (Double.isNaN(vramUsed)) {
                vramUsed = extractDouble(gpuObj, "vram_used_gb", "used_gb", "used");
            }
            if (Double.isNaN(vramTotal)) {
                vramTotal = extractDouble(gpuObj, "vram_total_gb", "total_gb", "total");
            }
        }
        if (Double.isNaN(vramPct) && !Double.isNaN(vramUsed) && !Double.isNaN(vramTotal) && vramTotal > 0.0) {
            vramPct = (vramUsed / vramTotal) * 100.0;
        }

        String vramLabel;
        int pctClamped;
        if (!online) {
            vramLabel = "Offline";
            pctClamped = 0;
        } else if (!Double.isNaN(vramPct)) {
            pctClamped = (int) Math.max(0, Math.min(100, Math.round(vramPct)));
            if (!Double.isNaN(vramUsed) && !Double.isNaN(vramTotal) && vramTotal > 0.0) {
                vramLabel = String.format(Locale.US, "%.1f/%.0fG (%d%%)", vramUsed, vramTotal, pctClamped);
            } else {
                vramLabel = "VRAM " + pctClamped + "%";
            }
        } else {
            vramLabel = "VRAM --";
            pctClamped = 0;
        }

        List<String> modelNames = extractModels(host);
        String summary;
        if (!online) {
            summary = "Unreachable";
        } else if (modelNames.isEmpty()) {
            summary = "Idle \u00b7 no model loaded";
        } else {
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < modelNames.size(); i++) {
                if (i > 0) {
                    sb.append(", ");
                }
                sb.append(modelNames.get(i));
            }
            summary = sb.toString();
        }
        return new HostEntry(name, summary, vramLabel, pctClamped);
    }

    private static List<String> extractModels(JSONObject host) {
        List<String> names = new ArrayList<>();
        JSONArray arr = host.optJSONArray("active_models");
        if (arr == null) {
            arr = host.optJSONArray("loaded_models");
        }
        if (arr == null) {
            arr = host.optJSONArray("models");
        }
        if (arr == null) {
            return names;
        }
        for (int i = 0; i < arr.length(); i++) {
            Object raw = arr.opt(i);
            if (raw instanceof String s) {
                if (!s.trim().isEmpty()) {
                    names.add(s.trim());
                }
            } else if (raw instanceof JSONObject obj) {
                if (obj.has("loaded") && !obj.optBoolean("loaded", true)) {
                    continue;
                }
                if (obj.has("active") && !obj.optBoolean("active", true)) {
                    continue;
                }
                String label = firstNonEmpty(
                    obj.optString("display_name", ""),
                    obj.optString("name", ""),
                    obj.optString("model", ""),
                    obj.optString("id", ""),
                    ""
                );
                if (!label.isEmpty()) {
                    names.add(label);
                }
            }
        }
        return names;
    }

    private static double extractDouble(JSONObject obj, String... keys) {
        for (String key : keys) {
            if (obj.has(key) && !obj.isNull(key)) {
                double val = obj.optDouble(key, Double.NaN);
                if (!Double.isNaN(val)) {
                    return val;
                }
            }
        }
        return Double.NaN;
    }

    private static String firstNonEmpty(String... values) {
        for (String v : values) {
            if (v != null && !v.trim().isEmpty()) {
                return v.trim();
            }
        }
        return "";
    }
}
