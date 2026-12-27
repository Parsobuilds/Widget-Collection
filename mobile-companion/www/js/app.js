/**
 * Portable Desktop Widgets Mobile Companion (Web / PWA / Capacitor)
 * Zero hardcoded personal hostnames, IPs, model names, or local paths.
 */

const state = {
  activeScreen: 'Desktop',
  activeDesktopSubtab: 'hardware',
  activeTodoSubtab: 'tasks',
  activeUsageSubtab: 'all',
  activeMachine: 'local', // 'local' or remote host id
  serverHost: '',
  apiToken: '',
  pcName: 'Desktop',
  detectedLanUrl: '',
  detectedTailscaleUrl: '',
  remoteHosts: [],
  isConnected: false,
  pollTimer: null,
  pollInterval: 3000,
  blurIps: false,
  procs: [],
  containers: [],
  statsLog: [],
  logRecording: false,
  lastServicesFetch: 0,
  cpuHistory: {},
  gpuHistory: {},
  tasks: [],
  trailingNotes: [],
  editingTaskId: null,
  goals: [],
  todaysFocus: null,
  expandedGoalIds: {},
  openNoteSteps: {},
  usageRows: [],
  usageCredits: [],
  usageFavourites: [],
  usageSummaries: [],
  usageProviderFilter: 'all',
};

const SPARKLINE_MAX_POINTS = 30;

const PRESETS = {
  crisp: { blur_radius: 1.5, tint_opacity: 0.18, brightness: 0.98, saturation: 1.02 },
  subtle: { blur_radius: 3.5, tint_opacity: 0.28, brightness: 0.92, saturation: 0.95 },
  soft: { blur_radius: 7.0, tint_opacity: 0.36, brightness: 0.88, saturation: 0.92 },
  frost: { blur_radius: 14.0, tint_opacity: 0.44, brightness: 0.86, saturation: 0.90 },
  dark: { blur_radius: 6.0, tint_opacity: 0.68, brightness: 0.76, saturation: 0.85 },
};

document.addEventListener('DOMContentLoaded', () => {
  initIpBlur();
  bindCoreEvents();
  initConnection();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && state.isConnected) refreshCurrentView(true);
  });
});

function bindCoreEvents() {
  document.getElementById('btnHealServices')?.addEventListener('click', healServices);
  document.getElementById('btnToggleRec')?.addEventListener('click', toggleRecording);
  document.getElementById('btnLogSnapshot')?.addEventListener('click', logSnapshotNow);

  document.getElementById('btnClearDone')?.addEventListener('click', clearDoneTasks);
  document.getElementById('btnUndoTodo')?.addEventListener('click', undoTodo);
  document.getElementById('btnConvertNotes')?.addEventListener('click', convertTrailingNotes);

  document.getElementById('btnAddGoal')?.addEventListener('click', () => openGoalModal(null));
  document.getElementById('btnUndoGoals')?.addEventListener('click', undoGoals);
  document.getElementById('goalFormCancel')?.addEventListener('click', closeGoalModal);
  document.getElementById('goalFormSave')?.addEventListener('click', saveGoalFromModal);

  document.getElementById('btnUsageForceRefresh')?.addEventListener('click', () => fetchUsageData(false, true));

  const goalOverlay = document.getElementById('goalModal');
  if (goalOverlay) {
    goalOverlay.addEventListener('click', (e) => {
      if (e.target === goalOverlay) closeGoalModal();
    });
  }
  const settingsOverlay = document.getElementById('settingsModal');
  if (settingsOverlay) {
    settingsOverlay.addEventListener('click', (e) => {
      if (e.target === settingsOverlay) closeSettingsModal();
    });
  }
}

function authHeaders(extra = {}) {
  const headers = { ...extra };
  if (state.apiToken) headers.Authorization = `Bearer ${state.apiToken}`;
  return headers;
}

async function apiFetch(path, options = {}) {
  const opts = { ...options, headers: authHeaders(options.headers || {}) };
  return fetch(`${state.serverHost}${path}`, opts);
}

async function initConnection() {
  const savedHost = (localStorage.getItem('dw_sync_host') || '').trim();
  const savedToken = localStorage.getItem('dw_sync_token') || '';
  const savedInterval = localStorage.getItem('dw_poll_interval');

  state.apiToken = savedToken;
  if (savedInterval) {
    state.pollInterval = parseInt(savedInterval, 10) || 3000;
    const sel = document.getElementById('pollIntervalSelect');
    if (sel) sel.value = String(state.pollInterval);
  }

  // Browser served directly by sync_server.py -> connect automatically to origin
  if (window.location.protocol.startsWith('http') && window.location.hostname !== 'localhost') {
    state.serverHost = window.location.origin;
  } else if (savedHost) {
    state.serverHost = savedHost;
  } else if (window.location.protocol.startsWith('http') && window.location.port) {
    state.serverHost = window.location.origin;
  } else {
    state.serverHost = '';
    if (window.Capacitor?.Plugins?.Agenda) switchScreen('Calendar');
    openSettingsModal();
  }

  await checkConnection();
  startPolling();
}

async function checkConnection() {
  if (!state.serverHost) {
    setConnectionStatus(false, 'Setup needed');
    showSyncBanner('Enter your PC sync server URL in Settings to connect.');
    return;
  }
  updateConnBadge('detecting', 'Connecting...');
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 3000);
    const res = await apiFetch('/api/status', { signal: controller.signal });
    clearTimeout(timer);
    if (res.status === 401) {
      setConnectionStatus(false, 'Token required');
      showSyncBanner('Server requires an API token — tap settings to enter it.');
      return;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    state.pcName = data.pc_name || 'Desktop';
    state.remoteHosts = Array.isArray(data.remote_hosts) ? data.remote_hosts : [];
    const port = data.port || 8888;
    state.detectedLanUrl = data.lan_ip ? `http://${data.lan_ip}:${port}` : '';
    state.detectedTailscaleUrl = data.tailscale_ip ? `http://${data.tailscale_ip}:${port}` : '';
    renderMachineTabBar();
    renderQuickHosts();
    setConnectionStatus(true);
    refreshCurrentView();
  } catch (e) {
    setConnectionStatus(false, 'Offline');
    showSyncBanner(`Cannot reach sync server at ${state.serverHost}`);
  }
}

function setConnectionStatus(online, msg) {
  state.isConnected = online;
  const badge = document.getElementById('connBadge');
  const dot = badge ? badge.querySelector('.status-dot') : null;
  const text = document.getElementById('connText');
  if (online) {
    if (dot) dot.className = 'status-dot online';
    if (text) text.textContent = state.pcName;
    hideSyncBanner();
  } else {
    if (dot) dot.className = 'status-dot offline';
    if (text) text.textContent = msg || 'Offline';
  }
}

function updateConnBadge(status, text) {
  const badge = document.getElementById('connBadge');
  const dot = badge ? badge.querySelector('.status-dot') : null;
  const txt = document.getElementById('connText');
  if (dot) dot.className = `status-dot ${status === 'detecting' ? '' : status}`;
  if (txt) txt.textContent = text;
}

function showSyncBanner(msg) {
  const b = document.getElementById('syncBanner');
  const t = document.getElementById('syncBannerText');
  if (t) t.textContent = msg;
  if (b) b.style.display = 'flex';
}

function hideSyncBanner() {
  const b = document.getElementById('syncBanner');
  if (b) b.style.display = 'none';
}

function startPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(() => {
    if (!document.hidden && state.serverHost) refreshCurrentView(true);
  }, state.pollInterval);
}

function manualRefresh() {
  if (state.activeScreen === 'Calendar') {
    if (typeof loadCalendar === 'function') return loadCalendar();
    return;
  }
  if (state.activeScreen === 'Desktop' && state.activeDesktopSubtab === 'LocalAI') {
    if (typeof window.LocalModels?.refresh === 'function') return window.LocalModels.refresh(true);
  }
  refreshCurrentView(false);
}

function switchScreen(name) {
  if (!name) return;
  const screens = ['Desktop', 'Todo', 'Calendar', 'Usage', 'Controls'];
  const normalized = screens.find((s) => s.toLowerCase() === String(name).toLowerCase()) || name;
  state.activeScreen = normalized;

  document.querySelectorAll('.app-nav .nav-item').forEach((btn, idx) => {
    btn.classList.toggle('active', screens[idx] === normalized);
  });
  document.querySelectorAll('.screen-view').forEach((el) => el.classList.remove('active'));
  const view = document.getElementById(`screen${normalized}`);
  if (view) view.classList.add('active');

  if (normalized !== 'Desktop' || state.activeDesktopSubtab !== 'LocalAI') {
    window.LocalModels?.stopPolling?.();
  }

  if (normalized === 'Calendar') {
    if (typeof loadCalendar === 'function') loadCalendar();
  } else {
    refreshCurrentView(false);
  }
}

