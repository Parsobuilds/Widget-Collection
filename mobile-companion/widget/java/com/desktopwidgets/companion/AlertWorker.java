package com.desktopwidgets.companion;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import androidx.annotation.NonNull;
import androidx.core.app.NotificationCompat;
import androidx.core.app.NotificationManagerCompat;
import androidx.core.content.ContextCompat;
import androidx.work.Constraints;
import androidx.work.ExistingPeriodicWorkPolicy;
import androidx.work.NetworkType;
import androidx.work.PeriodicWorkRequest;
import androidx.work.WorkManager;
import androidx.work.Worker;
import androidx.work.WorkerParameters;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import org.json.JSONArray;
import org.json.JSONObject;

public class AlertWorker extends Worker {
    public static final String WORK_NAME = "companion_alerts";
    public static final String CHANNEL_ID = "companion_alerts";
    private static final long COOLDOWN_MS = 30L * 60L * 1000L;
    private static final int ACCENT_RUST = 0xFFE0662B;

    public AlertWorker(@NonNull Context context, @NonNull WorkerParameters params) {
        super(context, params);
    }

    static void schedule(Context context) {
        Constraints constraints = new Constraints.Builder()
            .setRequiredNetworkType(NetworkType.CONNECTED)
            .build();
        PeriodicWorkRequest request = new PeriodicWorkRequest.Builder(AlertWorker.class, 15, TimeUnit.MINUTES)
            .setConstraints(constraints)
            .build();
        WorkManager.getInstance(context.getApplicationContext())
            .enqueueUniquePeriodicWork(WORK_NAME, ExistingPeriodicWorkPolicy.UPDATE, request);
    }

    static void cancel(Context context) {
        WorkManager.getInstance(context.getApplicationContext()).cancelUniqueWork(WORK_NAME);
    }

    @NonNull
    @Override
    public Result doWork() {
        Context ctx = getApplicationContext();
        if (CompanionHttp.getHost(ctx).isEmpty()) {
            return Result.success();
        }

        JSONObject vitals = CompanionHttp.getJson(ctx, "/api/desktop-monitor");
        if (vitals != null) {
            CompanionHttp.saveCache(ctx, CompanionHttp.CACHE_VITALS, vitals);
        }
        JSONObject services = CompanionHttp.getJson(ctx, "/api/services");
        if (services != null) {
            CompanionHttp.saveCache(ctx, CompanionHttp.CACHE_SERVICES, services);
        }
        JSONObject usage = CompanionHttp.getJson(ctx, "/api/usage-monitor");
        if (usage != null) {
            CompanionHttp.saveCache(ctx, CompanionHttp.CACHE_USAGE, usage);
        }
        JSONObject todo = CompanionHttp.getJson(ctx, "/api/todo");
        if (todo != null) {
            CompanionHttp.saveCache(ctx, CompanionHttp.CACHE_TODO, todo);
        }
        JSONObject goals = CompanionHttp.getJson(ctx, "/api/goals");
        if (goals != null) {
            CompanionHttp.saveCache(ctx, CompanionHttp.CACHE_GOALS, goals);
        }
        JSONObject localAi = CompanionHttp.getJson(ctx, "/api/local-models");
        if (localAi != null) {
            CompanionHttp.saveCache(ctx, CompanionHttp.CACHE_LOCAL_AI, localAi);
        }

        LocalAiWidget.refreshFromCache(ctx);
        TodoWidget.refreshFromCache(ctx);
        UsageWidget.refreshFromCache(ctx);
        VitalsWidget.refreshFromCache(ctx);

        if (!CompanionHttp.isAlertsEnabled(ctx)) {
            return Result.success();
        }

        ensureChannel(ctx);
        if (vitals != null) {
            checkVitalsAlerts(ctx, vitals);
        }
        if (services != null && CompanionHttp.isAlertServices(ctx)) {
            checkServicesAlerts(ctx, services);
        }
        if (usage != null) {
            checkUsageAlerts(ctx, usage);
        }
        return Result.success();
    }

