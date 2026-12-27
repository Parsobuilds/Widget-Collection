package com.desktopwidgets.companion;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import androidx.core.content.ContextCompat;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;

@CapacitorPlugin(
    name = "CompanionBridge",
    permissions = @Permission(alias = "notifications", strings = { "android.permission.POST_NOTIFICATIONS" })
)
public class CompanionBridge extends Plugin {

    @PluginMethod
    public void syncConfig(PluginCall call) {
        Context ctx = getContext();
        SharedPreferences.Editor ed = CompanionHttp.prefs(ctx).edit();
        if (call.hasOption("host")) {
            ed.putString(CompanionHttp.KEY_HOST, CompanionHttp.normalizeHost(call.getString("host", "")));
        }
        if (call.hasOption("token")) {
            String tok = call.getString("token", "");
            ed.putString(CompanionHttp.KEY_TOKEN, tok == null ? "" : tok.trim());
        }
        if (call.hasOption("alertsEnabled")) {
            Boolean v = call.getBoolean("alertsEnabled");
            if (v != null) {
                ed.putBoolean(CompanionHttp.KEY_ALERTS_ENABLED, v);
            }
        }
        putOptionalFloat(ed, call, "cpuTemp", CompanionHttp.KEY_ALERT_CPU_TEMP);
        putOptionalFloat(ed, call, "gpuTemp", CompanionHttp.KEY_ALERT_GPU_TEMP);
        putOptionalFloat(ed, call, "diskGb", CompanionHttp.KEY_ALERT_DISK_GB);
        putOptionalFloat(ed, call, "quotaPct", CompanionHttp.KEY_ALERT_QUOTA_PCT);
        if (call.hasOption("servicesDown")) {
            Boolean v = call.getBoolean("servicesDown");
            if (v != null) {
                ed.putBoolean(CompanionHttp.KEY_ALERT_SERVICES, v);
            }
        }
        if (call.hasOption("quotaReset")) {
            Boolean v = call.getBoolean("quotaReset");
            if (v != null) {
                ed.putBoolean(CompanionHttp.KEY_ALERT_QUOTA_RESET, v);
            }
        }
        ed.apply();

        String host = CompanionHttp.getHost(ctx);
        boolean alertsEnabled = CompanionHttp.isAlertsEnabled(ctx);
        if (alertsEnabled && !host.isEmpty()) {
            AlertWorker.schedule(ctx);
        } else {
            AlertWorker.cancel(ctx);
        }

        getBridge().execute(() -> {
            LocalAiWidget.refresh(ctx);
            TodoWidget.refresh(ctx);
            UsageWidget.refresh(ctx);
            VitalsWidget.refresh(ctx);
        });

        call.resolve(buildConfigObject(ctx));
    }

    @PluginMethod
    public void getConfig(PluginCall call) {
        call.resolve(buildConfigObject(getContext()));
    }

    @PluginMethod
    public void requestNotifications(PluginCall call) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            JSObject result = new JSObject();
            result.put("granted", true);
            call.resolve(result);
            return;
        }
        if (isNotificationsGranted(getContext())) {
            JSObject result = new JSObject();
            result.put("granted", true);
            call.resolve(result);
            return;
        }
        requestPermissionForAlias("notifications", call, "notificationsCallback");
    }

    @PermissionCallback
    private void notificationsCallback(PluginCall call) {
        JSObject result = new JSObject();
        boolean granted = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU
            || getPermissionState("notifications") == PermissionState.GRANTED
            || isNotificationsGranted(getContext());
        result.put("granted", granted);
        call.resolve(result);
    }

    @PluginMethod
    public void refreshWidgets(PluginCall call) {
        Context ctx = getContext();
        getBridge().execute(() -> {
            LocalAiWidget.refresh(ctx);
            TodoWidget.refresh(ctx);
            UsageWidget.refresh(ctx);
            VitalsWidget.refresh(ctx);
            AgendaWidget.refresh(ctx);
        });
        JSObject result = new JSObject();
        result.put("ok", true);
        call.resolve(result);
    }

    @PluginMethod
    public void launchTarget(PluginCall call) {
        JSObject result = new JSObject();
        Activity activity = getActivity();
        Intent intent = activity == null ? null : activity.getIntent();
        if (intent != null && "navigate".equals(intent.getAction())) {
            String screen = intent.getStringExtra("screen");
            String subtab = intent.getStringExtra("subtab");
            String date = intent.getStringExtra("date");
            if (screen != null) {
                result.put("screen", screen);
            }
            if (subtab != null) {
                result.put("subtab", subtab);
            }
            if (date != null) {
                result.put("date", date);
            }
            intent.setAction(null);
            intent.removeExtra("screen");
            intent.removeExtra("subtab");
            intent.removeExtra("date");
        }
        call.resolve(result);
    }

    private static void putOptionalFloat(SharedPreferences.Editor ed, PluginCall call, String optionKey, String prefKey) {
        if (!call.hasOption(optionKey)) {
            return;
        }
        Double val = call.getDouble(optionKey);
        if (val != null && !val.isNaN() && !val.isInfinite()) {
            ed.putFloat(prefKey, val.floatValue());
        }
    }

    private static boolean isNotificationsGranted(Context ctx) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return true;
        }
        return ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS)
            == PackageManager.PERMISSION_GRANTED;
    }

    private static JSObject buildConfigObject(Context ctx) {
        JSObject out = new JSObject();
        out.put("host", CompanionHttp.getHost(ctx));
        out.put("token", CompanionHttp.getToken(ctx));
        out.put("alertsEnabled", CompanionHttp.isAlertsEnabled(ctx));
        out.put("cpuTemp", CompanionHttp.getAlertCpuTemp(ctx));
        out.put("gpuTemp", CompanionHttp.getAlertGpuTemp(ctx));
        out.put("diskGb", CompanionHttp.getAlertDiskGb(ctx));
        out.put("quotaPct", CompanionHttp.getAlertQuotaPct(ctx));
        out.put("servicesDown", CompanionHttp.isAlertServices(ctx));
        out.put("quotaReset", CompanionHttp.isAlertQuotaReset(ctx));
        out.put("notificationsGranted", isNotificationsGranted(ctx));
        return out;
    }
}
