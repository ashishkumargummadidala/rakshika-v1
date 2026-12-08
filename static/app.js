'use strict';
const S = { ready: false, user: null, csrf: '', sms: false, tab: 'sos', mode: 'in', contacts: [], incidents: [],
  timer: null, skew: 0, fix: null, locState: 'unknown', result: null, minutes: 30, listen: null, countdown: null };
const $ = (s) => document.querySelector(s);

// Builds DOM nodes; strings become text nodes, so user data can never inject markup.
function h(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, '');
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c);
  return e;
}
const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
const store = {
  get: (k) => { try { return JSON.parse(localStorage.getItem(k)); } catch { return null; } },
  set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
  del: (k) => { try { localStorage.removeItem(k); } catch {} },
};

async function api(method, path, body) {
  let r;
  try {
    r = await fetch(path, { method, credentials: 'same-origin', body: body ? JSON.stringify(body) : undefined,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': S.csrf } });
  } catch { throw Object.assign(new Error('You appear to be offline'), { offline: true }); }
  const d = await r.json().catch(() => ({}));
  if (d.csrf) S.csrf = d.csrf;
  if (r.status === 401 && S.user) { S.user = null; render(); }
  if (!r.ok) throw Object.assign(new Error(d.error || 'Something went wrong'), { status: r.status });
  return d;
}
const showErr = (form, text) => { form.querySelector('.err').textContent = text || ''; };
const errBox = () => h('p', { class: 'err', role: 'alert' });
const field = (label, name, attrs) => [h('label', { for: name }, label), h('input', { id: name, name, ...attrs })];

// ---------- location ----------
function onFix(p) {
  const first = !S.fix;
  S.fix = { lat: p.coords.latitude, lng: p.coords.longitude, accuracy: p.coords.accuracy, t: Date.now() };
  S.locState = 'ok'; locStatus();
  if (first && S.timer?.status === 'active') pushFix();
}
function startWatch() {
  if (!navigator.geolocation || S.watchId != null) return;
  S.watchId = navigator.geolocation.watchPosition(onFix, (e) => {
    S.locState = e.code === 1 ? 'denied' : 'unavailable'; locStatus();
  }, { enableHighAccuracy: true, maximumAge: 10000, timeout: 20000 });
}
function stopWatch() { if (S.watchId != null) navigator.geolocation.clearWatch(S.watchId); S.watchId = null; }
async function initLocation() {
  try {
    const p = await navigator.permissions.query({ name: 'geolocation' });
    if (p.state === 'granted') startWatch(); else if (p.state === 'denied') S.locState = 'denied';
  } catch { /* permissions API missing: user taps "Enable location" */ }
}
document.addEventListener('visibilitychange', () => {   // don't drain battery in the background
  if (document.hidden) stopWatch(); else if (S.locState === 'ok') startWatch();
});
function getFix() {
  if (S.fix && Date.now() - S.fix.t < 45000) return Promise.resolve(S.fix);
  return new Promise((res) => {
    if (!navigator.geolocation) return res(null);
    navigator.geolocation.getCurrentPosition(
      (p) => { onFix(p); res(S.fix); }, () => res(S.fix && Date.now() - S.fix.t < 300000 ? S.fix : null),
      { enableHighAccuracy: true, timeout: 8000, maximumAge: 15000 });
  });
}
function locStatus() {
  const el = $('#loc'); if (!el) return;
  el.replaceChildren();
  if (S.locState === 'ok' && S.fix) el.append(`Location ready, accurate to about ${Math.round(S.fix.accuracy)} m.`);
  else if (S.locState === 'denied') el.append('Location is blocked in your browser settings. Alerts will go without it.');
  else if (S.locState === 'unavailable') el.append('Location unavailable right now. Alerts will go without it.');
  else el.append('Location is off. ', h('button', { class: 'btn', onclick: () => { S.locState = 'asking'; startWatch(); } }, 'Enable location'));
}
const mapLink = (f) => `https://maps.google.com/?q=${f.lat.toFixed(6)},${f.lng.toFixed(6)}`;
const smsHref = (contacts, text) => 'sms:' + contacts.map((c) => c.phone).join(',') + '?&body=' + encodeURIComponent(text);

// ---------- SOS ----------
function overlay(node) { const o = $('#overlay'); o.replaceChildren(...(node ? [node] : [])); o.hidden = !node; }
function startCountdown() {
  if (S.countdown) return;
  let n = 5; const fixP = getFix();
  const num = h('div', { class: 'count', 'aria-hidden': 'true' }, String(n));
  const finish = (send) => {
    clearInterval(S.countdown); S.countdown = null; overlay(null);
    if (send) sendSos(fixP);
  };
  const cancel = h('button', { class: 'btn primary', onclick: () => finish(false) }, 'Cancel');
  overlay(h('div', { role: 'alertdialog', 'aria-modal': 'true', 'aria-labelledby': 'cd-t' },
    h('h1', { id: 'cd-t' }, 'Sending SOS in'), num, h('p', { class: 'muted' }, 'Tap cancel if this was a mistake.'),
    cancel, h('br'), h('button', { class: 'btn danger', onclick: () => finish(true) }, 'Send now')));
  cancel.focus();
  S.countdown = setInterval(() => { n -= 1; num.textContent = String(n); if (n <= 0) finish(true); }, 1000);
}
async function sendSos(fixP) {
  S.tab = 'sos'; S.result = { pending: true }; render();
  const fix = await fixP, text = 'I need help. Please call me or contact emergency services.';
  const local = text + (fix ? `\nLocation: ${mapLink(fix)}` : '\nLocation: not available');
  try {
    S.result = await api('POST', '/api/sos', fix ? { lat: fix.lat, lng: fix.lng, accuracy: fix.accuracy } : {});
  } catch (e) {
    S.result = { failed: e.message, offline: !!e.offline, contacts: S.contacts, body: local };
  }
  render();
}
function resultCard(r) {
  if (r.pending) return h('div', { class: 'result', role: 'status' }, 'Sending your alert…');
  const contacts = r.contacts || [], body = r.body;
  let title, line;
  if (r.failed) { title = 'No alert was sent'; line = r.offline ? 'You are offline, so nothing reached the server.' : r.failed; }
  else if (!r.total) { title = 'No alert was sent'; line = 'You have no trusted contacts saved.'; }
  else if (r.delivered === r.total) { title = `Alert sent to ${r.total} contact${r.total > 1 ? 's' : ''}`; line = 'Keep going to a safe, public place.'; }
  else if (r.delivered > 0) { title = `Sent to ${r.delivered} of ${r.total} contacts`; line = 'Message the others yourself.'; }
  else { title = 'No message was delivered automatically'; line = 'Use the buttons below so your own phone sends it.'; }
  const ok = !r.failed && r.total && r.delivered === r.total;
  return h('div', { class: 'result', role: 'status' }, h('h3', {}, title), h('p', {}, line),
    h('ul', { class: 'list small' }, (r.results || []).map((x) =>
      h('li', {}, h('div', { class: 'grow' }, h('strong', {}, x.name), h('div', { class: 'muted' }, x.status === 'sent' ? 'Sent' : 'Not sent: ' + x.detail))))),
    h('div', { class: 'row' },
      !ok && contacts.length ? h('a', { class: 'btn primary grow', href: smsHref(contacts, body) }, 'Open SMS app') : null,
      h('a', { class: 'btn danger grow', href: 'tel:112' }, 'Call 112')));
}

// ---------- tools: loud-noise trigger, fake call ----------
async function toggleListen() {
  if (S.listen) return stopListen();
  const status = $('#listen-status');
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } });
    const ctx = new AudioContext(), an = ctx.createAnalyser(), buf = new Float32Array(1024);
    an.fftSize = 1024; ctx.createMediaStreamSource(stream).connect(an);
    let loud = 0, quiet = 0;
    const id = setInterval(() => {
      an.getFloatTimeDomainData(buf);
      const rms = Math.sqrt(buf.reduce((a, v) => a + v * v, 0) / buf.length);
      loud = rms > Number($('#sens').value) ? loud + 1 : 0;
      if (quiet > 0) quiet -= 1;
      if (loud >= 8 && !S.countdown && !quiet) { loud = 0; quiet = 300; startCountdown(); }   // 0.8 s of loud sound; 30 s pause after
    }, 100);
    let lock = null; try { lock = await navigator.wakeLock?.request('screen'); } catch {}
    S.listen = { stream, ctx, id, lock };
  } catch { if (status) status.textContent = 'Microphone access was refused or is unavailable.'; return; }
  render();
}
function stopListen() {
  const l = S.listen; if (!l) return;
  clearInterval(l.id); l.stream.getTracks().forEach((t) => t.stop()); l.ctx.close(); l.lock?.release?.();
  S.listen = null; render();
}
function fakeCall() {
  const name = (store.get('rk_caller') || 'Mom');
  let ring;
  const end = () => { clearInterval(ring); speechSynthesis.cancel(); overlay(null); };
  const beep = () => { try { navigator.vibrate?.([400, 200, 400]); } catch {} };
  beep(); ring = setInterval(beep, 2000);
  overlay(h('div', { role: 'alertdialog', 'aria-modal': 'true', 'aria-labelledby': 'fc-t' },
    h('p', { class: 'muted' }, 'Incoming call'), h('h1', { id: 'fc-t' }, name),
    h('button', { class: 'btn primary', onclick: () => {
      clearInterval(ring);
      ['Hi, where are you right now?', 'Okay. Stay where there are people. I am coming to get you.', 'Send me your location. I will be there in five minutes.']
        .forEach((t) => speechSynthesis.speak(new SpeechSynthesisUtterance(t)));
    } }, 'Accept'), h('br'), h('button', { class: 'btn', onclick: end }, 'End call')));
}

