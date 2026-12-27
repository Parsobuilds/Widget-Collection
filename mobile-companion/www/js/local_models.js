/**
 * Local AI Model Manager & 1-Tap VRAM Prep
 * Dynamically discovers every configured host, Ollama model, and llama-server GGUF from /api/local-models.
 * Zero hardcoded hostnames, model names, IPs, or file paths.
 */

(() => {
  const lmState = {
    data: null,
    pollTimer: null,
    fastMode: false,
    pendingConfirmAction: null,
  };

  function safeEscape(str) {
    return typeof escapeHtml === 'function' ? escapeHtml(str) : String(str ?? '');
  }

  function notify(msg) {
    if (typeof showToast === 'function') showToast(msg);
  }

  function isLocalAiVisible() {
    return typeof state !== 'undefined'
      && state.activeScreen === 'Desktop'
      && state.activeDesktopSubtab === 'LocalAI';
  }

  function hasTransitioningModels(data) {
    const hosts = Array.isArray(data?.hosts) ? data.hosts : [];
    for (const h of hosts) {
      const ollamaModels = Array.isArray(h?.backends?.ollama?.models) ? h.backends.ollama.models : [];
      const llamaModels = Array.isArray(h?.backends?.llama_server?.models) ? h.backends.llama_server.models : [];
      for (const m of [...ollamaModels, ...llamaModels]) {
        if (m.state === 'loading' || m.state === 'stopping') return true;
      }
    }
    return false;
  }

  function schedulePoll(fast = false) {
    stopPolling();
    lmState.fastMode = Boolean(fast);
    const delay = lmState.fastMode
      ? 1500
      : (typeof state !== 'undefined' ? (state.pollInterval || 3000) : 3000);
    lmState.pollTimer = setInterval(() => {
      if (!document.hidden && isLocalAiVisible() && typeof state !== 'undefined' && state.serverHost) {
        refresh(false);
      }
    }, delay);
  }

  function startPolling() {
    schedulePoll(lmState.fastMode);
  }

  function stopPolling() {
    if (lmState.pollTimer) {
      clearInterval(lmState.pollTimer);
      lmState.pollTimer = null;
    }
  }

  async function refresh(refreshVault = false) {
    if (typeof apiFetch !== 'function' || (typeof state !== 'undefined' && !state.serverHost)) return;
    try {
      const url = refreshVault ? '/api/local-models?refresh=true' : '/api/local-models';
      const res = await apiFetch(url);
      if (!res.ok) {
        if (res.status === 404 || res.status === 503) {
          renderEmpty('Local AI controller is not configured on this PC.');
        }
        return;
      }
      const data = await res.json();
      lmState.data = data;
      renderLocalAi(data);

      const needsFast = hasTransitioningModels(data);
      if (isLocalAiVisible() && needsFast !== lmState.fastMode) {
        schedulePoll(needsFast);
      }
    } catch (e) {
      if (!lmState.data) renderEmpty('Unable to load Local AI status.');
    }
  }

  function renderEmpty(message) {
    const container = document.getElementById('localAiHostsContainer');
    if (container) {
      container.innerHTML = `<div class="empty-state">${safeEscape(message)}</div>`;
    }
  }

  function renderLocalAi(data) {
    const gameBadge = document.getElementById('localAiGameBadge');
    if (gameBadge) {
      if (data.game_active) {
        gameBadge.style.display = 'inline-flex';
        gameBadge.textContent = `Game Mode: ${data.game_active}`;
      } else {
        gameBadge.style.display = 'none';
      }
    }

    const obsBadge = document.getElementById('localAiObsBadge');
    if (obsBadge) {
      obsBadge.style.display = data.obs_running ? 'inline-flex' : 'none';
    }

    const container = document.getElementById('localAiHostsContainer');
    if (!container) return;
    const hosts = Array.isArray(data.hosts) ? data.hosts : [];
    if (!hosts.length) {
      container.innerHTML = '<div class="empty-state">No local AI hosts configured.</div>';
      return;
    }

    container.innerHTML = hosts.map((host) => renderHostCard(host)).join('');
  }

  function renderHostCard(host) {
    const hostId = String(host.id || '');
    const label = String(host.label || hostId);
    const vram = host.vram || {};
    const hasVram = vram.total_gb != null && Number(vram.total_gb) > 0;
    const vramPct = vram.pct != null ? Math.round(Number(vram.pct)) : 0;
    const vramBarClass = vramPct > 85 ? 'red' : vramPct > 65 ? 'amber' : 'rust';

    const vramHtml = hasVram ? `
      <div class="vram-summary-row">
        <span>VRAM</span>
        <span>${Number(vram.used_gb || 0).toFixed(1)} / ${Number(vram.total_gb).toFixed(1)} GB (${vramPct}%)</span>
      </div>
      <div class="progress-bar-bg">
        <div class="progress-bar-fill ${vramBarClass}" style="width:${Math.min(100, Math.max(0, vramPct))}%"></div>
      </div>
    ` : '';

    const ollama = host.backends?.ollama || {};
    const llama = host.backends?.llama_server || {};

    let ollamaHtml = '';
    if (ollama.enabled) {
      const models = Array.isArray(ollama.models) ? ollama.models : [];
      const versionText = ollama.version ? ` v${ollama.version}` : '';
      ollamaHtml = `
        <div class="control-divider"></div>
        <div class="control-row" style="margin-bottom:8px;">
          <div>
            <span class="controls-subtitle" style="margin-bottom:0;">Ollama${safeEscape(versionText)}</span>
            <span class="badge ${ollama.online ? 'online' : 'warn'}" style="margin-left:6px;">${ollama.online ? 'Online' : 'Offline'}</span>
          </div>
          <label class="toggle-switch" title="Toggle Ollama daemon">
            <input type="checkbox" ${ollama.online ? 'checked' : ''} data-host="${safeEscape(hostId)}" data-backend="ollama" onchange="window.LocalModels.onDaemonToggle(this)">
            <span class="toggle-slider"></span>
          </label>
        </div>
        <div class="model-toggle-list">
          ${models.length
            ? models.map((m) => renderModelRow(hostId, 'ollama', m)).join('')
            : `<div class="empty-state" style="padding:10px;">${ollama.online ? 'No Ollama models installed' : 'Daemon is offline'}</div>`}
        </div>
      `;
    }

    let llamaHtml = '';
    if (llama.enabled) {
      const models = Array.isArray(llama.models) ? llama.models : [];
      const srvBadge = llama.status === 'online' ? 'online' : (llama.status === 'loading' ? 'warn' : 'rust');
      llamaHtml = `
        <div class="control-divider"></div>
        <div class="control-row" style="margin-bottom:8px;">
          <div>
            <span class="controls-subtitle" style="margin-bottom:0;">llama-server</span>
            <span class="badge ${srvBadge}" style="margin-left:6px;">${safeEscape(llama.status || 'offline')}</span>
          </div>
        </div>
        <div class="model-toggle-list">
          ${models.length
            ? models.map((m) => renderModelRow(hostId, 'llama_server', m)).join('')
            : '<div class="empty-state" style="padding:10px;">No GGUF models discovered in vault</div>'}
        </div>
      `;
    }

    return `
      <div class="local-ai-host-card">
        <div class="host-card-header">
          <span class="card-title">${safeEscape(label)}</span>
          <span class="badge ${host.online ? 'online' : 'warn'}">${host.online ? 'Online' : 'Offline'}</span>
        </div>
        ${vramHtml}
        ${ollamaHtml}
        ${llamaHtml}
      </div>
    `;
  }

  function renderModelRow(hostId, backend, m) {
    const stateStr = String(m.state || (m.loaded ? 'loaded' : 'unloaded'));
    const isChecked = stateStr === 'loaded' || stateStr === 'loading';
    const isBusy = stateStr === 'loading' || stateStr === 'stopping';
    const metaParts = [];
    if (m.size_gb != null && Number(m.size_gb) > 0) metaParts.push(`${Number(m.size_gb).toFixed(1)} GB`);
    if (m.vram_gb != null && Number(m.vram_gb) > 0) metaParts.push(`${Number(m.vram_gb).toFixed(1)} GB VRAM`);
    if (stateStr === 'loading') metaParts.push('Loading...');
    else if (stateStr === 'stopping') metaParts.push('Stopping...');
    else if (stateStr === 'error') metaParts.push(`Error: ${m.error || 'failed'}`);

    const pills = [];
    if (m.category) pills.push(`<span class="provider-tag">${safeEscape(m.category)}</span>`);
    if (m.has_mmproj) pills.push('<span class="badge rust">mmproj</span>');
    if (m.paseo_active) pills.push('<span class="badge warn">Active Lane</span>');
    if (stateStr === 'error') pills.push('<span class="badge crit">Error</span>');

    return `
      <div class="model-toggle-card ${isChecked ? 'loaded' : ''}">
        <div class="model-toggle-info">
          <div class="model-toggle-name">${safeEscape(m.name || m.id)}</div>
          <div class="model-toggle-meta">${safeEscape(metaParts.join(' · ') || 'Idle')}</div>
          ${pills.length ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px;">${pills.join('')}</div>` : ''}
        </div>
        <label class="toggle-switch">
          <input type="checkbox" ${isChecked ? 'checked' : ''} ${isBusy ? 'disabled' : ''} data-host="${safeEscape(hostId)}" data-backend="${safeEscape(backend)}" data-model="${safeEscape(m.id)}" onchange="window.LocalModels.onModelToggle(this)">
          <span class="toggle-slider"></span>
        </label>
      </div>
    `;
  }

  function openSwapModal({ title, message, items, confirmLabel, onConfirm }) {
    const modal = document.getElementById('vramSwapModal');
    if (!modal) return;
    const titleEl = document.getElementById('swapModalTitle');
    const msgEl = document.getElementById('swapModalMessage');
    const listEl = document.getElementById('swapModalList');
    const confirmBtn = document.getElementById('swapModalConfirm');

    if (titleEl) titleEl.textContent = title || 'Confirm VRAM Swap';
    if (msgEl) msgEl.textContent = message || '';
    if (confirmBtn) confirmBtn.textContent = confirmLabel || 'Unload & Swap';
    if (listEl) {
      listEl.innerHTML = (items || []).map((txt) => `<div class="swap-modal-item">${safeEscape(txt)}</div>`).join('');
    }
    lmState.pendingConfirmAction = onConfirm || null;
    modal.style.display = 'flex';
  }

  function closeSwapModal() {
    const modal = document.getElementById('vramSwapModal');
    if (modal) modal.style.display = 'none';
    lmState.pendingConfirmAction = null;
  }

  async function sendModelToggle(payload) {
    try {
      const res = await apiFetch('/api/local-models/toggle', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await res.json().catch(() => ({}));

      if (res.status === 202) {
        notify(d.obs_warning ? `Loading ${payload.model_id} (OBS active)` : `Loading ${payload.model_id}...`);
        schedulePoll(true);
        refresh(false);
        return;
      }

      if (res.status === 409) {
        if (d.code === 'vram_conflict') {
          const conflicts = Array.isArray(d.conflicting_models) ? d.conflicting_models : [];
          const items = conflicts.map((c) => `${c.model_id} (${c.backend}${c.vram_gb ? `, ${c.vram_gb} GB` : ''})`);
          if (d.free_vram_mb != null) {
            items.push(`Free VRAM: ${(Number(d.free_vram_mb) / 1024).toFixed(1)} GB`);
          }
          openSwapModal({
            title: 'VRAM Conflict — 1-Tap Swap',
            message: d.warning || 'Unload conflicting models to free GPU VRAM?',
            items,
            confirmLabel: 'Unload & Swap',
            onConfirm: () => sendModelToggle({ ...payload, force_swap: true }),
          });
          refresh(false);
          return;
        }
        if (d.code === 'paseo_active') {
          openSwapModal({
            title: 'Active Local AI Lane',
            message: d.warning || 'This model backs an active local AI lane. Stop it anyway?',
            items: [`${payload.model_id} (${payload.backend})`],
            confirmLabel: 'Stop Model',
            onConfirm: () => sendModelToggle({ ...payload, confirm_paseo: true }),
          });
          refresh(false);
          return;
        }
        if (d.code === 'game_active') {
          notify(`Game Mode active (${d.game || 'game running'}) — model start blocked`);
          refresh(false);
          return;
        }
      }

      if (res.status === 403) {
        notify(d.error || 'Configure API token in Settings to manage local models');
        refresh(false);
        return;
      }

      if (!res.ok) {
        notify(d.error || `Failed to toggle ${payload.model_id}`);
      } else {
        notify(payload.action === 'off' ? `Unloaded ${payload.model_id}` : `${payload.model_id} ready`);
      }
      refresh(false);
    } catch (e) {
      notify('Failed to toggle model');
      refresh(false);
    }
  }

  async function sendDaemonToggle(payload) {
    try {
      const res = await apiFetch('/api/local-models/daemon', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await res.json().catch(() => ({}));

      if (res.status === 409 && d.code === 'paseo_active') {
        openSwapModal({
          title: 'Active Local AI Lane',
          message: d.warning || 'This daemon backs an active local AI lane. Stop it anyway?',
          items: [`${payload.backend} on ${payload.host_id}`],
          confirmLabel: 'Stop Daemon',
          onConfirm: () => sendDaemonToggle({ ...payload, confirm_paseo: true }),
        });
        refresh(false);
        return;
      }
      if (res.status === 409 && d.code === 'game_active') {
        notify(`Game Mode active (${d.game || 'game running'}) — daemon start blocked`);
        refresh(false);
        return;
      }
      if (res.status === 403) {
        notify(d.error || 'Configure API token in Settings to control daemons');
        refresh(false);
        return;
      }
      if (!res.ok) {
        notify(d.error || `Failed to switch ${payload.backend}`);
      } else {
        notify(d.note || `${payload.backend} ${payload.action === 'on' ? 'started' : 'stopped'}`);
      }
      setTimeout(() => refresh(false), 600);
    } catch (e) {
      notify('Daemon toggle failed');
      refresh(false);
    }
  }

  function onModelToggle(inputEl) {
    if (!inputEl) return;
    const payload = {
      host_id: inputEl.dataset.host || '',
      backend: inputEl.dataset.backend || '',
      model_id: inputEl.dataset.model || '',
      action: inputEl.checked ? 'on' : 'off',
    };
    sendModelToggle(payload);
  }

  function onDaemonToggle(inputEl) {
    if (!inputEl) return;
    const payload = {
      host_id: inputEl.dataset.host || '',
      backend: inputEl.dataset.backend || 'ollama',
      action: inputEl.checked ? 'on' : 'off',
    };
    sendDaemonToggle(payload);
  }

  async function runPrep(mode) {
    const endpoint = mode === 'obs' ? '/api/prep/obs' : '/api/prep/gaming';
    const label = mode === 'obs' ? 'OBS' : 'Gaming';
    const statusEl = document.getElementById('prepStatusText');
    const btns = ['btnPrepGaming', 'btnPrepObs', 'ctrlPrepGaming', 'ctrlPrepObs']
      .map((id) => document.getElementById(id))
      .filter(Boolean);
    btns.forEach((b) => { b.disabled = true; });
    if (statusEl) statusEl.textContent = `Prepping for ${label}...`;

    try {
      const res = await apiFetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const d = await res.json().catch(() => ({}));
      if (res.status === 403) {
        const msg = d.error || 'Configure API token in Settings to run Prep actions.';
        if (statusEl) statusEl.textContent = msg;
        notify(msg);
        return;
      }
      if (!res.ok) {
        const msg = d.error || `Prep for ${label} failed`;
        if (statusEl) statusEl.textContent = msg;
        notify(msg);
        return;
      }

      const freedMb = Number(d.vram_freed_mb || 0);
      const freedText = freedMb >= 1024 ? `${(freedMb / 1024).toFixed(1)} GB` : `${Math.round(freedMb)} MB`;
      let summary = `${label} prep done — freed ${freedText} VRAM`;
      if (mode === 'obs') {
        const passText = d.pass ? 'PASS' : 'LOW VRAM';
        const freeAfter = d.vram_after?.free_mb != null ? ` (${(Number(d.vram_after.free_mb) / 1024).toFixed(1)} GB free)` : '';
        summary = `OBS prep: ${passText}${freeAfter} · freed ${freedText}`;
      }
      if (statusEl) statusEl.textContent = summary;
      notify(summary);
      if (isLocalAiVisible()) refresh(false);
    } catch (e) {
      if (statusEl) statusEl.textContent = `Prep for ${label} failed`;
      notify(`Prep for ${label} failed`);
    } finally {
      btns.forEach((b) => { b.disabled = false; });
    }
  }

  function bindLocalModelsEvents() {
    document.getElementById('btnPrepGaming')?.addEventListener('click', () => runPrep('gaming'));
    document.getElementById('btnPrepObs')?.addEventListener('click', () => runPrep('obs'));
    document.getElementById('ctrlPrepGaming')?.addEventListener('click', () => runPrep('gaming'));
    document.getElementById('ctrlPrepObs')?.addEventListener('click', () => runPrep('obs'));

    document.getElementById('swapModalCancel')?.addEventListener('click', () => {
      closeSwapModal();
      refresh(false);
    });
    document.getElementById('swapModalConfirm')?.addEventListener('click', () => {
      const fn = lmState.pendingConfirmAction;
      closeSwapModal();
      if (typeof fn === 'function') fn();
    });

    const swapOverlay = document.getElementById('vramSwapModal');
    if (swapOverlay) {
      swapOverlay.addEventListener('click', (e) => {
        if (e.target === swapOverlay) {
          closeSwapModal();
          refresh(false);
        }
      });
    }
  }

  window.LocalModels = {
    refresh,
    startPolling,
    stopPolling,
    runPrep,
    onModelToggle,
    onDaemonToggle,
  };

  document.addEventListener('DOMContentLoaded', bindLocalModelsEvents);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && isLocalAiVisible()) refresh(false);
  });
})();
