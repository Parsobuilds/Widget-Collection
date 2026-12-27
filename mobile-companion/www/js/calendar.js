/**
 * Calendar & Agenda View (Capacitor Agenda Plugin + Desktop Read-Only Fallback)
 * Supports 14-Day Fortnight & Month views, calendar filter chips, rich event cards,
 * full native CRUD with Agenda.openNative fallback, and Task/Goal time-blocking.
 */

(() => {
  const agenda = window.Capacitor?.Plugins?.Agenda;
  const cal = (id) => document.getElementById('cal' + id);

  const calState = {
    viewMode: 'fortnight', // 'fortnight' | 'month'
    anchorDate: midnightLocal(new Date()),
    selectedDate: dateKey(new Date()),
    calendars: [],
    hiddenCalendarIds: new Set(),
    days: {},
    sourceLabel: '',
    canWrite: false,
    requestSeq: 0,
    editingEvent: null,
  };

  function midnightLocal(d) {
    const c = new Date(d.getTime());
    c.setHours(12, 0, 0, 0);
    return c;
  }

  function dateKey(d) {
    return [d.getFullYear(), d.getMonth() + 1, d.getDate()]
      .map((n) => String(n).padStart(2, '0'))
      .join('-');
  }

  function parseDateKey(key) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(key || '').trim());
    if (!m) return midnightLocal(new Date());
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0, 0);
  }

  function toDatetimeLocalValue(ms) {
    const d = new Date(ms);
    const pad = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function buildPeriodDates() {
    if (calState.viewMode === 'month') {
      const year = calState.anchorDate.getFullYear();
      const month = calState.anchorDate.getMonth();
      const firstOfMonth = new Date(year, month, 1, 12, 0, 0, 0);
      const lastOfMonth = new Date(year, month + 1, 0, 12, 0, 0, 0);
      // Monday-start grid
      const startOffset = (firstOfMonth.getDay() + 6) % 7;
      const gridStart = new Date(firstOfMonth.getTime());
      gridStart.setDate(gridStart.getDate() - startOffset);
      const totalDays = startOffset + lastOfMonth.getDate();
      const cellCount = Math.min(42, Math.ceil(totalDays / 7) * 7);
      const dates = [];
      for (let i = 0; i < cellCount; i++) {
        const d = new Date(gridStart.getTime());
        d.setDate(d.getDate() + i);
        dates.push(d);
      }
      return {
        dates,
        startDate: dateKey(dates[0]),
        daysCount: dates.length,
        monthRef: firstOfMonth,
      };
    }

    const dates = [];
    for (let i = 0; i < 14; i++) {
      const d = new Date(calState.anchorDate.getTime());
      d.setDate(d.getDate() + i);
      dates.push(d);
    }
    return {
      dates,
      startDate: dateKey(dates[0]),
      daysCount: 14,
      monthRef: dates[0],
    };
  }

  function getFilteredEntries(key) {
    const raw = calState.days[key];
    if (!Array.isArray(raw)) return raw;
    if (!calState.hiddenCalendarIds.size) return raw;
    return raw.filter((ev) => ev.calendarId == null || !calState.hiddenCalendarIds.has(String(ev.calendarId)));
  }

  function renderCalendarFilters() {
    const bar = cal('FilterBar');
    if (!bar) return;
    bar.replaceChildren();
    if (!calState.calendars.length) return;

    for (const c of calState.calendars) {
      const idStr = String(c.id);
      const isActive = !calState.hiddenCalendarIds.has(idStr);
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'cal-filter-chip' + (isActive ? ' active' : '');
      const dot = document.createElement('span');
      dot.style.cssText = `display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:${c.color || '#E0662B'};`;
      chip.append(dot, document.createTextNode(c.name || 'Calendar'));
      chip.onclick = () => {
        if (calState.hiddenCalendarIds.has(idStr)) calState.hiddenCalendarIds.delete(idStr);
        else calState.hiddenCalendarIds.add(idStr);
        renderCalendarFilters();
        renderCalendarGrid();
      };
      bar.append(chip);
    }
  }

  function renderCalendarGrid() {
    const period = buildPeriodDates();
    const todayStr = dateKey(new Date());
    const chosen = period.dates.find((d) => dateKey(d) === calState.selectedDate) || period.dates[0];
    calState.selectedDate = dateKey(chosen);

    const monthEl = cal('Month');
    if (monthEl) {
      const ref = calState.viewMode === 'month' ? period.monthRef : chosen;
      monthEl.textContent = ref.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' });
    }
    const sourceEl = cal('Source');
    if (sourceEl) sourceEl.textContent = calState.sourceLabel;

    const daysEl = cal('Days');
    if (daysEl) {
      const activeMonth = period.monthRef.getMonth();
      daysEl.replaceChildren(...period.dates.map((d) => {
        const button = document.createElement('button');
        const key = dateKey(d);
        const entries = getFilteredEntries(key);
        const isToday = key === todayStr;
        const isOutMonth = calState.viewMode === 'month' && d.getMonth() !== activeMonth;
        button.type = 'button';
        button.textContent = d.toLocaleDateString('en-GB', { weekday: 'short' }) + '\n' + d.getDate();
        button.setAttribute('aria-pressed', key === calState.selectedDate ? 'true' : 'false');
        button.setAttribute('aria-label', d.toDateString() + ', ' + (Array.isArray(entries) ? entries.length : 'unknown') + ' events');
        button.classList.toggle('busy', Array.isArray(entries) && entries.length > 0);
        button.classList.toggle('today', isToday);
        if (isOutMonth) button.style.opacity = '0.45';
        button.onclick = () => {
          calState.selectedDate = key;
          renderCalendarGrid();
        };
        return button;
      }));
    }

    const dateHeading = cal('Date');
    if (dateHeading) {
      dateHeading.textContent = (calState.selectedDate === todayStr ? 'Today \u00b7 ' : '')
        + chosen.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'short' });
    }

    renderDayEvents(calState.selectedDate);
  }

  function renderDayEvents(key) {
    const list = cal('Events');
    if (!list) return;
    list.replaceChildren();
    const entries = getFilteredEntries(key);
    if (!entries?.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.textContent = Array.isArray(entries) ? 'No events' : 'This date has not synced yet.';
      list.append(empty);
      return;
    }

    for (const entry of entries) {
      const row = document.createElement('div');
      row.className = 'cal-event-row';
      row.style.cursor = agenda ? 'pointer' : 'default';

      const timeCol = document.createElement('div');
      const dot = document.createElement('span');
      dot.style.cssText = `display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;background:${entry.color || '#E0662B'};vertical-align:middle;`;
      const timeEl = document.createElement('b');
      let timeText = entry.time || '';
      if (!entry.allDay && entry.endTime && timeText && timeText !== 'All day' && timeText !== 'Ongoing') {
        timeText = `${timeText}–${entry.endTime}`;
      }
      timeEl.textContent = timeText;
      timeCol.append(dot, timeEl);

      const detailCol = document.createElement('div');
      const titleEl = document.createElement('div');
      titleEl.style.fontWeight = '700';
      titleEl.textContent = entry.title || 'Busy';
      detailCol.append(titleEl);

      if (entry.calendarName) {
        const calMeta = document.createElement('div');
        calMeta.style.cssText = 'font-size:11px;color:var(--text-muted);margin-top:2px;';
        calMeta.textContent = entry.calendarName;
        detailCol.append(calMeta);
      }

      if (entry.location) {
        const locWrap = document.createElement('div');
        locWrap.style.cssText = 'font-size:11px;margin-top:3px;';
        const link = document.createElement('a');
        link.href = `https://maps.google.com/?q=${encodeURIComponent(entry.location)}`;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.style.cssText = 'color:var(--accent-rim);text-decoration:underline;';
        link.textContent = entry.location;
        link.onclick = (e) => e.stopPropagation();
        locWrap.append(link);
        detailCol.append(locWrap);
      }

      if (entry.description) {
        const desc = document.createElement('div');
        desc.style.cssText = 'font-size:11px;color:var(--text-label);margin-top:3px;';
        const preview = String(entry.description).trim();
        desc.textContent = preview.length > 140 ? preview.slice(0, 137) + '...' : preview;
        detailCol.append(desc);
      }

      row.append(timeCol, detailCol);
      if (agenda) {
        row.onclick = () => openEventModal(entry);
      }
      list.append(row);
    }
  }

  async function refreshCalendarList(ask = false) {
    if (!agenda || typeof agenda.listCalendars !== 'function') return;
    try {
      const res = await agenda.listCalendars({ ask });
      calState.calendars = Array.isArray(res?.calendars) ? res.calendars : [];
      renderCalendarFilters();
    } catch (e) {}
  }

  async function loadCalendar(ask = false) {
    const request = ++calState.requestSeq;
    const allowBtn = cal('Allow');
    if (allowBtn) allowBtn.hidden = true;
    const period = buildPeriodDates();

    try {
      let data;
      if (agenda) {
        data = await agenda.events({
          ask,
          startDate: period.startDate,
          days: period.daysCount,
        });
        calState.canWrite = Boolean(data?.canWrite);
        await refreshCalendarList(false);
        calState.sourceLabel = 'On this phone \u00b7 Visible calendars';
      } else {
        const res = await apiFetch('/api/calendar');
        data = await res.json();
        if (!res.ok) throw new Error(data.error || 'Calendar unavailable');
        calState.canWrite = false;
        const updatedText = data.updated ? new Date(data.updated).toLocaleString('en-GB') : '--';
        calState.sourceLabel = `Desktop calendar (read-only) \u00b7 Cache updated ${updatedText}`;
      }
      if (request === calState.requestSeq) {
        calState.days = data?.days || {};
        renderCalendarGrid();
      }
    } catch (error) {
      if (request !== calState.requestSeq) return;
      cal('Days')?.replaceChildren();
      const monthEl = cal('Month');
      if (monthEl) monthEl.textContent = 'Calendar';
      const dateEl = cal('Date');
      if (dateEl) dateEl.textContent = '';
      const srcEl = cal('Source');
      if (srcEl) srcEl.textContent = '';
      const evEl = cal('Events');
      if (evEl) {
        evEl.textContent = agenda
          ? 'Allow read access to show your phone calendars here and on your home screen. If blocked, enable Calendar in Android app settings.'
          : (error?.message || 'Calendar unavailable');
      }
      if (allowBtn) allowBtn.hidden = !agenda;
    }
  }

  function populateCalendarSelect(selectedCalId) {
    const sel = document.getElementById('calFormCalendar');
    if (!sel) return;
    sel.replaceChildren();
    if (!calState.calendars.length) {
      const opt = document.createElement('option');
      opt.value = '';
      opt.textContent = 'Primary Calendar';
      sel.append(opt);
      return;
    }
    const writable = calState.calendars.filter((c) => c.writable);
    const list = writable.length ? writable : calState.calendars;
    for (const c of list) {
      const opt = document.createElement('option');
      opt.value = String(c.id);
      opt.textContent = c.writable ? (c.name || 'Calendar') : `${c.name || 'Calendar'} (Read-only)`;
      sel.append(opt);
    }
    if (selectedCalId != null && [...sel.options].some((o) => o.value === String(selectedCalId))) {
      sel.value = String(selectedCalId);
    } else {
      const primary = list.find((c) => c.isPrimary) || list[0];
      if (primary) sel.value = String(primary.id);
    }
  }

  function openEventModal(eventOrPrefill = null) {
    const modal = document.getElementById('calEventModal');
    if (!modal) return;
    const isExisting = Boolean(eventOrPrefill && eventOrPrefill.eventId);
    calState.editingEvent = isExisting ? eventOrPrefill : null;

    const baseDate = parseDateKey(calState.selectedDate);
    const now = new Date();
    const defaultStart = new Date(baseDate.getFullYear(), baseDate.getMonth(), baseDate.getDate(), Math.min(22, now.getHours() + 1), 0, 0, 0);
    const defaultEnd = new Date(defaultStart.getTime() + 3600000);

    const beginMs = isExisting && eventOrPrefill.beginMs ? Number(eventOrPrefill.beginMs) : defaultStart.getTime();
    const endMs = isExisting && eventOrPrefill.endMs ? Number(eventOrPrefill.endMs) : defaultEnd.getTime();

    populateCalendarSelect(eventOrPrefill?.calendarId);

    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.value = val ?? '';
    };
    setVal('calFormId', isExisting ? String(eventOrPrefill.eventId) : '');
    setVal('calFormTitle', eventOrPrefill?.title || '');
    setVal('calFormStart', toDatetimeLocalValue(beginMs));
    setVal('calFormEnd', toDatetimeLocalValue(endMs));
    setVal('calFormLocation', eventOrPrefill?.location || '');
    setVal('calFormDesc', eventOrPrefill?.description || '');

    const allDayCb = document.getElementById('calFormAllDay');
    if (allDayCb) allDayCb.checked = Boolean(eventOrPrefill?.allDay);

    const delBtn = document.getElementById('calFormDelete');
    if (delBtn) delBtn.style.display = isExisting && agenda ? 'inline-flex' : 'none';

    const nativeBtn = document.getElementById('calFormOpenNative');
    if (nativeBtn) nativeBtn.style.display = agenda ? 'inline-flex' : 'none';

    modal.style.display = 'flex';
  }

  function closeEventModal() {
    const modal = document.getElementById('calEventModal');
    if (modal) modal.style.display = 'none';
    calState.editingEvent = null;
  }

  function readModalEventPayload() {
    const idRaw = (document.getElementById('calFormId')?.value || '').trim();
    const calRaw = (document.getElementById('calFormCalendar')?.value || '').trim();
    const title = (document.getElementById('calFormTitle')?.value || '').trim();
    const allDay = Boolean(document.getElementById('calFormAllDay')?.checked);
    const startStr = document.getElementById('calFormStart')?.value || '';
    const endStr = document.getElementById('calFormEnd')?.value || '';
    const location = (document.getElementById('calFormLocation')?.value || '').trim();
    const description = (document.getElementById('calFormDesc')?.value || '').trim();

    const beginMs = startStr ? new Date(startStr).getTime() : NaN;
    let endMs = endStr ? new Date(endStr).getTime() : NaN;
    if (!Number.isFinite(endMs) || endMs <= beginMs) {
      endMs = allDay ? beginMs + 86400000 : beginMs + 3600000;
    }

    const payload = {
      title,
      allDay,
      beginMs,
      endMs,
      location,
      description,
    };
    if (calRaw && Number.isFinite(Number(calRaw))) payload.calendarId = Number(calRaw);
    if (idRaw && Number.isFinite(Number(idRaw))) payload.eventId = Number(idRaw);
    return payload;
  }

  async function openInNativeCalendar(payload) {
    if (!agenda || typeof agenda.openNative !== 'function') {
      if (typeof showToast === 'function') showToast('Native calendar is only available in the Android app');
      return;
    }
    const mode = payload.eventId ? 'edit' : 'insert';
    try {
      await agenda.openNative({
        mode,
        eventId: payload.eventId,
        title: payload.title,
        beginMs: Number.isFinite(payload.beginMs) ? payload.beginMs : undefined,
        endMs: Number.isFinite(payload.endMs) ? payload.endMs : undefined,
        allDay: payload.allDay,
        location: payload.location,
        description: payload.description,
      });
      closeEventModal();
    } catch (e) {
      if (typeof showToast === 'function') showToast(e?.message || 'Unable to open native calendar');
    }
  }

  async function saveEventFromModal() {
    const payload = readModalEventPayload();
    if (!payload.title) {
      if (typeof showToast === 'function') showToast('Event title is required');
      return;
    }
    if (!Number.isFinite(payload.beginMs)) {
      if (typeof showToast === 'function') showToast('Valid start time is required');
      return;
    }
    if (!agenda) {
      if (typeof showToast === 'function') showToast('Browser mode is read-only — use the Android app to create or edit events.');
      return;
    }

    const selectedCal = calState.calendars.find((c) => String(c.id) === String(payload.calendarId));
    if (selectedCal && selectedCal.writable === false) {
      if (typeof showToast === 'function') showToast('Calendar is read-only — opening native calendar...');
      await openInNativeCalendar(payload);
      return;
    }
    if (calState.editingEvent && calState.editingEvent.writable === false) {
      if (typeof showToast === 'function') showToast('Event calendar is read-only — opening native calendar...');
      await openInNativeCalendar(payload);
      return;
    }

    try {
      if (payload.eventId) {
        await agenda.updateEvent({
          eventId: payload.eventId,
          calendarId: payload.calendarId,
          title: payload.title,
          allDay: payload.allDay,
          beginMs: payload.beginMs,
          endMs: payload.endMs,
          location: payload.location,
          description: payload.description,
        });
        if (typeof showToast === 'function') showToast('Event updated');
      } else {
        await agenda.createEvent({
          calendarId: payload.calendarId,
          title: payload.title,
          allDay: payload.allDay,
          beginMs: payload.beginMs,
          endMs: payload.endMs,
          location: payload.location,
          description: payload.description,
        });
        if (typeof showToast === 'function') showToast('Event created');
      }
      closeEventModal();
      await loadCalendar(false);
    } catch (e) {
      const msg = String(e?.message || 'Failed to save event');
      if (/write|permission|writable|read-only/i.test(msg)) {
        if (typeof showToast === 'function') showToast('Write access unavailable — opening native calendar');
        await openInNativeCalendar(payload);
      } else if (typeof showToast === 'function') {
        showToast(msg);
      }
    }
  }

  async function deleteEventFromModal() {
    const idRaw = (document.getElementById('calFormId')?.value || '').trim();
    if (!idRaw || !agenda) return;
    if (!confirm('Delete this calendar event?')) return;
    try {
      await agenda.deleteEvent({ eventId: Number(idRaw) });
      closeEventModal();
      if (typeof showToast === 'function') showToast('Event deleted');
      await loadCalendar(false);
    } catch (e) {
      if (typeof showToast === 'function') showToast(e?.message || 'Failed to delete event');
    }
  }

  function setViewMode(mode) {
    calState.viewMode = mode === 'month' ? 'month' : 'fortnight';
    cal('ViewFortnight')?.classList.toggle('active', calState.viewMode === 'fortnight');
    cal('ViewMonth')?.classList.toggle('active', calState.viewMode === 'month');
    if (calState.viewMode === 'month') {
      const d = parseDateKey(calState.selectedDate);
      calState.anchorDate = new Date(d.getFullYear(), d.getMonth(), 1, 12, 0, 0, 0);
    } else {
      calState.anchorDate = parseDateKey(calState.selectedDate);
    }
    loadCalendar(false);
  }

  function shiftPeriod(dir) {
    if (calState.viewMode === 'month') {
      calState.anchorDate = new Date(
        calState.anchorDate.getFullYear(),
        calState.anchorDate.getMonth() + dir,
        1,
        12, 0, 0, 0
      );
      calState.selectedDate = dateKey(calState.anchorDate);
    } else {
      const next = new Date(calState.anchorDate.getTime());
      next.setDate(next.getDate() + dir * 14);
      calState.anchorDate = next;
      calState.selectedDate = dateKey(next);
    }
    loadCalendar(false);
  }

  function goToday() {
    const now = midnightLocal(new Date());
    calState.selectedDate = dateKey(now);
    calState.anchorDate = calState.viewMode === 'month'
      ? new Date(now.getFullYear(), now.getMonth(), 1, 12, 0, 0, 0)
      : now;
    loadCalendar(false);
  }

  function selectDate(isoDate) {
    if (!isoDate) return;
    const parsed = parseDateKey(isoDate);
    calState.selectedDate = dateKey(parsed);
    calState.anchorDate = calState.viewMode === 'month'
      ? new Date(parsed.getFullYear(), parsed.getMonth(), 1, 12, 0, 0, 0)
      : parsed;
    loadCalendar(false);
  }

  async function openAgenda() {
    if (!agenda || typeof agenda.launchDate !== 'function') return;
    try {
      const launch = await agenda.launchDate();
      if (!launch || (!launch.action && !launch.date)) return;
      if (launch.date) {
        const parsed = parseDateKey(launch.date);
        calState.selectedDate = dateKey(parsed);
        calState.anchorDate = parsed;
      }
      if (typeof closeSettingsModal === 'function') closeSettingsModal();
      if (typeof switchScreen === 'function') switchScreen('Calendar');
      if (launch.action === 'agenda_add') {
        await loadCalendar(false);
        openEventModal({ title: '', description: '' });
      }
    } catch (e) {}
  }

  function bindCalendarEvents() {
    cal('Allow')?.addEventListener('click', () => loadCalendar(true));
    cal('PrevBtn')?.addEventListener('click', () => shiftPeriod(-1));
    cal('NextBtn')?.addEventListener('click', () => shiftPeriod(1));
    cal('TodayBtn')?.addEventListener('click', goToday);
    cal('ViewFortnight')?.addEventListener('click', () => setViewMode('fortnight'));
    cal('ViewMonth')?.addEventListener('click', () => setViewMode('month'));
    cal('AddBtn')?.addEventListener('click', () => openEventModal(null));

    document.getElementById('calFormCancel')?.addEventListener('click', closeEventModal);
    document.getElementById('calFormSave')?.addEventListener('click', saveEventFromModal);
    document.getElementById('calFormDelete')?.addEventListener('click', deleteEventFromModal);
    document.getElementById('calFormOpenNative')?.addEventListener('click', () => {
      openInNativeCalendar(readModalEventPayload());
    });

    const modal = document.getElementById('calEventModal');
    if (modal) {
      modal.addEventListener('click', (e) => {
        if (e.target === modal) closeEventModal();
      });
    }
  }

  window.loadCalendar = loadCalendar;
  window.CalendarView = { loadCalendar, selectDate, openEventModal };
  window.openScheduleEvent = ({ title = '', description = '' } = {}) => {
    if (typeof switchScreen === 'function') switchScreen('Calendar');
    openEventModal({ title, description });
  };

  document.addEventListener('DOMContentLoaded', () => {
    bindCalendarEvents();
    if (agenda) {
      window.addEventListener('openagenda', openAgenda);
      openAgenda();
    }
  });

  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && typeof state !== 'undefined' && state.activeScreen === 'Calendar') {
      loadCalendar(false);
    }
  });
})();