function normalizeDesktopSubtab(subtab) {
  const raw = String(subtab || 'hardware').trim().toLowerCase();
  if (raw === 'localai' || raw === 'local_ai' || raw === 'local-ai') return 'LocalAI';
  if (raw === 'processes' || raw === 'procs') return 'processes';
  if (raw === 'history' || raw === 'logs') return 'history';
  return 'hardware';
}

function switchDesktopSubtab(subtab) {
  const norm = normalizeDesktopSubtab(subtab);
  state.activeDesktopSubtab = norm;

  document.querySelectorAll('#screenDesktop .sub-tab').forEach((btn) => {
    const key = normalizeDesktopSubtab(btn.dataset.subtab);
    btn.classList.toggle('active', key === norm);
  });

  document.getElementById('paneHardware')?.classList.toggle('active', norm === 'hardware');
  document.getElementById('paneProcesses')?.classList.toggle('active', norm === 'processes');
  document.getElementById('paneHistory')?.classList.toggle('active', norm === 'history');
  document.getElementById('paneLocalAI')?.classList.toggle('active', norm === 'LocalAI');

  if (norm === 'LocalAI') {
    window.LocalModels?.startPolling?.();
    window.LocalModels?.refresh?.(false);
  } else {
    window.LocalModels?.stopPolling?.();
    refreshDesktopScreen(false);
  }
}

function switchTodoSubtab(subtab) {
  const norm = String(subtab || 'tasks').toLowerCase() === 'goals' ? 'goals' : 'tasks';
  state.activeTodoSubtab = norm;

  document.querySelectorAll('#screenTodo .sub-tab').forEach((btn) => {
    btn.classList.toggle('active', String(btn.dataset.subtab || '').toLowerCase() === norm);
  });
  document.getElementById('paneTasks')?.classList.toggle('active', norm === 'tasks');
  document.getElementById('paneGoals')?.classList.toggle('active', norm === 'goals');

  if (norm === 'tasks') fetchTodoTasks();
  else fetchGoals();
}

function switchUsageSubtab(subtab) {
  const raw = String(subtab || 'all').toLowerCase();
  let norm = 'all';
  if (raw === 'credits' || raw === 'usagecredits') norm = 'credits';
  else if (raw === 'favs' || raw === 'usagefavs' || raw === 'favourites') norm = 'favs';
  state.activeUsageSubtab = norm;

  const map = { all: 'UsageAll', credits: 'UsageCredits', favs: 'UsageFavs' };
  const targetAttr = map[norm];
  document.querySelectorAll('#screenUsage .sub-tab').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.subtab === targetAttr);
  });
  document.getElementById('paneUsageAll')?.classList.toggle('active', norm === 'all');
  document.getElementById('paneUsageCredits')?.classList.toggle('active', norm === 'credits');
  document.getElementById('paneUsageFavs')?.classList.toggle('active', norm === 'favs');
}

function refreshCurrentView(isSilent = false) {
  if (state.activeScreen === 'Desktop') {
    if (state.activeDesktopSubtab === 'LocalAI') {
      if (!isSilent) window.LocalModels?.refresh?.(false);
    } else {
      refreshDesktopScreen(isSilent);
    }
  } else if (state.activeScreen === 'Todo') {
    if (state.activeTodoSubtab === 'tasks') fetchTodoTasks(isSilent);
    else fetchGoals(isSilent);
  } else if (state.activeScreen === 'Usage') {
    fetchUsageData(isSilent, false);
  } else if (state.activeScreen === 'Controls') {
    if (!isSilent) {
      if (typeof refreshControlsScreen === 'function') refreshControlsScreen();
      else fetchWidgetBackground();
    }
  }
}

// ---------------------------------------------------------------------------
// Multi-Machine Switcher & Desktop Monitor
// ---------------------------------------------------------------------------

function renderMachineTabBar() {
  const bar = document.getElementById('machineTabBar');
  if (!bar) return;
  if (!state.remoteHosts.length) {
    bar.style.display = 'none';
    state.activeMachine = 'local';
    return;
  }
  bar.style.display = 'flex';
  const tabs = [
    { id: 'local', name: state.pcName },
    ...state.remoteHosts,
  ];
  bar.innerHTML = tabs.map((t) => `
    <button class="machine-tab ${state.activeMachine === t.id ? 'active' : ''}" onclick="switchMachine('${escapeHtml(t.id)}')">
      <span class="machine-dot ok"></span>
      <span>${escapeHtml(t.name)}</span>
    </button>
  `).join('');
}

function switchMachine(hostId) {
  state.activeMachine = hostId || 'local';
  renderMachineTabBar();
  refreshDesktopScreen(false);
}

async function refreshDesktopScreen(isSilent = false) {
  const machine = state.activeMachine || 'local';
  const path = machine === 'local'
    ? '/api/desktop-monitor'
    : `/api/remote-monitor/${encodeURIComponent(machine)}`;
  try {
    const res = await apiFetch(path);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if ((state.activeMachine || 'local') !== machine) return;
    setConnectionStatus(true);
    renderHardware(data, machine);
    state.containers = Array.isArray(data.containers) ? data.containers : [];
    renderContainers();
    state.procs = Array.isArray(data.processes) ? data.processes : [];
    renderProcesses();
    state.statsLog = Array.isArray(data.stats_log) ? data.stats_log : [];
    if (typeof data.log_recording === 'boolean') {
      state.logRecording = data.log_recording;
      updateRecordingButton();
    }
    renderStatsLog();

    if (typeof window.CompanionAlerts?.checkForegroundAlerts === 'function') {
      window.CompanionAlerts.checkForegroundAlerts({ hardware: data, hostId: machine });
    }

    const now = Date.now();
    if (!isSilent || (now - state.lastServicesFetch) > 9000) {
      fetchServices();
    }
  } catch (e) {
    if (!isSilent) setConnectionStatus(false);
  }
}

function pushSparklineSample(bucket, machineKey, value) {
  if (value == null || !Number.isFinite(Number(value))) return bucket[machineKey] || [];
  if (!Array.isArray(bucket[machineKey])) bucket[machineKey] = [];
  const arr = bucket[machineKey];
  arr.push(Math.max(0, Math.min(100, Number(value))));
  if (arr.length > SPARKLINE_MAX_POINTS) arr.splice(0, arr.length - SPARKLINE_MAX_POINTS);
  return arr;
}

function buildSparklineSvg(samples, strokeColor) {
  if (!Array.isArray(samples) || samples.length < 2) return '';
  const width = 120;
  const height = 24;
  const pad = 2;
  const usableH = height - pad * 2;
  const stepX = width / Math.max(1, samples.length - 1);
  const pts = samples.map((val, idx) => {
    const x = (idx * stepX).toFixed(1);
    const y = (height - pad - (Math.max(0, Math.min(100, val)) / 100) * usableH).toFixed(1);
    return `${x},${y}`;
  });
  const areaPts = `0,${height} ${pts.join(' ')} ${width},${height}`;
  const color = strokeColor || '#E0662B';
  return `
    <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true">
      <polygon points="${areaPts}" fill="${color}" fill-opacity="0.16"></polygon>
      <polyline points="${pts.join(' ')}" fill="none" stroke="${color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"></polyline>
    </svg>
  `;
}

function renderDiskIo(data) {
  const ioEl = document.getElementById('diskIoList');
  if (!ioEl) return;
  if (data.show_disk_io === false) {
    ioEl.innerHTML = '';
    return;
  }
  const raw = data.disk_io;
  let entries = [];
  if (Array.isArray(raw)) {
    entries = raw;
  } else if (raw && typeof raw === 'object') {
    entries = Object.entries(raw).map(([drive, vals]) => ({ drive, ...(vals || {}) }));
  }
  if (!entries.length) {
    ioEl.innerHTML = '';
    return;
  }
  const fmtRate = (mbVal, kbVal) => {
    if (mbVal != null && Number.isFinite(Number(mbVal))) {
      const n = Number(mbVal);
      return n >= 1 ? `${n.toFixed(1)} MB/s` : `${Math.round(n * 1024)} KB/s`;
    }
    if (kbVal != null && Number.isFinite(Number(kbVal))) {
      const k = Number(kbVal);
      return k >= 1024 ? `${(k / 1024).toFixed(1)} MB/s` : `${Math.round(k)} KB/s`;
    }
    return '0 KB/s';
  };
  ioEl.innerHTML = entries.map((d) => {
    const label = d.mount || d.drive || d.name || 'Disk';
    const rText = fmtRate(d.read_mb_s ?? d.read_mbs, d.read_kb_s ?? d.read_kbps);
    const wText = fmtRate(d.write_mb_s ?? d.write_mbs, d.write_kb_s ?? d.write_kbps);
    return `
      <div class="disk-io-row">
        <span class="disk-mount">${escapeHtml(label)}</span>
        <span>
          <span class="disk-io-read">R ${escapeHtml(rText)}</span>
          &nbsp;&middot;&nbsp;
          <span class="disk-io-write">W ${escapeHtml(wText)}</span>
        </span>
      </div>
    `;
  }).join('');
}

