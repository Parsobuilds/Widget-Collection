/**
 * Portable Desktop Widgets Mobile Companion (Web / PWA / Capacitor)
 * Zero hardcoded personal hostnames or IPs — works with any Desktop Widgets setup.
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
  lastServicesFetch: 0,
};

const PRESETS = {
  crisp: { blur_radius: 1.5, tint_opacity: 0.18, brightness: 0.98, saturation: 1.02 },
  subtle: { blur_radius: 3.5, tint_opacity: 0.28, brightness: 0.92, saturation: 0.95 },
  soft: { blur_radius: 7.0, tint_opacity: 0.36, brightness: 0.88, saturation: 0.92 },
  frost: { blur_radius: 14.0, tint_opacity: 0.44, brightness: 0.86, saturation: 0.90 },
  dark: { blur_radius: 6.0, tint_opacity: 0.68, brightness: 0.76, saturation: 0.85 },
};

document.addEventListener('DOMContentLoaded', () => {
  initIpBlur();
  initConnection();
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && state.isConnected) refreshCurrentView(true);
  });
});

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
  if (state.activeScreen === 'Calendar') return loadCalendar();
  refreshCurrentView(false);
}

function switchScreen(name) {
  state.activeScreen = name;
  const screens = ['Desktop', 'Todo', 'Calendar', 'Usage', 'Controls'];
  document.querySelectorAll('.app-nav .nav-item').forEach((btn, idx) => {
    btn.classList.toggle('active', screens[idx] === name);
  });
  document.querySelectorAll('.screen-view').forEach(el => el.classList.remove('active'));
  const view = document.getElementById(`screen${name}`);
  if (view) view.classList.add('active');
  if (name === 'Calendar') loadCalendar();
  else refreshCurrentView(false);
}

function switchDesktopSubtab(subtab) {
  state.activeDesktopSubtab = subtab;
  const tabs = document.querySelectorAll('#screenDesktop .sub-tab');
  tabs[0].classList.toggle('active', subtab === 'hardware');
  tabs[1].classList.toggle('active', subtab === 'processes');
  tabs[2].classList.toggle('active', subtab === 'history');
  document.getElementById('paneHardware').classList.toggle('active', subtab === 'hardware');
  document.getElementById('paneProcesses').classList.toggle('active', subtab === 'processes');
  document.getElementById('paneHistory').classList.toggle('active', subtab === 'history');
  refreshDesktopScreen(false);
}

function switchTodoSubtab(subtab) {
  state.activeTodoSubtab = subtab;
  const tabs = document.querySelectorAll('#screenTodo .sub-tab');
  tabs[0].classList.toggle('active', subtab === 'tasks');
  tabs[1].classList.toggle('active', subtab === 'goals');
  document.getElementById('paneTasks').classList.toggle('active', subtab === 'tasks');
  document.getElementById('paneGoals').classList.toggle('active', subtab === 'goals');
  if (subtab === 'tasks') fetchTodoTasks();
  else fetchGoals();
}

function switchUsageSubtab(subtab) {
  state.activeUsageSubtab = subtab;
  const tabs = document.querySelectorAll('#screenUsage .sub-tab');
  tabs[0].classList.toggle('active', subtab === 'all');
  tabs[1].classList.toggle('active', subtab === 'credits');
  document.getElementById('paneUsageAll').classList.toggle('active', subtab === 'all');
  document.getElementById('paneUsageCredits').classList.toggle('active', subtab === 'credits');
}

function refreshCurrentView(isSilent = false) {
  if (state.activeScreen === 'Desktop') refreshDesktopScreen(isSilent);
  else if (state.activeScreen === 'Todo') {
    if (state.activeTodoSubtab === 'tasks') fetchTodoTasks(isSilent);
    else fetchGoals(isSilent);
  } else if (state.activeScreen === 'Usage') fetchUsageData(isSilent);
  else if (state.activeScreen === 'Controls') fetchWidgetBackground();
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
  bar.innerHTML = tabs.map(t => `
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
    renderHardware(data);
    state.containers = Array.isArray(data.containers) ? data.containers : [];
    renderContainers();
    state.procs = Array.isArray(data.processes) ? data.processes : [];
    renderProcesses();
    state.statsLog = Array.isArray(data.stats_log) ? data.stats_log : [];
    renderStatsLog();

    const now = Date.now();
    if (!isSilent || (now - state.lastServicesFetch) > 9000) {
      fetchServices();
    }
  } catch (e) {
    if (!isSilent) setConnectionStatus(false);
  }
}

function renderHardware(data) {
  const cpuPct = data.cpu_load != null ? (data.cpu_load < 10 ? data.cpu_load.toFixed(1) : Math.round(data.cpu_load)) : 0;
  document.getElementById('cpuPct').textContent = `${cpuPct}%`;
  const cpuBar = document.getElementById('cpuBar');
  if (cpuBar) {
    const val = parseFloat(cpuPct);
    cpuBar.style.width = `${Math.min(100, Math.max(0, val))}%`;
    cpuBar.className = `progress-bar-fill ${val > 85 ? 'red' : val > 65 ? 'amber' : 'cyan'}`;
  }
  document.getElementById('cpuTemp').textContent = data.cpu_temp != null ? `${Math.round(data.cpu_temp)}°C` : '--°C';
  const cpuName = (data.cpu_name || 'Processor').trim()
    .replace(/\s+\d+-Core Processor$/i, '')
    .replace(/\s+(Six|Eight|Twelve|Sixteen)-Core Processor$/i, '')
    .replace(/\s+Processor$/i, '')
    .trim();
  document.getElementById('cpuName').textContent = cpuName;

  const gpuLoad = data.gpu_load != null ? Math.round(data.gpu_load) : null;
  document.getElementById('gpuPct').textContent = gpuLoad != null ? `${gpuLoad}%` : '--%';
  const gpuBar = document.getElementById('gpuBar');
  if (gpuBar) {
    gpuBar.style.width = `${gpuLoad != null ? Math.min(100, Math.max(0, gpuLoad)) : 0}%`;
    gpuBar.className = `progress-bar-fill ${gpuLoad > 85 ? 'red' : gpuLoad > 65 ? 'amber' : 'purple'}`;
  }
  document.getElementById('gpuTemp').textContent = data.gpu_temp != null ? `${Math.round(data.gpu_temp)}°C` : '--°C';
  document.getElementById('gpuName').textContent = data.gpu_name || 'GPU';
  document.getElementById('gpuVram').textContent = (data.vram_used != null && data.vram_total != null)
    ? `VRAM ${data.vram_used} / ${data.vram_total} GB (${data.vram_pct || 0}%)`
    : 'VRAM --';

  const ramPct = data.ram_pct != null ? Math.round(data.ram_pct) : 0;
  document.getElementById('ramPct').textContent = `${ramPct}%`;
  const ramBar = document.getElementById('ramBar');
  if (ramBar) {
    ramBar.style.width = `${Math.min(100, ramPct)}%`;
    ramBar.className = `progress-bar-fill ${ramPct > 85 ? 'red' : ramPct > 70 ? 'amber' : 'green'}`;
  }
  document.getElementById('ramDetail').textContent = `${(data.ram_used || 0).toFixed(1)} / ${(data.ram_total || 0).toFixed(1)} GB`;
  document.getElementById('ramSub').textContent = data.ram_type || 'System Physical Memory';

  const disksEl = document.getElementById('disksList');
  if (disksEl && Array.isArray(data.disks)) {
    disksEl.innerHTML = data.disks.map(d => {
      const usedPct = Math.round(d.used_pct || 0);
      const barClass = usedPct > 85 ? 'red' : usedPct > 70 ? 'amber' : 'cyan';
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

  const hostName = data.host || state.pcName;
  document.getElementById('hostVal').textContent = hostName;
  const badge = document.getElementById('pcStatusBadge');
  if (badge) {
    badge.textContent = hostName;
    badge.className = 'badge ' + (data.online === false ? 'warn' : 'online');
  }
  const uptimeRow = document.getElementById('uptimeRow');
  if (uptimeRow) {
    uptimeRow.style.display = data.uptime ? 'flex' : 'none';
    if (data.uptime) document.getElementById('uptimeVal').textContent = data.uptime;
  }
  document.getElementById('lanIpVal').textContent = data.lan_ip || '--';
  const tsRow = document.getElementById('tailscaleRow');
  if (tsRow) {
    tsRow.style.display = data.tailscale_ip ? 'flex' : 'none';
    if (data.tailscale_ip) document.getElementById('tailscaleIpVal').textContent = data.tailscale_ip;
  }
  applyIpBlur(state.blurIps);
}

async function fetchServices() {
  state.lastServicesFetch = Date.now();
  try {
    const res = await apiFetch('/api/services');
    if (!res.ok) return;
    const data = await res.json();
    const isLocal = (state.activeMachine || 'local') === 'local';
    const items = isLocal
      ? (data.services || [])
      : ((data.remotes && data.remotes[state.activeMachine] && data.remotes[state.activeMachine].services) || []);
    const healthy = items.filter(i => i.healthy).length;
    const badge = document.getElementById('servicesSummaryBadge');
    if (badge) {
      badge.textContent = `${healthy}/${items.length}`;
      badge.className = 'badge ' + (healthy < items.length ? 'warn' : 'online');
    }
    const listEl = document.getElementById('servicesList');
    if (listEl) {
      listEl.innerHTML = items.map(svc => `
        <div class="service-row">
          <div class="service-left">
            <span class="service-dot ${svc.healthy ? 'ok' : 'down'}"></span>
            <span class="service-name">${escapeHtml(svc.name)}</span>
          </div>
          <div class="service-right">
            <span class="service-pill ${svc.healthy ? 'ok' : 'down'}">${escapeHtml(svc.status_label || '')}</span>
          </div>
        </div>
      `).join('') || '<div class="empty-state">No services configured</div>';
    }
  } catch (e) {}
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
  listEl.innerHTML = state.containers.map(c => `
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
  const filtered = state.procs.filter(p => !query || p.name.toLowerCase().includes(query));
  if (!filtered.length) {
    container.innerHTML = '<div class="empty-state">No matching processes</div>';
    return;
  }
  const allowKill = (state.activeMachine || 'local') === 'local';
  container.innerHTML = filtered.map(p => `
    <div class="proc-card">
      <div class="proc-info">
        <span class="proc-name">${escapeHtml(p.name)}</span>
        <span class="proc-meta">${p.count} instances • ${p.rss_mb} MB RAM</span>
      </div>
      ${allowKill ? `<button class="kill-btn" onclick="killProcess('${escapeHtml(p.name).replace(/'/g, "\\'")}')">End</button>` : ''}
    </div>
  `).join('');
}

async function killProcess(name) {
  if (!confirm(`End process "${name}"?`)) return;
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

function renderStatsLog() {
  const wrapper = document.getElementById('historyTableWrapper');
  if (!wrapper) return;
  if (!state.statsLog.length) {
    wrapper.innerHTML = '<div class="empty-state">No recorded history yet</div>';
    return;
  }
  const rows = [...state.statsLog].reverse().slice(0, 25);
  wrapper.innerHTML = `
    <table class="history-table">
      <thead><tr><th>Time</th><th>CPU %</th><th>CPU °C</th><th>GPU %</th><th>RAM %</th></tr></thead>
      <tbody>
        ${rows.map(r => `<tr>
          <td>${escapeHtml(r.timestamp || r.time || '--')}</td>
          <td>${r.cpu_load ?? r.cpu_pct ?? '--'}%</td>
          <td>${r.cpu_temp ?? '--'}°C</td>
          <td>${r.gpu_load ?? '--'}%</td>
          <td>${r.ram_pct ?? '--'}%</td>
        </tr>`).join('')}
      </tbody>
    </table>
  `;
}

// ---------------------------------------------------------------------------
// To-Do & SMART Goals
// ---------------------------------------------------------------------------

async function fetchTodoTasks() {
  try {
    const res = await apiFetch('/api/todo');
    const data = await res.json();
    const tasks = data.tasks || [];
    document.getElementById('tasksCountBadge').textContent = String(data.open_count ?? tasks.length);
    const listEl = document.getElementById('tasksList');
    listEl.innerHTML = tasks.map(t => `
      <div class="todo-item ${t.done ? 'done' : ''}">
        <label class="todo-check-label">
          <input type="checkbox" ${t.done ? 'checked' : ''} onchange="toggleTask(${t.id})">
          <span class="todo-text">${escapeHtml(t.text)}</span>
        </label>
        <button class="todo-del-btn" onclick="deleteTask(${t.id})">✕</button>
      </div>
    `).join('') || '<div class="empty-state">No tasks yet</div>';
  } catch (e) {}
}

async function addTask() {
  const input = document.getElementById('newTaskInput');
  const text = (input?.value || '').trim();
  if (!text) return;
  input.value = '';
  await apiFetch('/api/todo/add', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  fetchTodoTasks();
}

async function toggleTask(id) {
  await apiFetch('/api/todo/toggle', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id }),
  });
  fetchTodoTasks();
}

async function deleteTask(id) {
  await apiFetch('/api/todo/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id }),
  });
  fetchTodoTasks();
}

async function fetchGoals() {
  try {
    const res = await apiFetch('/api/goals');
    const data = await res.json();
    const goals = data.goals || [];
    document.getElementById('goalsCountBadge').textContent = String(goals.length);
    const el = document.getElementById('goalsList');
    el.innerHTML = goals.map(g => `
      <div class="section-card">
        <div class="card-title-row">
          <span class="card-title">${escapeHtml(g.title)}</span>
          <span class="badge online">${g.progress_pct || 0}%</span>
        </div>
        ${(g.steps || []).map(s => `
          <div class="todo-item ${s.done ? 'done' : ''}">
            <label class="todo-check-label">
              <input type="checkbox" ${s.done ? 'checked' : ''} onchange="toggleGoalStep('${escapeHtml(g.id)}', ${s.number})">
              <span class="todo-text">${escapeHtml(s.text)}</span>
            </label>
          </div>
        `).join('')}
      </div>
    `).join('') || '<div class="empty-state">No SMART goals yet</div>';
  } catch (e) {}
}

async function toggleGoalStep(goalId, stepNumber) {
  await apiFetch('/api/goals/toggle-step', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ goal_id: goalId, step_number: stepNumber }),
  });
  fetchGoals();
}

// ---------------------------------------------------------------------------
// AI Usage & Widget Controls
// ---------------------------------------------------------------------------

async function fetchUsageData() {
  try {
    const res = await apiFetch('/api/usage-monitor');
    const data = await res.json();
    const rows = data.rows || [];
    document.getElementById('modelsList').innerHTML = rows.map(r => {
      const pct = r.percent_used != null ? Math.round(r.percent_used) : null;
      return `
        <div class="section-card">
          <div class="card-title-row">
            <span class="service-name">${escapeHtml(r.display_name || r.model_id)}</span>
            <span class="service-pill ok">${pct != null ? pct + '%' : escapeHtml(r.status || '--')}</span>
          </div>
          ${pct != null ? `<div class="progress-bar-bg"><div class="progress-bar-fill cyan" style="width:${Math.min(100, pct)}%"></div></div>` : ''}
          <div class="metric-sub" style="margin-top:4px;">${escapeHtml(r.reset_text || r.provider_label || '')}</div>
        </div>
      `;
    }).join('') || '<div class="empty-state">No usage providers configured in Usage Monitor</div>';

    const credits = data.credits || [];
    document.getElementById('creditsList').innerHTML = credits.map(c => `
      <div class="section-card">
        <div class="card-title-row">
          <span class="card-title">${escapeHtml(c.label || c.provider)}</span>
          <span class="badge online">${c.balance_usd != null ? '$' + Number(c.balance_usd).toFixed(2) : '--'}</span>
        </div>
        <div class="metric-sub">${escapeHtml(c.reason || '')}</div>
      </div>
    `).join('') || '<div class="empty-state">No credit balances configured</div>';
  } catch (e) {}
}

async function fetchWidgetBackground() {
  try {
    const res = await apiFetch('/api/widget-background');
    const d = await res.json();
    const toPercent = (v) => {
      const num = Number(v);
      if (!Number.isFinite(num)) return null;
      return num <= 1.5 ? Math.round(num * 100) : Math.round(num);
    };
    if (d.blur_radius != null) {
      document.getElementById('sliderBlur').value = d.blur_radius;
      updateSliderLabel('valBlur', `${d.blur_radius} px`);
    }
    const rawTint = d.tint_opacity != null ? d.tint_opacity : d.dark_tint;
    if (rawTint != null) {
      const pct = toPercent(rawTint);
      if (pct != null) {
        document.getElementById('sliderTint').value = pct;
        updateSliderLabel('valTint', `${pct} %`);
      }
    }
    if (d.brightness != null) {
      const pct = toPercent(d.brightness);
      if (pct != null) {
        document.getElementById('sliderBright').value = pct;
        updateSliderLabel('valBright', `${pct} %`);
      }
    }
    if (d.saturation != null) {
      const pct = toPercent(d.saturation);
      if (pct != null) {
        document.getElementById('sliderSat').value = pct;
        updateSliderLabel('valSat', `${pct} %`);
      }
    }
  } catch (e) {}
}

function updateSliderLabel(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

async function applyPreset(name) {
  const p = PRESETS[name];
  if (!p) return;
  await apiFetch('/api/widget-background', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(p),
  });
  fetchWidgetBackground();
  showToast(`Applied ${name} preset`);
}

async function applyCustomSliders() {
  const payload = {
    blur_radius: parseFloat(document.getElementById('sliderBlur').value),
    tint_opacity: Math.round(parseInt(document.getElementById('sliderTint').value, 10)) / 100,
    brightness: Math.round(parseInt(document.getElementById('sliderBright').value, 10)) / 100,
    saturation: Math.round(parseInt(document.getElementById('sliderSat').value, 10)) / 100,
  };
  await apiFetch('/api/widget-background', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  showToast('Updated desktop widget glass');
}

// ---------------------------------------------------------------------------
// IP Blur & Settings Modal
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
  ['lanIpVal', 'tailscaleIpVal'].forEach(id => document.getElementById(id)?.classList.add('peek'));
  if (ipPeekTimer) clearTimeout(ipPeekTimer);
  ipPeekTimer = setTimeout(() => {
    ['lanIpVal', 'tailscaleIpVal'].forEach(id => document.getElementById(id)?.classList.remove('peek'));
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
  document.getElementById('serverHostInput').value = state.serverHost;
  document.getElementById('apiTokenInput').value = state.apiToken;
  renderQuickHosts();
  document.getElementById('settingsModal').style.display = 'flex';
}

function closeSettingsModal() {
  document.getElementById('settingsModal').style.display = 'none';
}

function setHostPreset(url) {
  document.getElementById('serverHostInput').value = url;
}

async function saveSettings() {
  let host = (document.getElementById('serverHostInput').value || '').trim().replace(/\/+$/, '');
  const token = (document.getElementById('apiTokenInput').value || '').trim();
  const poll = parseInt(document.getElementById('pollIntervalSelect').value, 10) || 3000;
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
  startPolling();
  await checkConnection();
}

function showToast(msg) {
  const t = document.getElementById('appToast');
  if (!t) return;
  t.textContent = msg;
  t.classList.add('show');
  setTimeout(() => t.classList.remove('show'), 2200);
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
