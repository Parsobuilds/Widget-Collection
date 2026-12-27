/**
 * Now Playing Mini-Bar & Full Transport Drawer
 * Polls /api/now-playing every 3s while connected, fetches album art with Bearer token auth
 * (cached by art_etag with object URL cleanup), and dispatches commands to /api/now-playing/command.
 */

(() => {
  const npState = {
    pollTimer: null,
    data: null,
    artEtag: '',
    artObjectUrl: '',
    seeking: false,
    adjustingVolume: false,
  };

  const LOOP_ORDER = ['off', 'track', 'folder'];

  function fmtMs(ms) {
    const totalSec = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    return `${mins}:${String(secs).padStart(2, '0')}`;
  }

  function revokeArtUrl() {
    if (npState.artObjectUrl) {
      try {
        URL.revokeObjectURL(npState.artObjectUrl);
      } catch (e) {}
      npState.artObjectUrl = '';
    }
  }

  function setArtSrc(src) {
    const mini = document.getElementById('npMiniArt');
    const full = document.getElementById('npFullArt');
    if (mini) mini.src = src || '';
    if (full) full.src = src || '';
  }

  async function syncAlbumArt(data) {
    const hasArt = Boolean(data?.has_art);
    const etag = String(data?.art_etag || '');
    if (!hasArt || !etag) {
      if (npState.artEtag) {
        npState.artEtag = '';
        revokeArtUrl();
        setArtSrc('');
      }
      return;
    }
    if (etag === npState.artEtag && npState.artObjectUrl) return;
    if (typeof apiFetch !== 'function') return;

    try {
      const res = await apiFetch('/api/now-playing/art');
      if (!res.ok) {
        npState.artEtag = '';
        revokeArtUrl();
        setArtSrc('');
        return;
      }
      const blob = await res.blob();
      const nextUrl = URL.createObjectURL(blob);
      revokeArtUrl();
      npState.artObjectUrl = nextUrl;
      npState.artEtag = etag;
      setArtSrc(nextUrl);
    } catch (e) {}
  }

  function hideMiniPlayer() {
    const bar = document.getElementById('nowPlayingBar');
    if (bar) bar.style.display = 'none';
    document.body.classList.remove('has-mini-player');
  }

  function showMiniPlayer() {
    const bar = document.getElementById('nowPlayingBar');
    if (bar) bar.style.display = 'flex';
    document.body.classList.add('has-mini-player');
  }

  function renderNowPlaying(data) {
    npState.data = data;
    if (!data || !data.available || (!data.title && data.status === 'idle')) {
      hideMiniPlayer();
      return;
    }

    showMiniPlayer();

    const title = data.title || 'Not Playing';
    const artist = data.artist || '--';
    const album = data.album || '';
    const subText = album ? `${artist} · ${album}` : artist;
    const isPlaying = data.status === 'playing';
    const playGlyph = isPlaying ? '\u23F8' : '\u25B6';

    const miniTitle = document.getElementById('npMiniTitle');
    const miniArtist = document.getElementById('npMiniArtist');
    const miniPlay = document.getElementById('npMiniPlay');
    if (miniTitle) miniTitle.textContent = title;
    if (miniArtist) miniArtist.textContent = artist;
    if (miniPlay) miniPlay.textContent = playGlyph;

    const fullTitle = document.getElementById('npFullTitle');
    const fullSub = document.getElementById('npFullSub');
    const fullPlay = document.getElementById('npPlay');
    if (fullTitle) fullTitle.textContent = title;
    if (fullSub) fullSub.textContent = subText;
    if (fullPlay) fullPlay.textContent = playGlyph;

    const posMs = Math.max(0, Number(data.position_ms) || 0);
    const durMs = Math.max(0, Number(data.duration_ms) || 0);
    const elapsedEl = document.getElementById('npElapsed');
    const durationEl = document.getElementById('npDuration');
    if (elapsedEl) elapsedEl.textContent = fmtMs(posMs);
    if (durationEl) durationEl.textContent = fmtMs(durMs);

    const seekEl = document.getElementById('npSeek');
    if (seekEl && !npState.seeking) {
      seekEl.max = String(durMs || 100);
      seekEl.value = String(Math.min(durMs || 100, posMs));
    }

    const volEl = document.getElementById('npVolume');
    if (volEl && !npState.adjustingVolume && data.volume != null) {
      volEl.value = String(Math.max(0, Math.min(100, Number(data.volume))));
    }

    const shuffleBtn = document.getElementById('npShuffle');
    if (shuffleBtn) shuffleBtn.classList.toggle('active', Boolean(data.shuffle));

    const loopBtn = document.getElementById('npLoop');
    if (loopBtn) {
      const mode = LOOP_ORDER.includes(data.loop_mode) ? data.loop_mode : 'off';
      const labels = { off: 'Loop: Off', track: 'Loop: Track', folder: 'Loop: Folder' };
      loopBtn.textContent = labels[mode];
      loopBtn.classList.toggle('active', mode !== 'off');
    }

    const normBtn = document.getElementById('npNormalize');
    if (normBtn) normBtn.classList.toggle('active', Boolean(data.normalize_volume));

    const lufsInput = document.getElementById('npLufs');
    if (lufsInput && document.activeElement !== lufsInput && data.target_lufs != null) {
      lufsInput.value = String(data.target_lufs);
    }

    syncAlbumArt(data);
  }

  async function pollNowPlaying() {
    if (document.hidden) return;
    if (typeof state === 'undefined' || !state.serverHost || !state.isConnected) return;
    if (typeof apiFetch !== 'function') return;

    try {
      const res = await apiFetch('/api/now-playing');
      if (!res.ok) {
        hideMiniPlayer();
        return;
      }
      const data = await res.json();
      renderNowPlaying(data);
    } catch (e) {}
  }

  async function sendCommand(payload) {
    if (typeof apiFetch !== 'function' || (typeof state !== 'undefined' && !state.serverHost)) return;
    try {
      const res = await apiFetch('/api/now-playing/command', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 403) {
        if (typeof showToast === 'function') showToast(data.error || 'Configure API token in Settings to control playback');
        return;
      }
      if (!res.ok) {
        if (typeof showToast === 'function') showToast(data.error || 'Playback command failed');
        return;
      }
      if (data && typeof data === 'object' && ('status' in data || 'available' in data)) {
        renderNowPlaying({ available: true, ...data });
      } else {
        pollNowPlaying();
      }
    } catch (e) {
      if (typeof showToast === 'function') showToast('Playback command failed');
    }
  }

  function openDrawer() {
    const modal = document.getElementById('nowPlayingModal');
    if (modal) modal.style.display = 'flex';
  }

  function closeDrawer() {
    const modal = document.getElementById('nowPlayingModal');
    if (modal) modal.style.display = 'none';
  }

  function bindNowPlayingEvents() {
    const miniOpen = document.getElementById('npMiniOpen');
    if (miniOpen) {
      miniOpen.addEventListener('click', openDrawer);
      miniOpen.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          openDrawer();
        }
      });
    }

    document.getElementById('npMiniPlay')?.addEventListener('click', (e) => {
      e.stopPropagation();
      sendCommand({ action: 'toggle_play' });
    });
    document.getElementById('npMiniNext')?.addEventListener('click', (e) => {
      e.stopPropagation();
      sendCommand({ action: 'next' });
    });

    document.getElementById('npModalClose')?.addEventListener('click', closeDrawer);
    const modal = document.getElementById('nowPlayingModal');
    if (modal) {
      modal.addEventListener('click', (e) => {
        if (e.target === modal) closeDrawer();
      });
    }

    document.getElementById('npPrev')?.addEventListener('click', () => sendCommand({ action: 'prev' }));
    document.getElementById('npBack10')?.addEventListener('click', () => sendCommand({ action: 'seek_relative', delta_ms: -10000 }));
    document.getElementById('npPlay')?.addEventListener('click', () => sendCommand({ action: 'toggle_play' }));
    document.getElementById('npFwd10')?.addEventListener('click', () => sendCommand({ action: 'seek_relative', delta_ms: 10000 }));
    document.getElementById('npNext')?.addEventListener('click', () => sendCommand({ action: 'next' }));

    const seekEl = document.getElementById('npSeek');
    if (seekEl) {
      seekEl.addEventListener('input', () => {
        npState.seeking = true;
        const el = document.getElementById('npElapsed');
        if (el) el.textContent = fmtMs(seekEl.value);
      });
      seekEl.addEventListener('change', () => {
        npState.seeking = false;
        sendCommand({ action: 'seek', position_ms: Math.round(Number(seekEl.value) || 0) });
      });
    }

    const volEl = document.getElementById('npVolume');
    if (volEl) {
      volEl.addEventListener('input', () => {
        npState.adjustingVolume = true;
      });
      volEl.addEventListener('change', () => {
        npState.adjustingVolume = false;
        sendCommand({ action: 'set_volume', volume: Math.round(Number(volEl.value) || 0) });
      });
    }

    document.getElementById('npShuffle')?.addEventListener('click', () => {
      const next = !(npState.data && npState.data.shuffle);
      sendCommand({ action: 'set_shuffle', enabled: next });
    });

    document.getElementById('npLoop')?.addEventListener('click', () => {
      const cur = (npState.data && npState.data.loop_mode) || 'off';
      const idx = LOOP_ORDER.indexOf(cur);
      const nextMode = LOOP_ORDER[(idx + 1) % LOOP_ORDER.length];
      sendCommand({ action: 'set_loop_mode', mode: nextMode });
    });

    document.getElementById('npNormalize')?.addEventListener('click', () => {
      const next = !(npState.data && npState.data.normalize_volume);
      sendCommand({ action: 'set_normalize_volume', enabled: next });
    });

    const lufsEl = document.getElementById('npLufs');
    if (lufsEl) {
      lufsEl.addEventListener('change', () => {
        const val = parseFloat(lufsEl.value);
        if (Number.isFinite(val)) sendCommand({ action: 'set_target_lufs', lufs: val });
      });
    }

    document.getElementById('npDefaultFolder')?.addEventListener('click', () => {
      sendCommand({ action: 'play_default_folder' });
    });
  }

  function startNowPlayingPolling() {
    if (npState.pollTimer) clearInterval(npState.pollTimer);
    npState.pollTimer = setInterval(pollNowPlaying, 3000);
    setTimeout(pollNowPlaying, 600);
  }

  window.NowPlaying = {
    poll: pollNowPlaying,
    sendCommand,
    openDrawer,
    closeDrawer,
  };

  document.addEventListener('DOMContentLoaded', () => {
    bindNowPlayingEvents();
    startNowPlayingPolling();
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) pollNowPlaying();
  });
})();