// ---------- views ----------
function authView() {
  const up = S.mode === 'up', f = h('form', { novalidate: true, onsubmit: async (e) => {
    e.preventDefault(); const d = new FormData(f);
    try {
      await api('POST', up ? '/api/register' : '/api/login', { username: d.get('username'), password: d.get('password'),
        adult: d.get('adult') === 'on', agree: d.get('agree') === 'on' });
      S.user = String(d.get('username')).toLowerCase(); await loadAll(); render();
    } catch (x) { showErr(f, x.message); }
  } },
    ...field('Username', 'username', { type: 'text', autocomplete: 'username', autocapitalize: 'none', required: true }),
    ...field('Password', 'password', { type: 'password', autocomplete: up ? 'new-password' : 'current-password', required: true }),
    up ? h('p', { class: 'muted small' }, 'At least 10 characters. There is no password reset in this version, so keep it safe.') : null,
    up ? h('label', { class: 'check' }, h('input', { type: 'checkbox', name: 'adult' }), 'I am 18 years or older.') : null,
    up ? h('label', { class: 'check' }, h('input', { type: 'checkbox', name: 'agree' }),
      h('span', {}, 'I accept the ', h('a', { href: '/terms', target: '_blank', rel: 'noopener' }, 'Terms'), ' and ',
        h('a', { href: '/privacy', target: '_blank', rel: 'noopener' }, 'Privacy Policy'), '.')) : null,
    errBox(), h('button', { class: 'btn primary block', type: 'submit' }, up ? 'Create account' : 'Sign in'));
  return h('section', {},
    h('p', { class: 'muted' }, 'Share your location with people you trust, in one tap.'),
    h('div', { class: 'tabs' }, ['in', 'up'].map((m) => h('button', { type: 'button', 'aria-pressed': String(S.mode === m),
      onclick: () => { S.mode = m; render(); } }, m === 'in' ? 'Sign in' : 'Create account'))), f,
    h('p', { class: 'note small' }, 'Rakshika is a helper, not a replacement for emergency services. In danger, call 112.'));
}

