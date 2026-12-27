package com.desktopwidgets.companion;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.widget.RemoteViews;
import java.util.Iterator;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONObject;

public class VitalsWidget extends AppWidgetProvider {
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor();
    private static final String ACTION_REFRESH = "refresh";

    private static final int DOT_ONLINE = 0xFF3FB950;
    private static final int DOT_PARTIAL = 0xFFF59A63;
    private static final int DOT_OFFLINE = 0xFFF85149;
    private static final int DOT_MUTED = 0xFF6B7280;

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
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, VitalsWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject vitals = CompanionHttp.fetchAndCache(context, "/api/desktop-monitor", CompanionHttp.CACHE_VITALS);
        JSONObject services = CompanionHttp.fetchAndCache(context, "/api/services", CompanionHttp.CACHE_SERVICES);
        long ts = CompanionHttp.readCacheTimestamp(context, CompanionHttp.CACHE_VITALS);
        render(context, manager, ids, vitals, services, ts);
    }

    static void refreshFromCache(Context context) {
        AppWidgetManager manager = AppWidgetManager.getInstance(context);
        int[] ids = manager.getAppWidgetIds(new ComponentName(context, VitalsWidget.class));
        if (ids.length == 0) {
            return;
        }
        JSONObject vitals = CompanionHttp.readCache(context, CompanionHttp.CACHE_VITALS);
        JSONObject services = CompanionHttp.readCache(context, CompanionHttp.CACHE_SERVICES);
        long ts = CompanionHttp.readCacheTimestamp(context, CompanionHttp.CACHE_VITALS);
        render(context, manager, ids, vitals, services, ts);
    }

    private static void render(
        Context context,
        AppWidgetManager manager,
        int[] ids,
        JSONObject vitals,
        JSONObject services,
        long ts
    ) {
        String hostUrl = CompanionHttp.getHost(context);
        String age = CompanionHttp.formatAge(ts);

        String hostLabel = "PC Vitals";
        String cpuText = "--%";
        String gpuText = "--%";
        String vramText = "--";
        boolean localOnline = vitals != null && vitals.optBoolean("online", true);

        if (vitals != null) {
            String hostName = vitals.optString("host", "").trim();
            hostLabel = hostName.isEmpty() ? "Desktop" : hostName;
            if (!age.isEmpty()) {
                hostLabel = hostLabel + " \u00b7 " + age;
            }
            cpuText = formatLoadTemp(
                vitals.optDouble("cpu_load", Double.NaN),
                vitals.optDouble("cpu_temp", Double.NaN)
            );
            gpuText = formatLoadTemp(
                vitals.optDouble("gpu_load", Double.NaN),
                vitals.optDouble("gpu_temp", Double.NaN)
            );
            vramText = formatVram(
                vitals.optDouble("vram_used", Double.NaN),
                vitals.optDouble("vram_total", Double.NaN),
                vitals.optDouble("vram_pct", Double.NaN)
            );
        } else if (hostUrl.isEmpty()) {
            hostLabel = "Tap to pair PC";
        } else {
            hostLabel = "Offline";
        }

        int dotColor = DOT_MUTED;
        String remoteLabel = "Local";
        if (services != null) {
            JSONObject remotes = services.optJSONObject("remotes");
            if (remotes != null && remotes.length() > 0) {
                int total = 0;
                int up = 0;
                String singleName = null;
                for (Iterator<String> it = remotes.keys(); it.hasNext();) {
                    String key = it.next();
                    JSONObject r = remotes.optJSONObject(key);
                    if (r == null) {
                        continue;
                    }
                    total++;
                    if (r.optBoolean("reachable", false)) {
                        up++;
                    }
                    if (total == 1) {
                        singleName = r.optString("host", key);
                    }
                }
                if (total > 0) {
                    if (up == total) {
                        dotColor = DOT_ONLINE;
                    } else if (up > 0) {
                        dotColor = DOT_PARTIAL;
                    } else {
                        dotColor = DOT_OFFLINE;
                    }
                    remoteLabel = total == 1 && singleName != null
                        ? singleName
                        : (up + "/" + total + " remote");
                }
            } else {
                dotColor = localOnline ? DOT_ONLINE : DOT_OFFLINE;
                remoteLabel = localOnline ? "Online" : "Offline";
            }
        } else if (vitals != null) {
            dotColor = localOnline ? DOT_ONLINE : DOT_OFFLINE;
            remoteLabel = localOnline ? "Online" : "Offline";
        }

        for (int id : ids) {
            RemoteViews views = new RemoteViews(context.getPackageName(), R.layout.widget_vitals);
            views.setTextViewText(R.id.vitals_host, hostLabel);
            views.setTextViewText(R.id.vitals_cpu, cpuText);
            views.setTextViewText(R.id.vitals_gpu, gpuText);
            views.setTextViewText(R.id.vitals_vram, vramText);
            views.setTextColor(R.id.vitals_remote_dot, dotColor);
            views.setTextViewText(R.id.vitals_remote_label, remoteLabel);

            PendingIntent openIntent = CompanionHttp.navigatePendingIntent(
                context, 4000 + id, "Desktop", "hardware", null
            );
            views.setOnClickPendingIntent(R.id.vitals_root, openIntent);
            views.setOnClickPendingIntent(R.id.vitals_header, openIntent);

            PendingIntent refreshPi = PendingIntent.getBroadcast(
                context,
                4100 + id,
                new Intent(context, VitalsWidget.class).setAction(ACTION_REFRESH),
                CompanionHttp.PENDING_FLAGS
            );
            views.setOnClickPendingIntent(R.id.btn_vitals_refresh, refreshPi);

            manager.updateAppWidget(id, views);
        }
    }

    private static String formatLoadTemp(double load, double temp) {
        boolean hasLoad = !Double.isNaN(load);
        boolean hasTemp = !Double.isNaN(temp);
        if (hasLoad && hasTemp) {
            return String.format(Locale.US, "%.0f%% \u00b7 %.0f\u00b0C", load, temp);
        }
        if (hasLoad) {
            return String.format(Locale.US, "%.0f%%", load);
        }
        if (hasTemp) {
            return String.format(Locale.US, "%.0f\u00b0C", temp);
        }
        return "--";
    }

    private static String formatVram(double usedGb, double totalGb, double pct) {
        boolean hasUsed = !Double.isNaN(usedGb);
        boolean hasTotal = !Double.isNaN(totalGb) && totalGb > 0.0;
        boolean hasPct = !Double.isNaN(pct);
        if (!hasPct && hasUsed && hasTotal) {
            pct = (usedGb / totalGb) * 100.0;
            hasPct = true;
        }
        if (hasUsed && hasPct) {
            return String.format(Locale.US, "%.1fG \u00b7 %.0f%%", usedGb, pct);
        }
        if (hasUsed && hasTotal) {
            return String.format(Locale.US, "%.1f/%.0fG", usedGb, totalGb);
        }
        if (hasPct) {
            return String.format(Locale.US, "%.0f%%", pct);
        }
        return "--";
    }
}