function renderHardware(data, machineKey = 'local') {
  const cpuValNum = data.cpu_load != null ? Number(data.cpu_load) : 0;
  const cpuPct = data.cpu_load != null ? (cpuValNum < 10 ? cpuValNum.toFixed(1) : Math.round(cpuValNum)) : 0;
  const cpuPctEl = document.getElementById('cpuPct');
  if (cpuPctEl) cpuPctEl.textContent = `${cpuPct}%`;
  const cpuBar = document.getElementById('cpuBar');
  if (cpuBar) {
    cpuBar.style.width = `${Math.min(100, Math.max(0, cpuValNum))}%`;
    cpuBar.className = `progress-bar-fill ${cpuValNum > 85 ? 'red' : cpuValNum > 65 ? 'amber' : 'rust'}`;
  }
  const cpuSparkEl = document.getElementById('cpuSparkline');
  if (cpuSparkEl) {
    const samples = pushSparklineSample(state.cpuHistory, machineKey, data.cpu_load);
    cpuSparkEl.innerHTML = buildSparklineSvg(samples, '#E0662B');
  }

  const cpuTempEl = document.getElementById('cpuTemp');
  if (cpuTempEl) cpuTempEl.textContent = data.cpu_temp != null ? `${Math.round(data.cpu_temp)}°C` : '--°C';
  const cpuName = (data.cpu_name || 'Processor').trim()
    .replace(/\s+\d+-Core Processor$/i, '')
    .replace(/\s+(Six|Eight|Twelve|Sixteen)-Core Processor$/i, '')
    .replace(/\s+Processor$/i, '')
    .trim();
  const cpuNameEl = document.getElementById('cpuName');
  if (cpuNameEl) cpuNameEl.textContent = cpuName;

  const gpuLoad = data.gpu_load != null ? Math.round(Number(data.gpu_load)) : null;
  const gpuPctEl = document.getElementById('gpuPct');
  if (gpuPctEl) gpuPctEl.textContent = gpuLoad != null ? `${gpuLoad}%` : '--%';
  const gpuBar = document.getElementById('gpuBar');
  if (gpuBar) {
    gpuBar.style.width = `${gpuLoad != null ? Math.min(100, Math.max(0, gpuLoad)) : 0}%`;
    gpuBar.className = `progress-bar-fill ${gpuLoad > 85 ? 'red' : gpuLoad > 65 ? 'amber' : 'rust'}`;
  }
  const gpuSparkEl = document.getElementById('gpuSparkline');
  if (gpuSparkEl) {
    const samples = pushSparklineSample(state.gpuHistory, machineKey, data.gpu_load);
    gpuSparkEl.innerHTML = buildSparklineSvg(samples, '#F59A63');
  }

  const gpuTempEl = document.getElementById('gpuTemp');
  if (gpuTempEl) gpuTempEl.textContent = data.gpu_temp != null ? `${Math.round(data.gpu_temp)}°C` : '--°C';
  const gpuNameEl = document.getElementById('gpuName');
  if (gpuNameEl) gpuNameEl.textContent = data.gpu_name || 'GPU';
  const gpuVramEl = document.getElementById('gpuVram');
  if (gpuVramEl) {
    gpuVramEl.textContent = (data.vram_used != null && data.vram_total != null)
      ? `VRAM ${data.vram_used} / ${data.vram_total} GB (${data.vram_pct || 0}%)`
      : 'VRAM --';
  }

  const ramPct = data.ram_pct != null ? Math.round(Number(data.ram_pct)) : 0;
  const ramPctEl = document.getElementById('ramPct');
  if (ramPctEl) ramPctEl.textContent = `${ramPct}%`;
  const ramBar = document.getElementById('ramBar');
  if (ramBar) {
    ramBar.style.width = `${Math.min(100, ramPct)}%`;
    ramBar.className = `progress-bar-fill ${ramPct > 85 ? 'red' : ramPct > 70 ? 'amber' : 'green'}`;
  }
  const ramDetailEl = document.getElementById('ramDetail');
  if (ramDetailEl) ramDetailEl.textContent = `${(Number(data.ram_used) || 0).toFixed(1)} / ${(Number(data.ram_total) || 0).toFixed(1)} GB`;
  const ramSubEl = document.getElementById('ramSub');
  if (ramSubEl) ramSubEl.textContent = data.ram_type || 'System Physical Memory';

  const disksEl = document.getElementById('disksList');
  if (disksEl && Array.isArray(data.disks)) {
    disksEl.innerHTML = data.disks.map((d) => {
      const usedPct = Math.round(d.used_pct || 0);
      const barClass = usedPct > 85 ? 'red' : usedPct > 70 ? 'amber' : 'rust';
      const mountLabel = String(d.mount || '').startsWith('/') ? escapeHtml(d.mount) : `Drive ${escapeHtml(d.mount)}`;
      const mt = (d.media_type || '').trim();
      const pill = mt ? `<span class="disk-type-pill ${mt.toUpperCase().includes('HDD') ? 'hdd' : 'ssd'}">${escapeHtml(mt)}</span>` : '';
      return `
        <div class="disk-row">
          <div class="disk-info-line">
            <span class="disk-mount">${mountLabel}${pill}</span>
            <span class="disk-stats">${Math.round(d.free_gb || 0)} GB free of ${Math.round(d.total_gb || 0)} GB (${usedPct}%)</span>
          </div>
          <div class="progress-bar-bg">
            <div class="progress-bar-fill ${barClass}" style="width: ${usedPct}%"></div>
          </div>
        </div>
      `;
    }).join('') || '<div class="empty-state">No drives detected</div>';
  }

  renderDiskIo(data);

  const hostName = data.host || state.pcName;
  const hostValEl = document.getElementById('hostVal');
  if (hostValEl) hostValEl.textContent = hostName;
  const badge = document.getElementById('pcStatusBadge');
  if (badge) {
    badge.textContent = hostName;
    badge.className = 'badge ' + (data.online === false ? 'warn' : 'online');
  }
  const uptimeRow = document.getElementById('uptimeRow');
  if (uptimeRow) {
    uptimeRow.style.display = data.uptime ? 'flex' : 'none';
    const upVal = document.getElementById('uptimeVal');
    if (data.uptime && upVal) upVal.textContent = data.uptime;
  }
  const lanEl = document.getElementById('lanIpVal');
  if (lanEl) lanEl.textContent = data.lan_ip || '--';
  const tsRow = document.getElementById('tailscaleRow');
  if (tsRow) {
    tsRow.style.display = data.tailscale_ip ? 'flex' : 'none';
    const tsVal = document.getElementById('tailscaleIpVal');
    if (data.tailscale_ip && tsVal) tsVal.textContent = data.tailscale_ip;
  }
  applyIpBlur(state.blurIps);
}

function resolveServiceIdentifier(svc) {
  if (svc.unit) return String(svc.unit);
  const rawId = String(svc.id || svc.name || '');
  if (rawId.startsWith('remote:')) {
    const parts = rawId.split(':');
    if (parts.length >= 3) return parts.slice(2).join(':');
  }
  return rawId;
}