function sosView() {
  return h('section', {},
    !navigator.onLine ? h('p', { class: 'note' }, 'You are offline. SOS will offer to open your SMS app instead.') : null,
    !S.contacts.length ? h('p', { class: 'note' }, 'You have no trusted contacts yet. ', h('a', { href: '#', onclick: (e) => { e.preventDefault(); go('contacts'); } }, 'Add one'), ' so SOS has someone to reach.') : null,
    h('div', { class: 'sos-wrap' }, h('button', { class: 'sos', onclick: startCountdown,
      'aria-label': 'SOS. Starts a 5 second countdown that you can cancel.' }, 'SOS')),
    h('p', { id: 'loc', class: 'center muted small' }),
    S.result ? resultCard(S.result) : null,
    h('h2', {}, 'Tools'),
    h('div', { class: 'note' }, h('strong', {}, 'Loud-noise trigger'),
      h('p', { class: 'small muted' }, 'Starts the SOS countdown when it hears sustained loud sound. This measures volume only. It does not recognise words or screams, and it can misfire. It only works while this screen stays open. Audio never leaves your phone.'),
      h('div', { class: 'row' },
        h('select', { id: 'sens', 'aria-label': 'Sensitivity', disabled: !!S.listen }, [['0.3', 'Low sensitivity'], ['0.18', 'Medium'], ['0.1', 'High']].map(([v, t]) => h('option', { value: v, selected: v === '0.18' }, t))),
        h('button', { class: 'btn grow', onclick: toggleListen, 'aria-pressed': String(!!S.listen) }, S.listen ? 'Stop listening' : 'Start listening')),
      h('p', { id: 'listen-status', class: 'err', role: 'alert' })),
    h('div', { class: 'note' }, h('strong', {}, 'Fake call'),
      h('p', { class: 'small muted' }, 'Rings your phone and plays a short one-sided conversation, to help you leave a situation.'),
      h('div', { class: 'row' }, h('input', { type: 'text', id: 'caller', 'aria-label': 'Caller name', value: store.get('rk_caller') || 'Mom', maxlength: 30, class: 'grow',
        oninput: (e) => store.set('rk_caller', e.target.value.slice(0, 30)) }), h('button', { class: 'btn', onclick: fakeCall }, 'Start'))),
    h('h2', {}, 'Emergency numbers (India)'),
    h('ul', { class: 'list' }, [['112', 'All emergencies'], ['100', 'Police'], ['1091', 'Women helpline'], ['108', 'Ambulance']].map(([n, t]) =>
      h('li', {}, h('span', { class: 'grow' }, t), h('a', { class: 'btn', href: 'tel:' + n, 'aria-label': `Call ${t} ${n}` }, n)))));
}

