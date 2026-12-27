package com.desktopwidgets.companion;

import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import org.json.JSONException;
import org.json.JSONObject;

final class CompanionHttp {
    static final String PREFS_NAME = "companion_sync";
    static final String COOLDOWN_PREFS = "alert_cooldowns";

    static final String KEY_HOST = "host";
    static final String KEY_TOKEN = "token";
    static final String KEY_ALERTS_ENABLED = "alerts_enabled";
    static final String KEY_ALERT_CPU_TEMP = "alert_cpu_temp";
    static final String KEY_ALERT_GPU_TEMP = "alert_gpu_temp";
    static final String KEY_ALERT_DISK_GB = "alert_disk_gb";
    static final String KEY_ALERT_QUOTA_PCT = "alert_quota_pct";
    static final String KEY_ALERT_SERVICES = "alert_services";
    static final String KEY_ALERT_QUOTA_RESET = "alert_quota_reset";

    static final String CACHE_VITALS = "cache_vitals";
    static final String CACHE_SERVICES = "cache_services";
    static final String CACHE_TODO = "cache_todo";
    static final String CACHE_GOALS = "cache_goals";
    static final String CACHE_USAGE = "cache_usage";
    static final String CACHE_LOCAL_AI = "cache_local_ai";

    static final float DEFAULT_CPU_TEMP = 85f;
    static final float DEFAULT_GPU_TEMP = 83f;
    static final float DEFAULT_DISK_GB = 15f;
    static final float DEFAULT_QUOTA_PCT = 85f;

    static final int PENDING_FLAGS = PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE;

    private static final int CONNECT_TIMEOUT_MS = 4000;
    private static final int READ_TIMEOUT_MS = 8000;

    private CompanionHttp() {}