async function fetchServices() {
  state.lastServicesFetch = Date.now();
  try {
    const res = await apiFetch('/api/services');
    if (!res.ok) return;
    const data = await res.json();
    const hostId = state.activeMachine || 'local';
    const isLocal = hostId === 'local';
    const items = isLocal
      ? (data.services || [])
      : ((data.remotes && data.remotes[hostId] && data.remotes[hostId].services) || []);
    const healthy = items.filter((i) => i.healthy).length;
    const badge = document.getElementById('servicesSummaryBadge');
    if (badge) {
      badge.textContent = `${healthy}/${items.length}`;
      badge.className = 'badge ' + (healthy < items.length ? 'warn' : 'online');
    }
    const listEl = document.getElementById('servicesList');
    if (listEl) {
      listEl.innerHTML = items.map((svc) => {
        const svcKey = resolveServiceIdentifier(svc);
        const canRestart = Boolean(svc.restartable || svc.can_restart);
        const restartBtn = canRestart
          ? `<button class="service-restart-btn" type="button" title="Restart ${escapeHtml(svc.name)}" data-host="${escapeHtml(hostId)}" data-service="${escapeHtml(svcKey)}" onclick="restartServiceFromBtn(this)">&#8635;</button>`
          : '';
        return `
          <div class="service-row">
            <div class="service-left">
              <span class="service-dot ${svc.healthy ? 'ok' : 'down'}"></span>
              <span class="service-name">${escapeHtml(svc.name)}</span>
            </div>
            <div class="service-right">
              <span class="service-pill ${svc.healthy ? 'ok' : 'down'}">${escapeHtml(svc.status_label || '')}</span>
              ${restartBtn}
            </div>
          </div>
        `;
      }).join('') || '<div class="empty-state">No services configured</div>';
    }
    if (typeof window.CompanionAlerts?.checkForegroundAlerts === 'function') {
      window.CompanionAlerts.checkForegroundAlerts({ services: items, hostId });
    }
  } catch (e) {}
}

async function restartServiceFromBtn(btn) {
  if (!btn) return;
  const hostId = btn.dataset.host || 'local';
  const service = btn.dataset.service || '';
  if (!service) return;
  btn.disabled = true;
  btn.classList.add('spinning');
  try {
    const res = await apiFetch('/api/services/restart', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ host_id: hostId, service }),
    });
    const d = await res.json().catch(() => ({}));
    if (res.ok && d.success !== false) {
      showToast(`Restarted ${service}`);
    } else if (res.status === 403) {
      showToast(d.error || 'Configure API token in Settings to restart services');
    } else {
      showToast(d.error || `Failed to restart ${service}`);
    }
    await fetchServices();
  } catch (e) {
    showToast(`Restart failed for ${service}`);
  } finally {
    btn.disabled = false;
    btn.classList.remove('spinning');
  }
}

async function healServices() {
  const btn = document.getElementById('btnHealServices');
  const hostId = state.activeMachine || 'local';
  if (btn) btn.disabled = true;
  try {
    const res = await apiFetch('/api/services/heal', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ host_id: hostId }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(d.error || (res.status === 403 ? 'API token required to heal services' : 'Heal failed'));
      return;
    }
    const healed = Array.isArray(d.healed) ? d.healed.length : 0;
    const failed = Array.isArray(d.failed) ? d.failed.length : 0;
    if (healed === 0 && failed === 0) {
      showToast('All services are already healthy');
    } else if (failed > 0) {
      showToast(`Healed ${healed}, failed ${failed}`);
    } else {
      showToast(`Healed ${healed} service${healed === 1 ? '' : 's'}`);
    }
    await fetchServices();
  } catch (e) {
    showToast('Failed to heal services');
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderContainers() {
  const card = document.getElementById('containersCard');
  const listEl = document.getElementById('containersList');
  const badge = document.getElementById('containersCountBadge');
  if (!card || !listEl) return;
  if ((state.activeMachine || 'local') === 'local' || !state.containers.length) {
    card.style.display = 'none';
    return;
  }
  card.style.display = 'block';
  if (badge) badge.textContent = `${state.containers.length} Running`;
  listEl.innerHTML = state.containers.map((c) => `
    <div class="container-row">
      <div class="service-left">
        <span class="service-dot ok"></span>
        <div class="container-text">
          <span class="service-name">${escapeHtml(c.name)}</span>
          <span class="container-meta">${escapeHtml(c.id || '')} • ${c.procs || 0} procs • up ${escapeHtml(c.uptime || '--')}</span>
        </div>
      </div>
      <span class="service-pill ok">${c.rss_mb || 0} MB</span>
    </div>
  `).join('');
}

function renderProcesses() {
  const container = document.getElementById('procsList');
  if (!container) return;
  const query = (document.getElementById('procSearchInput')?.value || '').toLowerCase().trim();
  const filtered = state.procs.filter((p) => !query || String(p.name || '').toLowerCase().includes(query));
  if (!filtered.length) {
    container.innerHTML = '<div class="empty-state">No matching processes</div>';
    return;
  }
  const allowKill = (state.activeMachine || 'local') === 'local';
  container.innerHTML = filtered.map((p) => `
    <div class="proc-card">
      <div class="proc-info">
        <span class="proc-name">${escapeHtml(p.name)}</span>
        <span class="proc-meta">${p.count} instances • ${p.rss_mb} MB RAM</span>
      </div>
      ${allowKill ? `<button class="kill-btn" data-proc="${escapeHtml(p.name)}" onclick="killProcess(this.dataset.proc)">End</button>` : ''}
    </div>
  `).join('');
}

async function killProcess(name) {
  if (!name || !confirm(`End process "${name}"?`)) return;
  try {
    const res = await apiFetch('/api/desktop-monitor/kill-process', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    const d = await res.json();
    showToast(d.success ? `Ended ${d.killed_count} instance(s)` : (d.error || 'Failed'));
    refreshDesktopScreen(false);
  } catch (e) {
    showToast('Failed to end process');
  }
}

function updateRecordingButton() {
  const btn = document.getElementById('btnToggleRec');
  if (!btn) return;
  btn.classList.toggle('active', !!state.logRecording);
  btn.setAttribute('aria-pressed', state.logRecording ? 'true' : 'false');
}

async function toggleRecording() {
  const next = !state.logRecording;
  try {
    const res = await apiFetch('/api/desktop-monitor/recording', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: next }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(d.error || 'Failed to update recording');
      return;
    }
    state.logRecording = typeof d.log_recording === 'boolean' ? d.log_recording : next;
    updateRecordingButton();
    showToast(state.logRecording ? 'History recording enabled' : 'History recording paused');
  } catch (e) {
    showToast('Failed to toggle recording');
  }
}

async function logSnapshotNow() {
  try {
    const res = await apiFetch('/api/desktop-monitor/snapshot', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(d.error || 'Snapshot failed');
      return;
    }
    showToast('Snapshot logged');
    refreshDesktopScreen(false);
  } catch (e) {
    showToast('Failed to log snapshot');
  }
}

function renderStatsLog() {
  const wrapper = document.getElementById('historyTableWrapper');
  if (!wrapper) return;
  if (!state.statsLog.length) {
    wrapper.innerHTML = '<div class="empty-state">No recorded history yet</div>';
    return;
  }
  const rows = [...state.statsLog].reverse().slice(0, 30);
  const fmtVal = (v, suffix) => (v != null && v !== '' ? `${escapeHtml(v)}${suffix}` : `--${suffix}`);
  wrapper.innerHTML = `
    <table class="history-table">
      <thead>
        <tr>
          <th>Time</th>
          <th>CPU %</th>
          <th>CPU °C</th>
          <th>GPU %</th>
          <th>GPU °C</th>
          <th>RAM %</th>
        </tr>
      </thead>
      <tbody>
        ${rows.map((r) => `<tr>
          <td>${escapeHtml(r.timestamp || r.time || '--')}</td>
          <td>${fmtVal(r.cpu_load ?? r.cpu_pct, '%')}</td>
          <td>${fmtVal(r.cpu_temp, '°C')}</td>
          <td>${fmtVal(r.gpu_load, '%')}</td>
          <td>${fmtVal(r.gpu_temp, '°C')}</td>
          <td>${fmtVal(r.ram_pct, '%')}</td>
        </tr>`).join('')}
      </tbody>
    </table>
  `;
}

// ---------------------------------------------------------------------------
// To-Do Tasks (Full Parity)
// ---------------------------------------------------------------------------

async function fetchTodoTasks() {
  try {
    const res = await apiFetch('/api/todo');
    if (!res.ok) return;
    const data = await res.json();
    state.tasks = Array.isArray(data.tasks) ? data.tasks : [];
    state.trailingNotes = Array.isArray(data.trailing_notes)
      ? data.trailing_notes.filter((ln) => String(ln || '').trim())
      : [];
    const badge = document.getElementById('tasksCountBadge');
    if (badge) badge.textContent = String(data.open_count ?? state.tasks.length);
    renderTasksList();
    renderTrailingNotes();
  } catch (e) {}
}

function renderTasksList() {
  const listEl = document.getElementById('tasksList');
  if (!listEl) return;
  if (!state.tasks.length) {
    listEl.innerHTML = '<div class="empty-state">No tasks yet</div>';
    return;
  }
  listEl.innerHTML = state.tasks.map((t, idx) => {
    const isEditing = state.editingTaskId === t.id;
    const isFirst = idx === 0;
    const isLast = idx === state.tasks.length - 1;
    if (isEditing) {
      return `
        <div class="todo-item">
          <input type="text" class="modal-input" id="editTaskInput_${t.id}" value="${escapeHtml(t.text)}" onkeydown="if(event.key==='Enter') commitEditTask(${t.id}); if(event.key==='Escape') cancelEditTask();">
          <div class="task-actions">
            <button class="toolbar-chip-btn" type="button" onclick="commitEditTask(${t.id})">Save</button>
            <button class="toolbar-chip-btn" type="button" onclick="cancelEditTask()">Cancel</button>
          </div>
        </div>
      `;
    }
    return `
      <div class="todo-item ${t.done ? 'done' : ''}">
        <label class="todo-check-label">
          <input type="checkbox" ${t.done ? 'checked' : ''} onchange="toggleTask(${t.id})">
          <span class="todo-text">${escapeHtml(t.text)}</span>
        </label>
        <div class="task-actions">
          <button class="task-action-btn" type="button" title="Move up" ${isFirst ? 'disabled' : ''} onclick="reorderTask(${t.id}, ${idx})">&#9650;</button>
          <button class="task-action-btn" type="button" title="Move down" ${isLast ? 'disabled' : ''} onclick="reorderTask(${t.id}, ${idx + 2})">&#9660;</button>
          <button class="task-action-btn" type="button" title="Edit task" onclick="startEditTask(${t.id})">&#9998;</button>
          <button class="task-action-btn" type="button" title="Schedule on Calendar" data-title="${escapeHtml(t.text)}" onclick="scheduleTaskToCalendar(this.dataset.title)">&#128197;</button>
          <button class="todo-del-btn" type="button" title="Delete task" onclick="deleteTask(${t.id})">&#10005;</button>
        </div>
      </div>
    `;
  }).join('');
}

function renderTrailingNotes() {
  const box = document.getElementById('trailingNotesBox');
  if (!box) return;
  if (!state.trailingNotes.length) {
    box.style.display = 'none';
    box.innerHTML = '';
    return;
  }
  box.style.display = 'block';
  box.innerHTML = `
    <div class="card-title-row">
      <span class="card-title">Trailing Notes</span>
      <span class="badge rust">${state.trailingNotes.length}</span>
    </div>
    ${state.trailingNotes.map((line) => `<div class="goal-field">${escapeHtml(line)}</div>`).join('')}
  `;
}

function startEditTask(id) {
  state.editingTaskId = id;
  renderTasksList();
  const inp = document.getElementById(`editTaskInput_${id}`);
  if (inp) {
    inp.focus();
    inp.select();
  }
}

function cancelEditTask() {
  state.editingTaskId = null;
  renderTasksList();
}

async function commitEditTask(id) {
  const inp = document.getElementById(`editTaskInput_${id}`);
  const text = (inp?.value || '').trim();
  if (!text) {
    showToast('Task text cannot be empty');
    return;
  }
  state.editingTaskId = null;
  try {
    const res = await apiFetch('/api/todo/edit', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, text }),
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      showToast(d.error || 'Failed to update task');
    }
    fetchTodoTasks();
  } catch (e) {
    showToast('Failed to update task');
  }
}