function contactsView() {
  const f = h('form', { novalidate: true, onsubmit: async (e) => {
    e.preventDefault(); const d = new FormData(f);
    try {
      S.contacts = (await api('POST', '/api/contacts', { name: d.get('name'), phone: d.get('phone'), relation: d.get('relation'), consent: d.get('consent') === 'on' })).contacts;
      store.set('rk_contacts', S.contacts); render();
    } catch (x) { showErr(f, x.message); }
  } },
    ...field('Name', 'name', { type: 'text', maxlength: 60, required: true, autocomplete: 'off' }),
    ...field('Phone with country code', 'phone', { type: 'tel', placeholder: '+919876543210', required: true, autocomplete: 'off' }),
    ...field('Relationship (optional)', 'relation', { type: 'text', maxlength: 30, autocomplete: 'off' }),
    h('label', { class: 'check' }, h('input', { type: 'checkbox', name: 'consent' }), 'This person knows I am adding them and agrees to receive my emergency messages.'),
    errBox(), h('button', { class: 'btn primary block', type: 'submit' }, 'Add contact'));
  return h('section', {}, h('h2', {}, `Trusted contacts (${S.contacts.length} of 5)`),
    S.contacts.length ? h('ul', { class: 'list' }, S.contacts.map((c) => h('li', {},
      h('span', { class: 'grow' }, h('strong', {}, c.name), c.relation ? ` (${c.relation})` : '', h('br'), h('span', { class: 'muted' }, c.phone)),
      h('button', { class: 'btn danger', 'aria-label': `Remove ${c.name}`, onclick: async () => {
        S.contacts = (await api('DELETE', '/api/contacts/' + c.id)).contacts; store.set('rk_contacts', S.contacts); render(); } }, 'Remove'))))
      : h('p', { class: 'muted' }, 'No contacts yet.'),
    S.contacts.length < 5 ? [h('h2', {}, 'Add a contact'), f] : null);
}

