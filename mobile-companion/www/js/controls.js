/**
 * Controls Screen: Shared Wallpapers, Desktop Widget Control Deck, Layout Lock & Keep-Awake
 * Zero hardcoded personal paths or hostnames.
 */

(() => {
  function safeEscape(str) {
    return typeof escapeHtml === 'function' ? escapeHtml(str) : String(str ?? '');
  }

  function notify(msg) {
    if (typeof showToast === 'function') showToast(msg);
  }

  async function loadWallpapers() {
    const sel = document.getElementById('bgImageSelect');
    if (!sel || typeof apiFetch !== 'function') return;
    try {
      const [wpRes, bgRes] = await Promise.all([
        apiFetch('/api/wallpapers'),
        apiFetch('/api/widget-background'),
      ]);
      let wallpapers = [];
      if (wpRes.ok) {
        const raw = await wpRes.json();
        wallpapers = Array.isArray(raw) ? raw : (Array.isArray(raw?.wallpapers) ? raw.wallpapers : []);
      }
      let currentImage = '';
      let currentFit = '';
      if (bgRes.ok) {
        const bg = await bgRes.json();
        currentImage = String(bg?.image_path || '');
        currentFit = String(bg?.fit_mode || '');
      }

      sel.replaceChildren();
      const defOpt = document.createElement('option');
      defOpt.value = '';
      defOpt.textContent = 'Desktop Wallpaper (Default)';
      sel.append(defOpt);

      let matchedCurrent = !currentImage;
      for (const wp of wallpapers) {
        if (!wp || !wp.path) continue;
        const opt = document.createElement('option');
        opt.value = String(wp.path);
        opt.textContent = String(wp.name || wp.path);
        if (opt.value === currentImage) matchedCurrent = true;
        sel.append(opt);
      }

      if (currentImage && !matchedCurrent) {
        const customOpt = document.createElement('option');
        customOpt.value = currentImage;
        const base = currentImage.split(/[\\/]/).pop() || currentImage;
        customOpt.textContent = `${base} (Current)`;
        sel.append(customOpt);
      }
      sel.value = currentImage;

      const fitSel = document.getElementById('bgFitMode');
      if (fitSel && currentFit) fitSel.value = currentFit;
    } catch (e) {}
  }

  async function postBackgroundUpdate(payload, successMsg) {
    if (typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch('/api/widget-background', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) {
        notify(d.error || 'Failed to update background');
        return;
      }
      if (successMsg) notify(successMsg);
    } catch (e) {
      notify('Failed to update background');
    }
  }

  async function loadWidgetDeck() {
    const listEl = document.getElementById('widgetDeckList');
    if (!listEl || typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch('/api/desktop-widgets');
      if (!res.ok) {
        listEl.innerHTML = '<div class="empty-state">Desktop widget controls unavailable</div>';
        return;
      }
      const raw = await res.json();
      const widgets = Array.isArray(raw) ? raw : (Array.isArray(raw?.widgets) ? raw.widgets : []);
      if (!widgets.length) {
        listEl.innerHTML = '<div class="empty-state">No desktop widgets configured</div>';
        return;
      }
      listEl.innerHTML = widgets.map((w) => {
        const wid = String(w.id || '');
        const running = Boolean(w.running);
        const disabled = w.can_control === false ? 'disabled' : '';
        return `
          <div class="widget-deck-row">
            <div class="widget-deck-info">
              <span class="service-dot ${running ? 'ok' : 'down'}"></span>
              <span class="service-name">${safeEscape(w.name || wid)}</span>
            </div>
            <div class="widget-deck-actions">
              <button class="widget-deck-btn" type="button" ${disabled} data-wid="${safeEscape(wid)}" data-act="start" onclick="window.ControlsDeck.controlWidget(this.dataset.wid, this.dataset.act)">Start</button>
              <button class="widget-deck-btn" type="button" ${disabled} data-wid="${safeEscape(wid)}" data-act="stop" onclick="window.ControlsDeck.controlWidget(this.dataset.wid, this.dataset.act)">Stop</button>
              <button class="widget-deck-btn" type="button" ${disabled} data-wid="${safeEscape(wid)}" data-act="restart" onclick="window.ControlsDeck.controlWidget(this.dataset.wid, this.dataset.act)">Restart</button>
            </div>
          </div>
        `;
      }).join('');
    } catch (e) {
      listEl.innerHTML = '<div class="empty-state">Unable to load desktop widgets</div>';
    }
  }

  async function controlWidget(widgetId, action) {
    if (!widgetId || !action || typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch(`/api/desktop-widgets/${encodeURIComponent(widgetId)}/${encodeURIComponent(action)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const d = await res.json().catch(() => ({}));
      if (res.status === 403) {
        notify(d.error || 'Configure API token in Settings to control desktop widgets');
        return;
      }
      if (!res.ok) {
        notify(d.error || `Failed to ${action} ${widgetId}`);
        return;
      }
      notify(`${widgetId}: ${action}ed`);
      setTimeout(loadWidgetDeck, 400);
    } catch (e) {
      notify(`Failed to ${action} ${widgetId}`);
    }
  }

  async function loadLayoutLock() {
    const cb = document.getElementById('toggleLayoutLock');
    if (!cb || typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch('/api/layout-lock');
      if (!res.ok) return;
      const d = await res.json();
      cb.checked = Boolean(d.locked);
      cb.disabled = d.available === false;
    } catch (e) {}
  }

  async function setLayoutLock(locked) {
    if (typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch('/api/layout-lock', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ locked: Boolean(locked) }),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) {
        notify(d.error || 'Failed to update layout lock');
        loadLayoutLock();
        return;
      }
      notify(locked ? 'Desktop layout locked' : 'Desktop layout unlocked');
    } catch (e) {
      notify('Failed to update layout lock');
      loadLayoutLock();
    }
  }

  async function rearrangeLayout() {
    if (typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch('/api/layout-lock/rearrange', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const d = await res.json().catch(() => ({}));
      if (!res.ok) {
        notify(d.error || 'Rearrange unavailable');
        return;
      }
      notify('Opened layout rearrange on PC');
    } catch (e) {
      notify('Failed to open layout rearrange');
    }
  }

  function renderKeepAwake(data) {
    const cb = document.getElementById('toggleKeepAwake');
    const statusEl = document.getElementById('keepAwakeStatus');
    const active = Boolean(data?.active || data?.running);
    const configured = data?.configured !== false;
    if (cb) {
      cb.checked = active;
      cb.disabled = !configured;
    }
    if (statusEl) {
      if (!configured) statusEl.textContent = 'Not configured';
      else statusEl.textContent = active ? 'Keeping PC awake' : 'Normal sleep';
    }
  }

  async function loadKeepAwake() {
    if (typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch('/api/keepawake');
      if (!res.ok) return;
      const d = await res.json();
      renderKeepAwake(d);
    } catch (e) {}
  }

  async function toggleKeepAwake(enabled) {
    if (typeof apiFetch !== 'function') return;
    try {
      const res = await apiFetch('/api/keepawake', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: Boolean(enabled) }),
      });
      const d = await res.json().catch(() => ({}));
      if (res.status === 403) {
        notify(d.error || 'Configure API token in Settings to toggle Keep-Awake');
        loadKeepAwake();
        return;
      }
      if (!res.ok) {
        notify(d.error || 'Failed to update Keep-Awake');
        loadKeepAwake();
        return;
      }
      renderKeepAwake({ ...d, configured: true });
      notify(d.active ? 'Keep-Awake enabled' : 'Keep-Awake disabled');
    } catch (e) {
      notify('Failed to update Keep-Awake');
      loadKeepAwake();
    }
  }

  async function refreshControlsScreen() {
    if (typeof fetchWidgetBackground === 'function') fetchWidgetBackground();
    await Promise.all([
      loadWallpapers(),
      loadWidgetDeck(),
      loadLayoutLock(),
      loadKeepAwake(),
    ]);
  }

  function bindControlsEvents() {
    const bgSelect = document.getElementById('bgImageSelect');
    if (bgSelect) {
      bgSelect.addEventListener('change', () => {
        postBackgroundUpdate({ image_path: bgSelect.value }, bgSelect.value ? 'Background image updated' : 'Cleared background image');
      });
    }

    document.getElementById('btnBgClear')?.addEventListener('click', () => {
      const sel = document.getElementById('bgImageSelect');
      if (sel) sel.value = '';
      postBackgroundUpdate({ image_path: '' }, 'Cleared background image');
    });

    const fitSelect = document.getElementById('bgFitMode');
    if (fitSelect) {
      fitSelect.addEventListener('change', () => {
        postBackgroundUpdate({ fit_mode: fitSelect.value }, 'Updated background fit mode');
      });
    }

    const lockCb = document.getElementById('toggleLayoutLock');
    if (lockCb) {
      lockCb.addEventListener('change', () => setLayoutLock(lockCb.checked));
    }

    document.getElementById('btnRearrangeLayout')?.addEventListener('click', rearrangeLayout);

    const awakeCb = document.getElementById('toggleKeepAwake');
    if (awakeCb) {
      awakeCb.addEventListener('change', () => toggleKeepAwake(awakeCb.checked));
    }
  }

  window.refreshControlsScreen = refreshControlsScreen;
  window.ControlsDeck = {
    refresh: refreshControlsScreen,
    controlWidget,
    loadWallpapers,
    loadWidgetDeck,
    loadLayoutLock,
    loadKeepAwake,
  };

  document.addEventListener('DOMContentLoaded', bindControlsEvents);
})();