async function reorderTask(id, toPosition) {
  if (toPosition < 1 || toPosition > state.tasks.length) return;
  try {
    await apiFetch('/api/todo/reorder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, to_position: toPosition }),
    });
    fetchTodoTasks();
  } catch (e) {
    showToast('Failed to reorder task');
  }
}

function scheduleTaskToCalendar(title) {
  if (typeof window.openScheduleEvent === 'function') {
    window.openScheduleEvent({ title: title || '', description: '' });
  } else {
    showToast('Calendar view unavailable');
  }
}

async function addTask() {
  const input = document.getElementById('newTaskInput');
  const text = (input?.value || '').trim();
  if (!text) return;
  input.value = '';
  try {
    await apiFetch('/api/todo/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    });
    fetchTodoTasks();
  } catch (e) {
    showToast('Failed to add task');
  }
}

async function toggleTask(id) {
  try {
    await apiFetch('/api/todo/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }),
    });
    fetchTodoTasks();
  } catch (e) {}
}

async function deleteTask(id) {
  try {
    await apiFetch('/api/todo/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }),
    });
    fetchTodoTasks();
  } catch (e) {}
}

async function clearDoneTasks() {
  try {
    const res = await apiFetch('/api/todo/clear-done', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const d = await res.json().catch(() => ({}));
    showToast(d.cleared_count ? `Cleared ${d.cleared_count} completed task(s)` : 'No completed tasks to clear');
    fetchTodoTasks();
  } catch (e) {
    showToast('Failed to clear completed tasks');
  }
}

async function undoTodo() {
  try {
    const res = await apiFetch('/api/todo/undo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const d = await res.json().catch(() => ({}));
    showToast(res.ok ? 'Undid last To-Do change' : (d.error || 'Nothing to undo'));
    fetchTodoTasks();
  } catch (e) {
    showToast('Undo failed');
  }
}

async function convertTrailingNotes() {
  try {
    const res = await apiFetch('/api/todo/convert-notes', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const d = await res.json().catch(() => ({}));
    showToast(d.converted_count ? `Converted ${d.converted_count} note(s) to tasks` : 'No trailing notes to convert');
    fetchTodoTasks();
  } catch (e) {
    showToast('Failed to convert notes');
  }
}

// ---------------------------------------------------------------------------
// SMART Goals (Full Parity)
// ---------------------------------------------------------------------------

function priorityNumberToLabel(p) {
  const n = Number(p);
  if (n <= 2) return 'high';
  if (n >= 4) return 'low';
  return 'medium';
}

async function fetchGoals() {
  try {
    const res = await apiFetch('/api/goals');
    if (!res.ok) return;
    const data = await res.json();
    state.goals = Array.isArray(data.goals) ? data.goals : [];
    state.todaysFocus = data.todays_focus || null;
    const badge = document.getElementById('goalsCountBadge');
    if (badge) badge.textContent = String(state.goals.length);
    renderTodaysFocus();
    renderGoalsList();
  } catch (e) {}
}

function renderTodaysFocus() {
  const card = document.getElementById('todaysFocusCard');
  if (!card) return;
  const f = state.todaysFocus;
  if (!f || !f.goal_id) {
    card.style.display = 'none';
    card.innerHTML = '';
    return;
  }
  card.style.display = 'block';
  card.innerHTML = `
    <div class="card-title-row">
      <span class="card-title">Today's Focus</span>
      ${f.stuck ? '<span class="badge warn">Stuck</span>' : '<span class="badge rust">Next Step</span>'}
    </div>
    <div class="goal-title" style="margin-bottom:4px;">${escapeHtml(f.goal_title || '')}</div>
    <div class="card-desc" style="margin-bottom:10px;">${escapeHtml(f.step_text || '')}</div>
    <div class="inline-toolbar" style="margin-bottom:0;">
      <button class="rust-pill-btn" type="button" data-goal-id="${escapeHtml(f.goal_id)}" data-step="${Number(f.step_number)}" onclick="toggleGoalStep(this.dataset.goalId, Number(this.dataset.step))">Mark Done</button>
      <button class="toolbar-chip-btn" type="button" data-title="${escapeHtml(f.step_text || f.goal_title || '')}" data-desc="${escapeHtml(f.goal_title || '')}" onclick="window.openScheduleEvent?.({title: this.dataset.title, description: this.dataset.desc})">Schedule</button>
    </div>
  `;
}

function renderGoalsList() {
  const el = document.getElementById('goalsList');
  if (!el) return;
  if (!state.goals.length) {
    el.innerHTML = '<div class="empty-state">No SMART goals yet — tap + Goal to add one.</div>';
    return;
  }
  el.innerHTML = state.goals.map((g, idx) => {
    const pct = Math.max(0, Math.min(100, Math.round(g.progress_pct || 0)));
    const priLabel = priorityNumberToLabel(g.priority);
    const isExpanded = !!state.expandedGoalIds[g.id];
    const isFirst = idx === 0;
    const isLast = idx === state.goals.length - 1;
    const steps = Array.isArray(g.steps) ? g.steps : [];

    const stepsHtml = steps.map((s) => {
      const noteKey = `${g.id}:${s.number}`;
      const notesOpen = !!state.openNoteSteps[noteKey];
      const notes = Array.isArray(s.notes) ? s.notes : [];
      const notesSection = notesOpen ? `
        <div class="goal-details" style="margin-top:6px;padding-top:6px;">
          ${notes.length
            ? notes.map((n) => `<div class="goal-field"><strong>${escapeHtml(n.date || '')}:</strong> ${escapeHtml(n.text || '')}</div>`).join('')
            : '<div class="goal-field">No diary notes yet.</div>'}
          <div class="add-task-bar" style="margin-bottom:0;margin-top:6px;">
            <input type="text" id="stepNoteInput_${escapeHtml(g.id)}_${s.number}" placeholder="Add diary note..." onkeydown="if(event.key==='Enter') submitStepNote('${escapeHtml(g.id)}', ${s.number})">
            <button class="toolbar-chip-btn" type="button" onclick="submitStepNote('${escapeHtml(g.id)}', ${s.number})">Add</button>
          </div>
        </div>
      ` : '';

      return `
        <div class="goal-step-item ${s.done ? 'done' : ''}" style="flex-direction:column;align-items:stretch;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <label class="todo-check-label">
              <input type="checkbox" ${s.done ? 'checked' : ''} onchange="toggleGoalStep('${escapeHtml(g.id)}', ${s.number})">
              <span class="todo-text">${escapeHtml(s.text)}${s.stuck ? ' <span class="badge warn">Stuck</span>' : ''}</span>
            </label>
            <div class="task-actions">
              <button class="task-action-btn" type="button" title="Toggle Stuck" onclick="toggleGoalStepStuck('${escapeHtml(g.id)}', ${s.number}, ${!s.stuck})">&#9888;</button>
              <button class="task-action-btn" type="button" title="Diary Notes (${notes.length})" onclick="toggleStepNotes('${escapeHtml(g.id)}', ${s.number})">&#128221;</button>
              <button class="task-action-btn" type="button" title="Send to Tasks" onclick="sendStepToTasks('${escapeHtml(g.id)}', ${s.number})">&#8599;</button>
              <button class="task-action-btn" type="button" title="Schedule Step" data-title="${escapeHtml(s.text)}" data-desc="${escapeHtml(g.title)}" onclick="window.openScheduleEvent?.({title: this.dataset.title, description: this.dataset.desc})">&#128197;</button>
            </div>
          </div>
          ${notesSection}
        </div>
      `;
    }).join('');

    const detailsHtml = isExpanded ? `
      <div class="goal-details">
        ${g.why ? `<div class="goal-field"><strong>Why:</strong> ${escapeHtml(g.why)}</div>` : ''}
        ${g.specific ? `<div class="goal-field"><strong>Specific:</strong> ${escapeHtml(g.specific)}</div>` : ''}
        ${g.measurable ? `<div class="goal-field"><strong>Measurable:</strong> ${escapeHtml(g.measurable)}</div>` : ''}
        ${g.achievable ? `<div class="goal-field"><strong>Achievable:</strong> ${escapeHtml(g.achievable)}</div>` : ''}
        ${g.relevant ? `<div class="goal-field"><strong>Relevant:</strong> ${escapeHtml(g.relevant)}</div>` : ''}
        ${g.deadline ? `<div class="goal-field"><strong>Deadline:</strong> ${escapeHtml(g.deadline)}</div>` : ''}
        <button class="finish-goal-btn" type="button" onclick="finishGoal('${escapeHtml(g.id)}')">Finish Goal</button>
      </div>
    ` : '';

    return `
      <div class="goal-card">
        <div class="goal-header-row">
          <span class="goal-title" onclick="toggleGoalDetails('${escapeHtml(g.id)}')" style="cursor:pointer;">${escapeHtml(g.title)}</span>
          <div class="task-actions">
            ${g.is_stale ? '<span class="badge warn">Stale</span>' : ''}
            <span class="goal-priority-badge">${escapeHtml(priLabel)}</span>
            <button class="goal-move-btn" type="button" title="Move up" ${isFirst ? 'disabled' : ''} onclick="moveGoalPriority('${escapeHtml(g.id)}', -1)">&#9650;</button>
            <button class="goal-move-btn" type="button" title="Move down" ${isLast ? 'disabled' : ''} onclick="moveGoalPriority('${escapeHtml(g.id)}', 1)">&#9660;</button>
            <button class="task-action-btn" type="button" title="Edit Goal" onclick="openGoalModal('${escapeHtml(g.id)}')">&#9998;</button>
          </div>
        </div>
        <div class="goal-progress-row">
          <span>${steps.filter((s) => s.done).length} / ${steps.length} steps${g.deadline ? ` &middot; Due ${escapeHtml(g.deadline)}` : ''}</span>
          <span>${pct}%</span>
        </div>
        <div class="progress-bar-bg">
          <div class="progress-bar-fill ${pct >= 100 ? 'green' : 'rust'}" style="width: ${pct}%"></div>
        </div>
        ${detailsHtml}
        <div class="goal-steps-list">${stepsHtml}</div>
        <div class="add-task-bar" style="margin-top:8px;margin-bottom:0;">
          <input type="text" id="addStepInput_${escapeHtml(g.id)}" placeholder="Add a step..." onkeydown="if(event.key==='Enter') addGoalStep('${escapeHtml(g.id)}')">
          <button class="toolbar-chip-btn" type="button" onclick="addGoalStep('${escapeHtml(g.id)}')">+ Step</button>
        </div>
      </div>
    `;
  }).join('');
}

function toggleGoalDetails(goalId) {
  state.expandedGoalIds[goalId] = !state.expandedGoalIds[goalId];
  renderGoalsList();
}

function toggleStepNotes(goalId, stepNumber) {
  const key = `${goalId}:${stepNumber}`;
  state.openNoteSteps[key] = !state.openNoteSteps[key];
  renderGoalsList();
}

function openGoalModal(goalId) {
  const modal = document.getElementById('goalModal');
  if (!modal) return;
  const g = goalId ? state.goals.find((item) => item.id === goalId) : null;
  const titleEl = document.getElementById('goalModalTitle');
  if (titleEl) titleEl.textContent = g ? 'Edit SMART Goal' : 'New SMART Goal';

  const setVal = (id, v) => {
    const el = document.getElementById(id);
    if (el) el.value = v ?? '';
  };
  setVal('goalFormId', g ? g.id : '');
  setVal('goalFormTitle', g ? g.title : '');
  setVal('goalFormWhy', g ? g.why : '');
  setVal('goalFormSpecific', g ? g.specific : '');
  setVal('goalFormMeasurable', g ? g.measurable : '');
  setVal('goalFormAchievable', g ? g.achievable : '');
  setVal('goalFormRelevant', g ? g.relevant : '');
  setVal('goalFormDeadline', g ? (g.deadline || g.time_bound?.end || '') : '');
  setVal('goalFormPriority', g ? priorityNumberToLabel(g.priority) : 'medium');

  modal.style.display = 'flex';
}

function closeGoalModal() {
  const modal = document.getElementById('goalModal');
  if (modal) modal.style.display = 'none';
}

async function saveGoalFromModal() {
  const getVal = (id) => (document.getElementById(id)?.value || '').trim();
  const goalId = getVal('goalFormId');
  const title = getVal('goalFormTitle');
  if (!title) {
    showToast('Goal title is required');
    return;
  }
  const fields = {
    title,
    why: getVal('goalFormWhy'),
    specific: getVal('goalFormSpecific'),
    measurable: getVal('goalFormMeasurable'),
    achievable: getVal('goalFormAchievable'),
    relevant: getVal('goalFormRelevant'),
    deadline: getVal('goalFormDeadline'),
    priority: getVal('goalFormPriority') || 'medium',
  };

  try {
    const endpoint = goalId ? '/api/goals/update' : '/api/goals/add';
    const body = goalId ? { goal_id: goalId, fields } : fields;
    const res = await apiFetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(d.error || 'Failed to save goal');
      return;
    }
    closeGoalModal();
    showToast(goalId ? 'Goal updated' : 'Goal added');
    fetchGoals();
  } catch (e) {
    showToast('Failed to save goal');
  }
}

async function toggleGoalStep(goalId, stepNumber) {
  try {
    await apiFetch('/api/goals/toggle-step', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal_id: goalId, step_number: stepNumber }),
    });
    fetchGoals();
  } catch (e) {}
}