const remaining = () => Math.max(0, Math.ceil(S.timer.deadline - (Date.now() / 1000 + S.skew)));
async function pushFix() { if (S.fix) try { await api('PATCH', '/api/timer', S.fix); } catch {} }
function timerView() {
  const t = S.timer, active = t?.status === 'active';
  const note = !S.sms ? h('p', { class: 'note' }, 'Automatic SMS is not set up on this server, so an expired timer is only logged, not texted. SOS still works through your phone\'s SMS app.') : null;
  if (active) {
    const clock = h('div', { class: 'bigtime', role: 'timer' }, '');
    const tick = () => { const s = remaining(); clock.textContent = `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
      if (s === 0) setTimeout(refreshTimer, 20000); };
    tick(); S.tick = setInterval(tick, 1000);
    S.pushId = setInterval(pushFix, 60000);
    return h('section', {}, h('h2', {}, 'Timer running'), clock,
      h('p', { class: 'muted center' }, 'If you do not tap the button before it hits zero, your trusted contacts get your last known location.'), note,
      h('button', { class: 'btn primary block', onclick: async () => { S.timer = (await api('POST', '/api/timer/safe')).timer; render(); } }, 'I am safe'));
  }
  return h('section', {}, h('h2', {}, 'Safety timer'),
    h('p', {}, 'Set it before a walk or a meeting. If you do not check in, the server alerts your contacts even if your phone is locked or dead.'), note,
    t?.status === 'expired' ? h('div', { class: 'result' }, h('h3', {}, 'Your last timer expired'), h('p', {}, t.outcome || 'Alert is being sent.')) : null,
    h('div', { class: 'row', role: 'group', 'aria-label': 'Duration' }, [15, 30, 60, 120].map((m) =>
      h('button', { class: 'btn grow' + (S.minutes === m ? ' primary' : ''), 'aria-pressed': String(S.minutes === m), onclick: () => { S.minutes = m; render(); } }, m < 60 ? `${m} min` : `${m / 60} h`))),
    h('button', { class: 'btn primary block mt', onclick: async () => {
      S.timer = (await api('POST', '/api/timer', { minutes: S.minutes, ...(S.fix ? { lat: S.fix.lat, lng: S.fix.lng, accuracy: S.fix.accuracy } : {}) })).timer; render(); } }, `Start ${S.minutes < 60 ? S.minutes + ' minute' : S.minutes / 60 + ' hour'} timer`),
    S.locState !== 'ok' ? h('p', { class: 'muted small' }, 'Location is not on. The alert would go without a location. Enable it on the SOS tab first.') : null);
}
async function refreshTimer() { const d = await api('GET', '/api/timer'); S.timer = d.timer; S.skew = d.now - Date.now() / 1000; if (S.tab === 'timer' && idle()) render(); }

function logView() {
  const f = h('form', { novalidate: true, onsubmit: async (e) => {
    e.preventDefault(); const d = new FormData(f);
    try { S.incidents = (await api('POST', '/api/incidents', { title: d.get('title'), description: d.get('description'), location: d.get('location') })).incidents; render(); }
    catch (x) { showErr(f, x.message); }
  } },
    ...field('What happened', 'title', { type: 'text', maxlength: 120, required: true, autocomplete: 'off' }),
    h('label', { for: 'description' }, 'Details (optional)'), h('textarea', { id: 'description', name: 'description', maxlength: 2000 }),
    ...field('Place (optional)', 'location', { type: 'text', maxlength: 200, autocomplete: 'off' }),
    errBox(), h('button', { class: 'btn primary block', type: 'submit' }, 'Save report'));
  return h('section', {}, h('h2', {}, 'Log'),
    S.incidents.length ? h('ul', { class: 'list' }, S.incidents.map((i) => h('li', {},
      h('div', { class: 'grow' }, h('strong', {}, i.title), h('div', { class: 'muted small' }, when(i.created) + (i.kind !== 'report' ? ` · delivered to ${i.delivered} of ${i.total}` : '') + (i.resolved ? ' · resolved' : '')),
        i.kind === 'report' && i.description ? h('p', { class: 'small' }, i.description) : null,
        i.kind === 'report' && i.location ? h('p', { class: 'small muted' }, i.location) : null,
        i.lat != null ? h('a', { class: 'small', href: `https://maps.google.com/?q=${i.lat},${i.lng}`, target: '_blank', rel: 'noopener' }, 'Open location') : null),
      h('div', { class: 'row' },
        !i.resolved && i.kind === 'report' ? h('button', { class: 'btn', 'aria-label': 'Mark resolved: ' + i.title, onclick: async () => { S.incidents = (await api('POST', `/api/incidents/${i.id}/resolve`)).incidents; render(); } }, 'Resolve') : null,
        h('button', { class: 'btn danger', 'aria-label': 'Delete: ' + i.title, onclick: async () => { S.incidents = (await api('DELETE', '/api/incidents/' + i.id)).incidents; render(); } }, 'Delete')))))
      : h('p', { class: 'muted' }, 'Nothing logged yet. SOS alerts and timer alerts appear here automatically.'),
    h('h2', {}, 'Add a report'), f);
}

