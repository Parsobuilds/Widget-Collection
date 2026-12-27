/**
 * Smart Alerts, Native CompanionBridge Sync, Deep-Link Navigation & Foreground Checker
 * Persists alert rules in localStorage, syncs them to Android CompanionBridge (widgets + AlertWorker),
 * and runs a 30-minute per-key cooldown foreground alert checker while the app is open.
 */

(() => {
  const STORAGE_KEY = 'dw_alert_rules';
  const COOLDOWN_MS = 30 * 60 * 1000;

  const DEFAULT_RULES = {
    alertsEnabled: false,
    cpuTemp: 85,
    gpuTemp: 85,
    diskGb: 25,
    quotaPct: 90,
    servicesDown: true,
    quotaReset: true,
  };

  const alertState = {
    rules: { ...DEFAULT_RULES },
    cooldowns: new Map(),
    serviceHealth: new Map(),
    quotaHistory: new Map(),
  };

  function getBridge() {
    return window.Capacitor?.Plugins?.CompanionBridge || null;
  }

  function notify(msg) {
    if (typeof showToast === 'function') showToast(msg);
  }

  function loadRules() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
          alertState.rules = {
            alertsEnabled: Boolean(parsed.alertsEnabled),
            cpuTemp: Number.isFinite(Number(parsed.cpuTemp)) ? Number(parsed.cpuTemp) : DEFAULT_RULES.cpuTemp,
            gpuTemp: Number.isFinite(Number(parsed.gpuTemp)) ? Number(parsed.gpuTemp) : DEFAULT_RULES.gpuTemp,
            diskGb: Number.isFinite(Number(parsed.diskGb)) ? Number(parsed.diskGb) : DEFAULT_RULES.diskGb,
            quotaPct: Number.isFinite(Number(parsed.quotaPct)) ? Number(parsed.quotaPct) : DEFAULT_RULES.quotaPct,
            servicesDown: parsed.servicesDown !== false,
            quotaReset: parsed.quotaReset !== false,
          };
        }
      }
    } catch (e) {
      alertState.rules = { ...DEFAULT_RULES };
    }
    populateAlertForm();
  }

  function populateAlertForm() {
    const r = alertState.rules;
    const setCheck = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.checked = Boolean(v);
    };
    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.value = String(v);
    };
    setCheck('toggleAlertsEnabled', r.alertsEnabled);
    setVal('alertCpuTemp', r.cpuTemp);
    setVal('alertGpuTemp', r.gpuTemp);
    setVal('alertDiskGb', r.diskGb);
    setVal('alertQuotaPct', r.quotaPct);
    setCheck('alertServiceDown', r.servicesDown);
    setCheck('alertQuotaReset', r.quotaReset);
  }

  function readAlertForm() {
    const numOr = (id, fallback) => {
      const v = parseFloat(document.getElementById(id)?.value);
      return Number.isFinite(v) ? v : fallback;
    };
    return {
      alertsEnabled: Boolean(document.getElementById('toggleAlertsEnabled')?.checked),
      cpuTemp: numOr('alertCpuTemp', DEFAULT_RULES.cpuTemp),
      gpuTemp: numOr('alertGpuTemp', DEFAULT_RULES.gpuTemp),
      diskGb: numOr('alertDiskGb', DEFAULT_RULES.diskGb),
      quotaPct: numOr('alertQuotaPct', DEFAULT_RULES.quotaPct),
      servicesDown: Boolean(document.getElementById('alertServiceDown')?.checked),
      quotaReset: Boolean(document.getElementById('alertQuotaReset')?.checked),
    };
  }

  async function syncNativeConfig() {
    const bridge = getBridge();
    if (!bridge || typeof bridge.syncConfig !== 'function') return null;

    const host = (typeof state !== 'undefined' && state.serverHost)
      ? state.serverHost
      : (localStorage.getItem('dw_sync_host') || '');
    const token = (typeof state !== 'undefined' && state.apiToken)
      ? state.apiToken
      : (localStorage.getItem('dw_sync_token') || '');

    const r = alertState.rules;
    try {
      return await bridge.syncConfig({
        host,
        token,
        alertsEnabled: Boolean(r.alertsEnabled),
        cpuTemp: Number(r.cpuTemp),
        gpuTemp: Number(r.gpuTemp),
        diskGb: Number(r.diskGb),
        quotaPct: Number(r.quotaPct),
        servicesDown: Boolean(r.servicesDown),
        quotaReset: Boolean(r.quotaReset),
      });
    } catch (e) {
      return null;
    }
  }

  async function saveAlertRules() {
    alertState.rules = readAlertForm();
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(alertState.rules));
    } catch (e) {}
    await syncNativeConfig();
    notify('Alert rules saved');
  }

  async function requestNotificationPermission() {
    const bridge = getBridge();
    if (bridge && typeof bridge.requestNotifications === 'function') {
      try {
        const res = await bridge.requestNotifications();
        notify(res?.granted ? 'Notifications enabled' : 'Notifications permission denied');
        return;
      } catch (e) {
        notify('Could not request notification permission');
        return;
      }
    }
    if (typeof window.Notification !== 'undefined' && typeof window.Notification.requestPermission === 'function') {
      try {
        const perm = await window.Notification.requestPermission();
        notify(perm === 'granted' ? 'Notifications enabled' : 'Notifications not granted');
      } catch (e) {
        notify('Notifications unavailable');
      }
    } else {
      notify('Notifications are not supported in this browser');
    }
  }

  function fireForegroundAlert(key, title, body) {
    const now = Date.now();
    const prev = alertState.cooldowns.get(key) || 0;
    if (now - prev < COOLDOWN_MS) return;
    alertState.cooldowns.set(key, now);

    notify(`${title}: ${body}`);
    if (typeof window.Notification !== 'undefined' && window.Notification.permission === 'granted') {
      try {
        new window.Notification(title, { body });
      } catch (e) {}
    }
  }

  function checkForegroundAlerts(payload = {}) {
    const r = alertState.rules;
    if (!r.alertsEnabled) return;

    const hostTag = String(payload.hostId || 'local');

    if (payload.hardware && typeof payload.hardware === 'object') {
      const hw = payload.hardware;
      if (hw.cpu_temp != null && Number(hw.cpu_temp) >= r.cpuTemp) {
        fireForegroundAlert(`cpu_temp:${hostTag}`, 'High CPU Temp', `${Math.round(Number(hw.cpu_temp))}°C (threshold ${r.cpuTemp}°C)`);
      }
      if (hw.gpu_temp != null && Number(hw.gpu_temp) >= r.gpuTemp) {
        fireForegroundAlert(`gpu_temp:${hostTag}`, 'High GPU Temp', `${Math.round(Number(hw.gpu_temp))}°C (threshold ${r.gpuTemp}°C)`);
      }
      if (Array.isArray(hw.disks)) {
        for (const d of hw.disks) {
          if (d && d.free_gb != null && Number(d.free_gb) <= r.diskGb) {
            const mount = String(d.mount || 'Drive');
            fireForegroundAlert(`disk:${hostTag}:${mount}`, 'Low Disk Space', `${mount} has ${Math.round(Number(d.free_gb))} GB free`);
          }
        }
      }
    }

    if (r.servicesDown && Array.isArray(payload.services)) {
      for (const svc of payload.services) {
        if (!svc) continue;
        const svcId = String(svc.id || svc.name || '');
        if (!svcId) continue;
        const mapKey = `${hostTag}:${svcId}`;
        const prevHealthy = alertState.serviceHealth.get(mapKey);
        const isHealthy = Boolean(svc.healthy);
        alertState.serviceHealth.set(mapKey, isHealthy);
        if (prevHealthy === true && !isHealthy) {
          fireForegroundAlert(`svc_down:${mapKey}`, 'Service Down', `${svc.name || svcId} stopped`);
        }
      }
    }

    if (payload.usage && Array.isArray(payload.usage.rows)) {
      for (const row of payload.usage.rows) {
        if (!row || row.percent_used == null) continue;
        const pct = Number(row.percent_used);
        if (!Number.isFinite(pct)) continue;
        const qKey = String(row.star_key || `${row.provider_id || ''}:${row.model_id || ''}`);
        const label = row.display_name || row.model_id || 'AI Model';
        const prevPct = alertState.quotaHistory.get(qKey);
        alertState.quotaHistory.set(qKey, pct);

        if (pct >= r.quotaPct) {
          fireForegroundAlert(`quota_high:${qKey}`, 'AI Quota High', `${label} reached ${Math.round(pct)}%`);
        }
        if (r.quotaReset && prevPct != null && prevPct >= Math.max(50, r.quotaPct - 10) && pct <= 15) {
          fireForegroundAlert(`quota_reset:${qKey}`, 'AI Quota Reset', `${label} reset to ${Math.round(pct)}%`);
        }
      }
    }
  }

  async function handleLaunchNavigation() {
    const bridge = getBridge();
    if (!bridge || typeof bridge.launchTarget !== 'function') return;
    try {
      const target = await bridge.launchTarget();
      if (!target || (!target.screen && !target.subtab && !target.date)) return;
      if (typeof closeSettingsModal === 'function') closeSettingsModal();
      if (target.screen && typeof switchScreen === 'function') {
        switchScreen(target.screen);
      }
      if (target.subtab && typeof switchDesktopSubtab === 'function') {
        if (!target.screen || String(target.screen).toLowerCase() === 'desktop') {
          switchDesktopSubtab(target.subtab);
        }
      }
      if (target.date && window.CalendarView && typeof window.CalendarView.selectDate === 'function') {
        window.CalendarView.selectDate(target.date);
      }
    } catch (e) {}
  }

  function bindAlertEvents() {
    document.getElementById('btnSaveAlerts')?.addEventListener('click', saveAlertRules);
    document.getElementById('btnAlertsPerm')?.addEventListener('click', requestNotificationPermission);
  }

  window.CompanionAlerts = {
    syncNativeConfig,
    checkForegroundAlerts,
  };

  document.addEventListener('DOMContentLoaded', () => {
    loadRules();
    bindAlertEvents();
    syncNativeConfig();
    window.addEventListener('companionnavigate', handleLaunchNavigation);
    handleLaunchNavigation();
  });
})();