async function addGoalStep(goalId) {
  const inp = document.getElementById(`addStepInput_${goalId}`);
  const text = (inp?.value || '').trim();
  if (!text) return;
  inp.value = '';
  try {
    const res = await apiFetch('/api/goals/add-step', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal_id: goalId, text }),
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      showToast(d.error || 'Failed to add step');
    }
    fetchGoals();
  } catch (e) {
    showToast('Failed to add step');
  }
}

async function toggleGoalStepStuck(goalId, stepNumber, stuck) {
  try {
    await apiFetch('/api/goals/step-stuck', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal_id: goalId, step_number: stepNumber, stuck: !!stuck }),
    });
    fetchGoals();
  } catch (e) {}
}

async function submitStepNote(goalId, stepNumber) {
  const inp = document.getElementById(`stepNoteInput_${goalId}_${stepNumber}`);
  const text = (inp?.value || '').trim();
  if (!text) return;
  inp.value = '';
  try {
    const res = await apiFetch('/api/goals/step-note', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal_id: goalId, step_number: stepNumber, text }),
    });
    if (!res.ok) {
      const d = await res.json().catch(() => ({}));
      showToast(d.error || 'Failed to add note');
    }
    fetchGoals();
  } catch (e) {
    showToast('Failed to add note');
  }
}

