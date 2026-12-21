const agenda = window.Capacitor?.Plugins?.Agenda;
const cal = id => document.getElementById('cal' + id);
let selectedDate;
let calendarRequest = 0;

function showDays(days, source) {
  const dates = Array.from({length:14}, (_, i) => {
    const d = new Date();
    d.setHours(12,0,0,0);
    d.setDate(d.getDate()+i);
    return d;
  });
  const key = d => [d.getFullYear(), d.getMonth()+1, d.getDate()].map(n => String(n).padStart(2,'0')).join('-');
  const chosen = dates.find(d => key(d) === selectedDate) || dates[0];
  selectedDate = key(chosen);
  cal('Month').textContent = chosen.toLocaleDateString('en-GB',{month:'long', year:'numeric'});
  cal('Source').textContent = source;
  cal('Days').replaceChildren(...dates.map(d => {
    const button = document.createElement('button');
    const date = key(d);
    button.textContent = d.toLocaleDateString('en-GB',{weekday:'short'})+'\n'+d.getDate();
    button.setAttribute('aria-pressed',date === selectedDate);
    button.setAttribute('aria-label',d.toDateString()+', '+(days[date]?.length ?? 'unknown')+' events');
    button.classList.toggle('busy',!!days[date]?.length);
    button.onclick = () => {
      selectedDate = date;
      showDays(days,source);
      cal('Days').children[dates.indexOf(d)].focus({preventScroll:true});
    };
    return button;
  }));
  cal('Date').textContent = (chosen === dates[0] ? 'Today \u00b7 ' : '') +
    chosen.toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'short'});
  const list = cal('Events');
  list.replaceChildren();
  const entries = days[selectedDate];
  if (!entries?.length) list.textContent = entries ? 'No events' : 'This date has not synced yet.';
  for (const entry of entries || []) {
    const row = document.createElement('p');
    const time = document.createElement('b');
    time.textContent = entry.time;
    row.append(time,document.createTextNode(entry.title));
    list.append(row);
  }
}

async function loadCalendar(ask=false) {
  const request = ++calendarRequest;
  cal('Allow').hidden = true;
  try {
    let data;
    if (agenda) data = await agenda.events({ask});
    else {
      const res = await apiFetch('/api/calendar');
      data = await res.json();
      if (!res.ok) throw new Error(data.error || 'Calendar unavailable');
    }
    if (request === calendarRequest) showDays(data.days, agenda ? 'On this phone \u00b7 Visible calendars' :
      'Desktop calendar \u00b7 Cache updated '+new Date(data.updated).toLocaleString('en-GB'));
  } catch (error) {
    if (request !== calendarRequest) return;
    cal('Days').replaceChildren();
    cal('Month').textContent = 'Calendar';
    cal('Date').textContent = '';
    cal('Source').textContent = '';
    cal('Events').textContent = agenda ? 'Allow read access to show your phone calendars here and on your home screen. If blocked, enable Calendar in Android app settings.' : error.message;
    cal('Allow').hidden = !agenda;
  }
}

cal('Allow').onclick = () => loadCalendar(true);
async function openAgenda() {
  const launch = await agenda.launchDate();
  if (launch.date) {
    selectedDate = launch.date;
    closeSettingsModal();
    switchScreen('Calendar');
  }
}
if (agenda) {
  window.addEventListener('openagenda',openAgenda);
  openAgenda();
}
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state.activeScreen === 'Calendar') loadCalendar();
});