function accountView() {
  const del = h('form', { novalidate: true, onsubmit: async (e) => {
    e.preventDefault();
    try { await api('POST', '/api/account/delete', { password: new FormData(del).get('password') }); await signedOut(); }
    catch (x) { showErr(del, x.message); }
  } }, h('p', { class: 'small' }, 'This permanently deletes your account, contacts, reports, timers and alert history from the server. It cannot be undone.'),
    ...field('Confirm with your password', 'dpw', { type: 'password', name: 'password', autocomplete: 'current-password', required: true }),
    errBox(), h('button', { class: 'btn danger block', type: 'submit' }, 'Delete everything'));
  return h('section', {}, h('h2', {}, 'Account'), h('p', {}, 'Signed in as ', h('strong', {}, S.user), '.'),
    h('div', { class: 'row' },
      h('button', { class: 'btn grow', onclick: async () => { await api('POST', '/api/logout'); await signedOut(); } }, 'Sign out'),
      h('button', { class: 'btn grow', onclick: async () => {
        const d = await api('GET', '/api/export'), a = h('a', { href: URL.createObjectURL(new Blob([JSON.stringify(d, null, 2)], { type: 'application/json' })), download: 'rakshika-data.json' });
        document.body.append(a); a.click(); a.remove(); } }, 'Download my data')),
    h('h2', {}, 'Safety tips'),
    h('ul', {}, ['Tell someone you trust where you are going and when you expect to arrive.', 'Keep your phone charged and your emergency contacts current.',
      'If you feel unsafe, move toward people and light, and call 112 early. Do not wait for certainty.', 'Test SOS with a contact first so you both know what the message looks like.'].map((t) => h('li', {}, t))),
    h('p', { class: 'muted small' }, 'General guidance, not professional advice.'),
    h('h2', {}, 'About'),
    h('p', { class: 'small muted' }, 'Rakshika v1. Works only with an internet connection except for the SMS-app fallback. Not a certified emergency service. ',
      h('a', { href: '/privacy', target: '_blank', rel: 'noopener' }, 'Privacy'), ' · ', h('a', { href: '/terms', target: '_blank', rel: 'noopener' }, 'Terms')),
    h('details', {}, h('summary', { class: 'btn danger' }, 'Delete my account'), del));
}

// ---------- shell ----------
const TABS = [['sos', 'SOS', sosView], ['contacts', 'Contacts', contactsView], ['timer', 'Timer', timerView], ['log', 'Log', logView], ['account', 'Account', accountView]];
function render() {
  clearInterval(S.tick); clearInterval(S.pushId);
  const root = $('#app'); root.replaceChildren();
  if (!S.ready) return root.append(h('main', {}, h('p', { class: 'muted' }, 'Loading…')));
  const view = S.user ? TABS.find((t) => t[0] === S.tab)[2] : authView;
  root.append(h('header', {}, h('h1', { class: 'brand' }, 'Rakshika')), h('main', { id: 'main', tabindex: '-1' }, view()));
  if (S.user) root.append(h('nav', { 'aria-label': 'Main' }, h('div', { class: 'inner' }, TABS.map(([k, label]) =>
      h('button', { 'aria-current': S.tab === k ? 'page' : null, onclick: () => go(k) }, label)))));
  locStatus();
}
async function loadAll() {
  S.contacts = (await api('GET', '/api/contacts')).contacts; store.set('rk_contacts', S.contacts);
  S.incidents = (await api('GET', '/api/incidents')).incidents;
  await refreshTimer().catch(() => {});
}
const idle = () => !document.activeElement?.matches?.('input,textarea,select');   // never wipe a half-typed form
async function go(tab) {
  S.tab = tab; render();
  try {
    if (tab === 'contacts') S.contacts = (await api('GET', '/api/contacts')).contacts;
    if (tab === 'log') S.incidents = (await api('GET', '/api/incidents')).incidents;
    if (tab === 'timer') await refreshTimer();
    if (idle() && S.tab === tab) render();
  } catch {}
}
async function signedOut() {
  S.user = null; S.contacts = []; S.incidents = []; S.timer = null; S.result = null; store.del('rk_contacts'); stopListen(); stopWatch(); render();
}
async function boot() {
  try {
    const me = await api('GET', '/api/me'); S.csrf = me.csrf; S.sms = me.sms_enabled; S.user = me.user;
    if (S.user) await loadAll(); else store.del('rk_contacts');
  } catch (e) {
    const cached = store.get('rk_contacts');   // offline start: keep SOS usable through the phone's own SMS app
    if (e.offline && cached) { S.user = '(offline)'; S.contacts = cached; }
  }
  S.ready = true; render(); initLocation();
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
}
async function reconnect() {   // back online: refresh state without a reload, so an open countdown survives
  if (S.countdown || !idle()) return;
  try { const me = await api('GET', '/api/me'); S.csrf = me.csrf; S.sms = me.sms_enabled; S.user = me.user; if (S.user) await loadAll(); } catch {}
  render();
}
window.addEventListener('online', reconnect);
window.addEventListener('offline', () => { if (!S.countdown) render(); });
boot();