async function sendStepToTasks(goalId, stepNumber) {
  try {
    const res = await apiFetch('/api/goals/send-to-tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal_id: goalId, step_number: stepNumber }),
    });
    const d = await res.json().catch(() => ({}));
    if (res.ok) {
      showToast('Step sent to Tasks');
      fetchTodoTasks();
    } else {
      showToast(d.error || 'Failed to send step to Tasks');
    }
  } catch (e) {
    showToast('Failed to send step to Tasks');
  }
}

async function moveGoalPriority(goalId, delta) {
  const idx = state.goals.findIndex((g) => g.id === goalId);
  if (idx < 0) return;
  const targetIdx = idx + delta;
  if (targetIdx < 0 || targetIdx >= state.goals.length) return;
  const ids = state.goals.map((g) => g.id);
  const [moved] = ids.splice(idx, 1);
  ids.splice(targetIdx, 0, moved);
  try {
    await apiFetch('/api/goals/reorder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal_ids: ids }),
    });
    fetchGoals();
  } catch (e) {
    showToast('Failed to reorder goals');
  }
}

async function finishGoal(goalId) {
  if (!confirm('Mark this SMART goal as finished?')) return;
  try {
    const res = await apiFetch('/api/goals/finish', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ goal_id: goalId }),
    });
    if (res.ok) showToast('Goal finished!');
    fetchGoals();
  } catch (e) {
    showToast('Failed to finish goal');
  }
}

async function undoGoals() {
  try {
    const res = await apiFetch('/api/goals/undo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    const d = await res.json().catch(() => ({}));
    showToast(res.ok ? 'Undid last Goals change' : (d.error || 'Nothing to undo'));
    fetchGoals();
  } catch (e) {
    showToast('Undo failed');
  }
}

// ---------------------------------------------------------------------------
// AI Usage Monitor (Provider Filter, Stars, Favourites Reorder, Credits)
// ---------------------------------------------------------------------------

async function fetchUsageData(isSilent = false, force = false) {
  try {
    const url = force ? '/api/usage-monitor?force=true' : '/api/usage-monitor';
    const res = await apiFetch(url);
    if (!res.ok) return;
    const data = await res.json();
    state.usageRows = Array.isArray(data.rows) ? data.rows : [];
    state.usageCredits = Array.isArray(data.credits) ? data.credits : [];
    state.usageFavourites = Array.isArray(data.favourites) ? data.favourites : [];
    state.usageSummaries = Array.isArray(data.summaries) ? data.summaries : [];

    renderUsageProviderFilter();
    renderUsageModels();
    renderUsageCredits();
    renderUsageFavourites();

    if (force) showToast('Usage data refreshed');
    if (typeof window.CompanionAlerts?.checkForegroundAlerts === 'function') {
      window.CompanionAlerts.checkForegroundAlerts({ usage: data });
    }
  } catch (e) {
    if (!isSilent && force) showToast('Failed to refresh usage');
  }
}

function setUsageProviderFilter(providerId) {
  state.usageProviderFilter = providerId || 'all';
  renderUsageProviderFilter();
  renderUsageModels();
}

function renderUsageProviderFilter() {
  const bar = document.getElementById('usageProviderFilter');
  if (!bar) return;
  const seen = new Map();
  for (const r of state.usageRows) {
    const pid = r.provider_id || r.provider;
    if (pid && !seen.has(pid)) seen.set(pid, r.provider_label || pid);
  }
  const pills = [{ id: 'all', label: 'All' }];
  seen.forEach((label, id) => pills.push({ id, label }));
  if (state.usageProviderFilter !== 'all' && !seen.has(state.usageProviderFilter)) {
    state.usageProviderFilter = 'all';
  }
  bar.innerHTML = pills.map((p) => `
    <button class="pill-chip ${state.usageProviderFilter === p.id ? 'active' : ''}" type="button" data-provider="${escapeHtml(p.id)}" onclick="setUsageProviderFilter(this.dataset.provider)">${escapeHtml(p.label)}</button>
  `).join('');
}

function buildUsageRowCard(r, opts = {}) {
  const pct = r.percent_used != null ? Math.round(Number(r.percent_used)) : null;
  const barClass = pct == null ? 'rust' : (pct >= 90 ? 'red' : pct >= 70 ? 'amber' : 'rust');
  const isStarred = state.usageFavourites.includes(r.star_key);
  const starBtn = r.star_key ? `
    <button class="star-btn ${isStarred ? 'starred' : ''}" type="button" title="${isStarred ? 'Unstar' : 'Star'}" data-star-key="${escapeHtml(r.star_key)}" onclick="toggleUsageStar(this.dataset.starKey)">${isStarred ? '&#9733;' : '&#9734;'}</button>
  ` : '';
  const reorderBtns = opts.showReorder && r.star_key ? `
    <div class="fav-reorder-group">
      <button class="fav-move-btn" type="button" title="Move up" ${opts.isFirst ? 'disabled' : ''} data-star-key="${escapeHtml(r.star_key)}" onclick="reorderUsageFavourite(this.dataset.starKey, -1)">&#9650;</button>
      <button class="fav-move-btn" type="button" title="Move down" ${opts.isLast ? 'disabled' : ''} data-star-key="${escapeHtml(r.star_key)}" onclick="reorderUsageFavourite(this.dataset.starKey, 1)">&#9660;</button>
    </div>
  ` : '';

  return `
    <div class="model-row-card">
      <div class="model-row-header">
        <div class="model-name-group">
          <span class="provider-tag">${escapeHtml(r.provider_label || r.provider_id || '')}</span>
          <span class="model-name">${escapeHtml(r.display_name || r.model_id)}</span>
        </div>
        <div class="row-right-group">
          <span class="service-pill ${pct != null && pct >= 90 ? 'down' : 'ok'}">${pct != null ? `${pct}%` : escapeHtml(r.status || '--')}</span>
          ${reorderBtns}
          ${starBtn}
        </div>
      </div>
      ${pct != null ? `<div class="progress-bar-bg"><div class="progress-bar-fill ${barClass}" style="width:${Math.min(100, Math.max(0, pct))}%"></div></div>` : ''}
      <div class="metric-sub" style="margin-top:2px;">${escapeHtml(r.reset_text || '')}</div>
    </div>
  `;
}

function renderUsageModels() {
  const el = document.getElementById('modelsList');
  if (!el) return;
  const filtered = state.usageProviderFilter === 'all'
    ? state.usageRows
    : state.usageRows.filter((r) => (r.provider_id || r.provider) === state.usageProviderFilter);
  el.innerHTML = filtered.map((r) => buildUsageRowCard(r)).join('')
    || '<div class="empty-state">No usage providers configured in Usage Monitor</div>';
}

function renderUsageFavourites() {
  const el = document.getElementById('favsList');
  if (!el) return;
  const byKey = new Map();
  for (const r of state.usageRows) {
    if (r.star_key) byKey.set(r.star_key, r);
  }
  const favRows = state.usageFavourites
    .map((k) => byKey.get(k))
    .filter(Boolean);
  if (!favRows.length) {
    el.innerHTML = '<div class="empty-state">Star models to pin your favourites here.</div>';
    return;
  }
  el.innerHTML = favRows.map((r, idx) => buildUsageRowCard(r, {
    showReorder: true,
    isFirst: idx === 0,
    isLast: idx === favRows.length - 1,
  })).join('');
}

function renderUsageCredits() {
  const el = document.getElementById('creditsList');
  if (!el) return;
  if (!state.usageCredits.length) {
    el.innerHTML = '<div class="empty-state">No credit balances configured</div>';
    return;
  }
  el.innerHTML = state.usageCredits.map((c) => {
    const spent = c.spent_usd != null ? Number(c.spent_usd) : null;
    const cap = c.cap_usd != null ? Number(c.cap_usd) : null;
    const bal = c.balance_usd != null ? Number(c.balance_usd) : null;
    let pct = c.percent_used != null ? Math.round(Number(c.percent_used)) : null;
    if (pct == null && spent != null && cap != null && cap > 0) {
      pct = Math.round((spent / cap) * 100);
    }
    const barClass = pct == null ? 'rust' : (pct >= 90 ? 'red' : pct >= 70 ? 'amber' : 'rust');
    const metaParts = [];
    if (spent != null) metaParts.push(`Spent $${spent.toFixed(2)}`);
    if (cap != null) metaParts.push(`Cap $${cap.toFixed(2)}`);
    if (c.reason) metaParts.push(c.reason);
    return `
      <div class="credit-card">
        <div class="credit-card-top">
          <span class="credit-provider-name">${escapeHtml(c.label || c.provider || 'Credits')}</span>
          ${pct != null ? `<span class="credit-pct-tag">${pct}% used</span>` : ''}
        </div>
        <div class="credit-balance-big">${bal != null ? `$${bal.toFixed(2)}` : (spent != null ? `$${spent.toFixed(2)}` : '--')}</div>
        ${pct != null ? `<div class="credit-bar-wrap"><div class="progress-bar-bg"><div class="progress-bar-fill ${barClass}" style="width:${Math.min(100, Math.max(0, pct))}%"></div></div></div>` : ''}
        <div class="credit-meta-line">${escapeHtml(metaParts.join(' · '))}</div>
      </div>
    `;
  }).join('');
}

async function toggleUsageStar(starKey) {
  if (!starKey) return;
  try {
    const res = await apiFetch('/api/usage-monitor/star', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ star_key: starKey }),
    });
    const d = await res.json().catch(() => ({}));
    if (res.ok && Array.isArray(d.favourites)) {
      state.usageFavourites = d.favourites;
      renderUsageModels();
      renderUsageFavourites();
    } else if (!res.ok) {
      showToast(d.error || 'Failed to update star');
    }
  } catch (e) {
    showToast('Failed to update star');
  }
}