    private static void checkVitalsAlerts(Context ctx, JSONObject vitals) {
        String host = vitals.optString("host", "Desktop");
        double cpuTemp = vitals.optDouble("cpu_temp", Double.NaN);
        float cpuLimit = CompanionHttp.getAlertCpuTemp(ctx);
        if (!Double.isNaN(cpuTemp) && cpuTemp >= cpuLimit) {
            maybeNotify(
                ctx,
                "cpu_temp",
                "High CPU Temp (" + host + ")",
                String.format(Locale.US, "CPU reached %.0f\u00b0C (threshold %.0f\u00b0C)", cpuTemp, cpuLimit),
                "Desktop",
                "hardware",
                android.R.drawable.ic_dialog_alert
            );
        }

        double gpuTemp = vitals.optDouble("gpu_temp", Double.NaN);
        float gpuLimit = CompanionHttp.getAlertGpuTemp(ctx);
        if (!Double.isNaN(gpuTemp) && gpuTemp >= gpuLimit) {
            maybeNotify(
                ctx,
                "gpu_temp",
                "High GPU Temp (" + host + ")",
                String.format(Locale.US, "GPU reached %.0f\u00b0C (threshold %.0f\u00b0C)", gpuTemp, gpuLimit),
                "Desktop",
                "hardware",
                android.R.drawable.ic_dialog_alert
            );
        }

        float diskLimit = CompanionHttp.getAlertDiskGb(ctx);
        JSONArray disks = vitals.optJSONArray("disks");
        if (disks != null) {
            for (int i = 0; i < disks.length(); i++) {
                JSONObject disk = disks.optJSONObject(i);
                if (disk == null) {
                    continue;
                }
                double freeGb = disk.optDouble("free_gb", Double.NaN);
                String mount = disk.optString("mount", "Drive");
                if (!Double.isNaN(freeGb) && freeGb <= diskLimit) {
                    maybeNotify(
                        ctx,
                        "disk_" + mount,
                        "Low Disk Space: " + mount,
                        String.format(Locale.US, "%.1f GB free on %s (limit %.0f GB)", freeGb, mount, diskLimit),
                        "Desktop",
                        "hardware",
                        android.R.drawable.ic_dialog_alert
                    );
                }
            }
        }
    }

    private static void checkServicesAlerts(Context ctx, JSONObject services) {
        SharedPreferences sp = CompanionHttp.cooldownPrefs(ctx);
        SharedPreferences.Editor ed = sp.edit();

        JSONArray localList = services.optJSONArray("services");
        if (localList != null) {
            for (int i = 0; i < localList.length(); i++) {
                JSONObject item = localList.optJSONObject(i);
                if (item == null) {
                    continue;
                }
                String id = item.optString("id", item.optString("name", ""));
                if (id.isEmpty()) {
                    continue;
                }
                String name = item.optString("name", id);
                boolean healthy = item.optBoolean("healthy", false);
                evaluateServiceTransition(ctx, sp, ed, "svc_" + id, name, healthy);
            }
        }

        JSONObject remotes = services.optJSONObject("remotes");
        if (remotes != null) {
            for (Iterator<String> it = remotes.keys(); it.hasNext();) {
                String remoteId = it.next();
                JSONObject remote = remotes.optJSONObject(remoteId);
                if (remote == null) {
                    continue;
                }
                String remoteName = remote.optString("host", remoteId);
                boolean reachable = remote.optBoolean("reachable", false);
                evaluateServiceTransition(ctx, sp, ed, "remote_host_" + remoteId, remoteName + " (host)", reachable);

                JSONArray rServices = remote.optJSONArray("services");
                if (rServices != null) {
                    for (int i = 0; i < rServices.length(); i++) {
                        JSONObject item = rServices.optJSONObject(i);
                        if (item == null) {
                            continue;
                        }
                        String id = item.optString("id", remoteId + ":" + item.optString("name", ""));
                        String name = remoteName + " \u00b7 " + item.optString("name", id);
                        boolean healthy = item.optBoolean("healthy", false);
                        evaluateServiceTransition(ctx, sp, ed, "svc_" + id, name, healthy);
                    }
                }
            }
        }
        ed.apply();
    }

    private static void evaluateServiceTransition(
        Context ctx,
        SharedPreferences sp,
        SharedPreferences.Editor ed,
        String stateKey,
        String label,
        boolean currentlyHealthy
    ) {
        String prefKey = "state_" + stateKey;
        boolean hadPrev = sp.contains(prefKey);
        boolean wasHealthy = sp.getBoolean(prefKey, false);
        ed.putBoolean(prefKey, currentlyHealthy);
        if (hadPrev && wasHealthy && !currentlyHealthy) {
            maybeNotify(
                ctx,
                "down_" + stateKey,
                "Service Offline: " + label,
                label + " transitioned from online to offline.",
                "Desktop",
                "hardware",
                android.R.drawable.ic_dialog_alert
            );
        }
    }