    static SharedPreferences prefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    static SharedPreferences cooldownPrefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(COOLDOWN_PREFS, Context.MODE_PRIVATE);
    }

    static String normalizeHost(String raw) {
        if (raw == null) {
            return "";
        }
        String trimmed = raw.trim();
        while (trimmed.endsWith("/")) {
            trimmed = trimmed.substring(0, trimmed.length() - 1);
        }
        if (trimmed.isEmpty()) {
            return "";
        }
        if (!trimmed.startsWith("http://") && !trimmed.startsWith("https://")) {
            trimmed = "http://" + trimmed;
        }
        return trimmed;
    }

    static String getHost(Context context) {
        return normalizeHost(prefs(context).getString(KEY_HOST, ""));
    }

    static String getToken(Context context) {
        String token = prefs(context).getString(KEY_TOKEN, "");
        return token == null ? "" : token.trim();
    }

    static boolean isAlertsEnabled(Context context) {
        return prefs(context).getBoolean(KEY_ALERTS_ENABLED, false);
    }

    static float getAlertCpuTemp(Context context) {
        return prefs(context).getFloat(KEY_ALERT_CPU_TEMP, DEFAULT_CPU_TEMP);
    }

    static float getAlertGpuTemp(Context context) {
        return prefs(context).getFloat(KEY_ALERT_GPU_TEMP, DEFAULT_GPU_TEMP);
    }

    static float getAlertDiskGb(Context context) {
        return prefs(context).getFloat(KEY_ALERT_DISK_GB, DEFAULT_DISK_GB);
    }

    static float getAlertQuotaPct(Context context) {
        return prefs(context).getFloat(KEY_ALERT_QUOTA_PCT, DEFAULT_QUOTA_PCT);
    }

    static boolean isAlertServices(Context context) {
        return prefs(context).getBoolean(KEY_ALERT_SERVICES, true);
    }

    static boolean isAlertQuotaReset(Context context) {
        return prefs(context).getBoolean(KEY_ALERT_QUOTA_RESET, true);
    }

    static void saveCache(Context context, String cacheKey, JSONObject payload) {
        if (payload == null) {
            return;
        }
        prefs(context).edit()
            .putString(cacheKey, payload.toString())
            .putLong(cacheKey + "_ts", System.currentTimeMillis())
            .apply();
    }

    static JSONObject readCache(Context context, String cacheKey) {
        String raw = prefs(context).getString(cacheKey, null);
        if (raw == null || raw.isEmpty()) {
            return null;
        }
        try {
            return new JSONObject(raw);
        } catch (JSONException e) {
            return null;
        }
    }

    static long readCacheTimestamp(Context context, String cacheKey) {
        return prefs(context).getLong(cacheKey + "_ts", 0L);
    }

    static JSONObject fetchAndCache(Context context, String path, String cacheKey) {
        JSONObject fresh = getJson(context, path);
        if (fresh != null) {
            saveCache(context, cacheKey, fresh);
            return fresh;
        }
        return readCache(context, cacheKey);
    }

    static JSONObject getJson(Context context, String path) {
        return requestJson(context, "GET", path, null);
    }

    static JSONObject postJson(Context context, String path, JSONObject body) {
        return requestJson(context, "POST", path, body == null ? new JSONObject() : body);
    }

    private static JSONObject requestJson(Context context, String method, String path, JSONObject body) {
        String host = getHost(context);
        if (host.isEmpty()) {
            return null;
        }
        String suffix = path == null ? "" : (path.startsWith("/") ? path : "/" + path);
        HttpURLConnection conn = null;
        try {
            conn = (HttpURLConnection) URI.create(host + suffix).toURL().openConnection();
            conn.setRequestMethod(method);
            conn.setConnectTimeout(CONNECT_TIMEOUT_MS);
            conn.setReadTimeout(READ_TIMEOUT_MS);
            conn.setUseCaches(false);
            conn.setRequestProperty("Accept", "application/json");
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            String token = getToken(context);
            if (!token.isEmpty()) {
                conn.setRequestProperty("Authorization", "Bearer " + token);
            }
            if ("POST".equals(method)) {
                byte[] bytes = (body == null ? "{}" : body.toString()).getBytes(StandardCharsets.UTF_8);
                conn.setDoOutput(true);
                conn.setFixedLengthStreamingMode(bytes.length);
                try (OutputStream out = conn.getOutputStream()) {
                    out.write(bytes);
                }
            }
            int code = conn.getResponseCode();
            if (code < 200 || code >= 300) {
                return null;
            }
            String text = readStream(conn.getInputStream());
            if (text.isEmpty()) {
                return new JSONObject();
            }
            return new JSONObject(text);
        } catch (IOException | JSONException | IllegalArgumentException | SecurityException e) {
            return null;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private static String readStream(InputStream in) throws IOException {
        if (in == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder();
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                sb.append(line);
            }
        }
        return sb.toString().trim();
    }

    static Intent navigateIntent(Context context, String screen, String subtab, String date) {
        Intent intent = new Intent(context, MainActivity.class);
        intent.setAction("navigate");
        intent.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        if (screen != null) {
            intent.putExtra("screen", screen);
        }
        if (subtab != null) {
            intent.putExtra("subtab", subtab);
        }
        if (date != null) {
            intent.putExtra("date", date);
        }
        return intent;
    }

    static PendingIntent navigatePendingIntent(Context context, int requestCode, String screen, String subtab, String date) {
        return PendingIntent.getActivity(
            context,
            requestCode,
            navigateIntent(context, screen, subtab, date),
            PENDING_FLAGS
        );
    }

    static String formatAge(long timestampMs) {
        if (timestampMs <= 0L) {
            return "";
        }
        long diffSec = Math.max(0L, (System.currentTimeMillis() - timestampMs) / 1000L);
        if (diffSec < 60L) {
            return "now";
        }
        long diffMin = diffSec / 60L;
        if (diffMin < 60L) {
            return diffMin + "m ago";
        }
        long diffHr = diffMin / 60L;
        if (diffHr < 24L) {
            return diffHr + "h ago";
        }
        return (diffHr / 24L) + "d ago";
    }
}