async function reorderUsageFavourite(starKey, delta) {
  if (!starKey || !delta) return;
  try {
    const res = await apiFetch('/api/usage-monitor/favourite-reorder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ star_key: starKey, delta }),
    });
    const d = await res.json().catch(() => ({}));
    if (res.ok && Array.isArray(d.favourites)) {
      state.usageFavourites = d.favourites;
      renderUsageFavourites();
    }
  } catch (e) {}
}

// ---------------------------------------------------------------------------
// Widget Background Sliders & Presets
// ---------------------------------------------------------------------------

async function fetchWidgetBackground() {
  try {
    const res = await apiFetch('/api/widget-background');
    if (!res.ok) return;
    const d = await res.json();
    const toPercent = (v) => {
      const num = Number(v);
      if (!Number.isFinite(num)) return null;
      return num <= 1.5 ? Math.round(num * 100) : Math.round(num);
    };
    if (d.blur_radius != null) {
      const el = document.getElementById('sliderBlur');
      if (el) el.value = d.blur_radius;
      updateSliderLabel('valBlur', `${d.blur_radius} px`);
    }
    const rawTint = d.tint_opacity != null ? d.tint_opacity : d.dark_tint;
    if (rawTint != null) {
      const pct = toPercent(rawTint);
      if (pct != null) {
        const el = document.getElementById('sliderTint');
        if (el) el.value = pct;
        updateSliderLabel('valTint', `${pct} %`);
      }
    }
    if (d.brightness != null) {
      const pct = toPercent(d.brightness);
      if (pct != null) {
        const el = document.getElementById('sliderBright');
        if (el) el.value = pct;
        updateSliderLabel('valBright', `${pct} %`);
      }
    }
    if (d.saturation != null) {
      const pct = toPercent(d.saturation);
      if (pct != null) {
        const el = document.getElementById('sliderSat');
        if (el) el.value = pct;
        updateSliderLabel('valSat', `${pct} %`);
      }
    }
    const fitSel = document.getElementById('bgFitMode');
    if (fitSel && d.fit_mode) fitSel.value = d.fit_mode;
    const imgSel = document.getElementById('bgImageSelect');
    if (imgSel && typeof d.image_path === 'string') imgSel.value = d.image_path;
  } catch (e) {}
}

function updateSliderLabel(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

async function applyPreset(name) {
  const p = PRESETS[name];
  if (!p) return;
  try {
    await apiFetch('/api/widget-background', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(p),
    });
    fetchWidgetBackground();
    showToast(`Applied ${name} preset`);
  } catch (e) {
    showToast('Failed to apply preset');
  }
}

async function applyCustomSliders() {
  const payload = {
    blur_radius: parseFloat(document.getElementById('sliderBlur')?.value || '3.5'),
    tint_opacity: Math.round(parseInt(document.getElementById('sliderTint')?.value || '28', 10)) / 100,
    brightness: Math.round(parseInt(document.getElementById('sliderBright')?.value || '92', 10)) / 100,
    saturation: Math.round(parseInt(document.getElementById('sliderSat')?.value || '95', 10)) / 100,
  };
  try {
    await apiFetch('/api/widget-background', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    showToast('Updated desktop widget glass');
  } catch (e) {
    showToast('Failed to update widget glass');
  }
}

// ---------------------------------------------------------------------------
// IP Blur, Settings Modal, Toast & Escaping
// ---------------------------------------------------------------------------

function initIpBlur() {
  state.blurIps = localStorage.getItem('dw_blur_ips') === 'true';
  const cb = document.getElementById('blurIpsCheckbox');
  if (cb) cb.checked = state.blurIps;
  applyIpBlur(state.blurIps);
}

function toggleIpBlur(checked) {
  state.blurIps = checked;
  localStorage.setItem('dw_blur_ips', checked ? 'true' : 'false');
  applyIpBlur(checked);
}

function applyIpBlur(blurred) {
  document.getElementById('lanIpVal')?.classList.toggle('blurred', !!blurred);
  document.getElementById('tailscaleIpVal')?.classList.toggle('blurred', !!blurred);
  const hint = document.getElementById('ipPrivacyHint');
  if (hint) {
    hint.textContent = blurred ? 'Blurred' : 'Visible';
    hint.classList.toggle('active', !!blurred);
  }
}

let ipPeekTimer = null;
function peekIpValue() {
  if (!state.blurIps) return;
  ['lanIpVal', 'tailscaleIpVal'].forEach((id) => document.getElementById(id)?.classList.add('peek'));
  if (ipPeekTimer) clearTimeout(ipPeekTimer);
  ipPeekTimer = setTimeout(() => {
    ['lanIpVal', 'tailscaleIpVal'].forEach((id) => document.getElementById(id)?.classList.remove('peek'));
  }, 2500);
}

function renderQuickHosts() {
  const row = document.getElementById('quickHostsRow');
  if (!row) return;
  const btns = [];
  if (state.detectedLanUrl) btns.push(`<button class="quick-host-btn" onclick="setHostPreset('${escapeHtml(state.detectedLanUrl)}')">Wi-Fi LAN</button>`);
  if (state.detectedTailscaleUrl) btns.push(`<button class="quick-host-btn" onclick="setHostPreset('${escapeHtml(state.detectedTailscaleUrl)}')">Tailscale</button>`);
  row.innerHTML = btns.join('');
}

function openSettingsModal() {
  const hostInput = document.getElementById('serverHostInput');
  const tokenInput = document.getElementById('apiTokenInput');
  if (hostInput) hostInput.value = state.serverHost;
  if (tokenInput) tokenInput.value = state.apiToken;
  renderQuickHosts();
  const modal = document.getElementById('settingsModal');
  if (modal) modal.style.display = 'flex';
}

function closeSettingsModal() {
  const modal = document.getElementById('settingsModal');
  if (modal) modal.style.display = 'none';
}

function setHostPreset(url) {
  const hostInput = document.getElementById('serverHostInput');
  if (hostInput) hostInput.value = url;
}

async function saveSettings() {
  const host = (document.getElementById('serverHostInput')?.value || '').trim().replace(/\/+$/, '');
  const token = (document.getElementById('apiTokenInput')?.value || '').trim();
  const poll = parseInt(document.getElementById('pollIntervalSelect')?.value || '3000', 10) || 3000;
  if (host) {
    state.serverHost = host;
    localStorage.setItem('dw_sync_host', host);
  }
  state.apiToken = token;
  if (token) localStorage.setItem('dw_sync_token', token);
  else localStorage.removeItem('dw_sync_token');
  state.pollInterval = poll;
  localStorage.setItem('dw_poll_interval', String(poll));
  closeSettingsModal();
  window.CompanionAlerts?.syncNativeConfig?.();
  startPolling();
  await checkConnection();
}

let toastTimer = null;
function showToast(msg) {
  const t = document.getElementById('appToast');
  if (!t) return;
  t.textContent = msg;
  t.classList.add('show');
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 2400);
}

function escapeHtml(str) {
  if (str == null) return '';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}