    private static void checkUsageAlerts(Context ctx, JSONObject usage) {
        JSONArray rows = usage.optJSONArray("rows");
        if (rows == null || rows.length() == 0) {
            return;
        }
        Set<String> favourites = new HashSet<>();
        JSONArray favArr = usage.optJSONArray("favourites");
        if (favArr != null) {
            for (int i = 0; i < favArr.length(); i++) {
                String fav = favArr.optString(i, "");
                if (!fav.isEmpty()) {
                    favourites.add(fav);
                }
            }
        }

        float quotaLimit = CompanionHttp.getAlertQuotaPct(ctx);
        boolean checkReset = CompanionHttp.isAlertQuotaReset(ctx);
        SharedPreferences sp = CompanionHttp.cooldownPrefs(ctx);
        SharedPreferences.Editor ed = sp.edit();

        for (int i = 0; i < rows.length(); i++) {
            JSONObject row = rows.optJSONObject(i);
            if (row == null || row.isNull("percent_used")) {
                continue;
            }
            double pct = row.optDouble("percent_used", Double.NaN);
            if (Double.isNaN(pct)) {
                continue;
            }
            String starKey = row.optString("star_key", "");
            if (starKey.isEmpty()) {
                starKey = row.optString("provider_id", row.optString("provider", ""))
                    + ":" + row.optString("model_id", "");
            }
            if (!favourites.isEmpty() && !favourites.contains(starKey)) {
                continue;
            }

            String label = row.optString("display_name", row.optString("model_id", starKey));
            String provider = row.optString("provider_label", "");
            if (!provider.isEmpty() && !label.toLowerCase(Locale.US).contains(provider.toLowerCase(Locale.US))) {
                label = provider + " \u00b7 " + label;
            }

            String prevKey = "usage_prev_" + starKey;
            float prevPct = sp.getFloat(prevKey, -1f);
            ed.putFloat(prevKey, (float) pct);

            if (pct >= quotaLimit) {
                maybeNotify(
                    ctx,
                    "quota_high_" + starKey,
                    "Quota High: " + label,
                    String.format(Locale.US, "%s is at %.0f%% used (limit %.0f%%)", label, pct, quotaLimit),
                    "Usage",
                    null,
                    android.R.drawable.ic_dialog_alert
                );
            } else if (checkReset && prevPct >= 80f && pct < 15.0) {
                maybeNotify(
                    ctx,
                    "quota_reset_" + starKey,
                    "Quota Reset: " + label,
                    String.format(Locale.US, "%s reset from %.0f%% down to %.0f%%", label, prevPct, pct),
                    "Usage",
                    null,
                    android.R.drawable.ic_popup_reminder
                );
            }
        }
        ed.apply();
    }

    private static void ensureChannel(Context ctx) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (nm == null) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(
            CHANNEL_ID,
            "Companion Alerts",
            NotificationManager.IMPORTANCE_DEFAULT
        );
        channel.setDescription("Hardware temperature, low disk, service status, and AI quota alerts");
        nm.createNotificationChannel(channel);
    }

    private static void maybeNotify(
        Context ctx,
        String alertKey,
        String title,
        String body,
        String screen,
        String subtab,
        int iconRes
    ) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
            && ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            return;
        }
        SharedPreferences sp = CompanionHttp.cooldownPrefs(ctx);
        String cdKey = "cd_" + alertKey;
        long now = System.currentTimeMillis();
        long last = sp.getLong(cdKey, 0L);
        if (now - last < COOLDOWN_MS) {
            return;
        }
        sp.edit().putLong(cdKey, now).apply();

        int notifId = Math.abs(alertKey.hashCode());
        PendingIntent tapIntent = CompanionHttp.navigatePendingIntent(ctx, notifId, screen, subtab, null);
        NotificationCompat.Builder builder = new NotificationCompat.Builder(ctx, CHANNEL_ID)
            .setSmallIcon(iconRes)
            .setColor(ACCENT_RUST)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .setAutoCancel(true)
            .setContentIntent(tapIntent);

        try {
            NotificationManagerCompat.from(ctx).notify(notifId, builder.build());
        } catch (SecurityException ignored) {
        }
    }
}
