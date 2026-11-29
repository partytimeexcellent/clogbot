'use strict';
// ClogBot web admin. Plain JS, no build step. All URLs are relative so the page also
// works behind a path prefix (Home Assistant ingress, reverse proxies).

const app = document.getElementById('app');
const session = { info: null };
let refreshTimer = null;

// ------------------------------------------------------------------ helpers

class ApiError extends Error {
  constructor(message, status, data) { super(message); this.status = status; this.data = data; }
}

async function api(path, { method = 'GET', body } = {}) {
  const opts = { method, headers: { 'X-ClogBot': '1' }, credentials: 'same-origin' };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch('api/' + path, opts);
  } catch {
    throw new ApiError('ClogBot is not reachable. Is it running?', 0);
  }
  const isJson = (r.headers.get('content-type') || '').includes('json');
  const data = isJson ? await r.json() : null;
  if (r.status === 401 && path !== 'login') {
    showLogin();
    throw new ApiError('Please sign in', 401, data);
  }
  if (!r.ok) throw new ApiError((data && data.error) || r.statusText, r.status, data);
  return data;
}

function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (k === 'checked') el.checked = !!v;
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

const enc = encodeURIComponent;
const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' });

function rel(iso) {
  if (!iso) return '';
  const diff = (new Date(iso) - Date.now()) / 1000;
  const a = Math.abs(diff);
  if (a < 45) return diff < 0 ? 'just now' : 'in a moment';
  if (a < 3600) return rtf.format(Math.round(diff / 60), 'minute');
  if (a < 86400) return rtf.format(Math.round(diff / 3600), 'hour');
  return rtf.format(Math.round(diff / 86400), 'day');
}

function when(iso) {
  if (!iso) return '';
  return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
}

function days(n) {
  const v = Number(n);
  if (v === 0.5) return '12 hours';
  return `${v % 1 ? v.toFixed(1) : v} day${v === 1 ? '' : 's'}`;
}

function toast(message, kind) {
  const t = h('div', { class: 'toast' + (kind ? ' ' + kind : '') }, message);
  document.getElementById('toasts').append(t);
  setTimeout(() => t.remove(), kind === 'bad' ? 8000 : 4500);
}

function confirmDialog({ title, body, ok = 'OK', danger = false }) {
  const dlg = document.getElementById('confirm');
  document.getElementById('confirm-title').textContent = title;
  const b = document.getElementById('confirm-body');
  b.replaceChildren(...[].concat(body).map((p) => (p instanceof Node ? p : h('p', null, p))));
  const okBtn = document.getElementById('confirm-ok');
  okBtn.textContent = ok;
  okBtn.className = danger ? 'danger' : '';
  return new Promise((resolve) => {
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), { once: true });
    dlg.returnValue = 'cancel';
    dlg.showModal();
  });
}

const ACTIVITY = { printing: 'Printing a test page…', nozzle_check: 'Printing a nozzle check…', head_cleaning: 'Cleaning the print head…' };
const KIND = { print: 'Test page', nozzle_check: 'Nozzle check', head_cleaning: 'Head cleaning' };
const MODES = { ipp: 'AirPrint / IPP Everywhere', cups_remote: 'Shared by a CUPS server' };
const NOZZLE_STEPS = [0, 1, 2, 3, 4, 6, 8, 12];
function ordinal(n) {
  const s = ['th', 'st', 'nd', 'rd'], v = n % 100;
  return n + (s[(v - 20) % 10] || s[v] || s[0]);
}
function nozzleText(n, everyDays) {
  if (!n) return 'Off';
  const base = n === 1 ? 'After every test page' : `After every ${ordinal(n)} test page`;
  return everyDays ? `${base} (about every ${days(n * everyDays)})` : base;
}
const PAPER = { auto: 'Whatever is loaded (recommended)', 'na_letter_8.5x11in': 'US Letter', 'iso_a4_210x297mm': 'A4' };

function statusOf(p) {
  if (p.activity) return { dot: 'busy', text: ACTIVITY[p.activity] || 'Busy…' };
  const info = p.printer || {};
  if (p.last_result === 'failed') return { dot: 'bad', text: 'Last print failed' };
  if (!info.state) return { dot: '', text: 'Not checked yet' };
  const reasons = (info.reasons || []).filter((r) => !/-report$/.test(r));
  if (info.state === 'stopped') return { dot: 'bad', text: 'Stopped' + (reasons.length ? ': ' + reasons.join(', ') : '') };
  if (reasons.some((r) => !/-warning$/.test(r))) return { dot: 'warn', text: 'Needs attention: ' + reasons.join(', ') };
  if (info.state === 'processing') return { dot: 'busy', text: 'Printer is busy' };
  return { dot: 'ok', text: p.paused ? 'Ready (schedule paused)' : 'Ready' };
}

// Rubber-stamp label for a status from statusOf().
function stampOf(p, st) {
  if (p.activity) return { cls: 'busy', text: p.activity === 'printing' ? 'Printing' : 'Busy' };
  if (st.dot === 'bad') return { cls: 'bad', text: 'Problem' };
  if (st.dot === 'warn') return { cls: 'warn', text: 'Check me' };
  if (st.dot === 'busy') return { cls: 'busy', text: 'Busy' };
  if (p.paused) return { cls: 'paused', text: 'Paused' };
  if (st.dot === 'ok') return { cls: 'ok', text: 'Ready' };
  return { cls: '', text: 'New' };
}
function stamp(p, st) {
  const s = stampOf(p, st);
  return h('span', { class: 'stamp ' + s.cls, title: st.text }, s.text);
}

function inkBars(inks, { compact = false } = {}) {
  if (!inks || !inks.length) return null;
  return h('div', { class: 'inks' + (compact ? ' compact' : '') }, inks.map((ink) => {
    const level = typeof ink.level === 'number' && ink.level >= 0 ? ink.level : null;
    const low = level != null && typeof ink.low === 'number' && level <= ink.low;
    const name = (ink.name || '').replace(/ ink$/i, '');
    const fill = h('div', { class: 'ink-fill' });
    fill.style.height = (level ?? 0) + '%';
    if (/^#[0-9a-f]{6}$/i.test(ink.color || '')) fill.style.backgroundColor = ink.color;
    return h('div', { class: 'ink' + (low ? ' low' : ''), role: 'img', 'aria-label': `${name}: ${level ?? 'unknown'}%${low ? ', low' : ''}` },
      h('div', { class: 'ink-tank', 'aria-hidden': 'true' }, fill),
      h('div', { 'aria-hidden': 'true' },
        h('div', { class: 'ink-level' }, level != null ? level + '%' : '?'),
        h('div', { class: 'ink-name' }, name)),
      low && h('div', { class: 'ink-low', 'aria-hidden': 'true' }, 'Refill soon'));
  }));
}

function nextText(p) {
  if (p.paused) return h('span', { class: 'muted' }, 'Paused');
  if (p.next_due === 'now') {
    return p.in_allowed_hours ? 'Due now' : h('span', null, 'Due now ', h('span', { class: 'muted' }, `(waits for ${p.allowed_hours})`));
  }
  return h('span', { title: when(p.next_due) }, rel(p.next_due));
}

// ------------------------------------------------------------------ actions

async function act(promise, done) {
  try {
    await promise;
    if (done) toast(done);
  } catch (e) {
    if (e.status !== 401) toast(e.message, 'bad');
  }
  route();
}

async function printNow(p) {
  const ok = await confirmDialog({ title: `Print a test page on ${p.name}?`, body: 'Prints one colour test page now, regardless of the schedule.', ok: 'Print' });
  if (ok) act(api(`printers/${enc(p.id)}/print`, { method: 'POST' }), 'Test page sent');
}

async function nozzleCheck(p) {
  const ok = await confirmDialog({
    title: `Print a nozzle check on ${p.name}?`,
    body: ['Prints a small pattern for each colour using very little ink.', 'Gaps or broken lines in a colour mean those nozzles are clogged.'],
    ok: 'Print nozzle check',
  });
  if (ok) act(api(`printers/${enc(p.id)}/nozzle-check`, { method: 'POST' }), 'Nozzle check sent');
}

async function cleanHeads(p) {
  if (p.cleaning_blocked_until) {
    toast(`Two cleanings in the last 6 hours. Let the printer rest until ${when(p.cleaning_blocked_until)}, then run a nozzle check.`, 'bad');
    return;
  }
  const ok = await confirmDialog({
    title: `Clean the print head on ${p.name}?`,
    body: [
      'A cleaning uses a noticeable amount of ink and takes about 3 minutes. No paper is used.',
      'Only clean if a nozzle check shows gaps, then run another nozzle check afterwards.',
      'If two cleanings don’t help, let the printer rest for at least 6 hours.',
    ],
    ok: 'Clean print head',
    danger: true,
  });
  if (ok) act(api(`printers/${enc(p.id)}/clean-heads`, { method: 'POST' }), 'Head cleaning started');
}

function togglePause(p) {
  act(api(`printers/${enc(p.id)}`, { method: 'PUT', body: { paused: !p.paused } }), p.paused ? 'Schedule resumed' : 'Schedule paused');
}

function actionButtons(p, { detail = false } = {}) {
  const busy = !!p.activity;
  return h('div', { class: 'actions' },
    h('button', { type: 'button', onclick: () => printNow(p), disabled: busy }, 'Print test page'),
    p.maintenance && h('button', { type: 'button', class: 'secondary', onclick: () => nozzleCheck(p), disabled: busy }, 'Nozzle check'),
    p.maintenance && h('button', { type: 'button', class: 'secondary', onclick: () => cleanHeads(p), disabled: busy }, 'Clean heads'),
    h('button', { type: 'button', class: 'secondary', onclick: () => togglePause(p) }, p.paused ? 'Resume schedule' : 'Pause schedule'),
    detail && h('button', { type: 'button', class: 'secondary', onclick: () => act(api(`printers/${enc(p.id)}/identify`, { method: 'POST' }), 'Asked the printer to identify itself') }, 'Find printer'),
    detail && h('button', { type: 'button', class: 'secondary', onclick: () => act(api(`printers/${enc(p.id)}/refresh`, { method: 'POST' }), 'Status refreshed') }, 'Refresh status'),
    h('a', { class: 'button secondary', href: `#/printer/${enc(p.id)}/edit` }, 'Edit'),
  );
}

// ------------------------------------------------------------------ pages

function startRefresh(fn, ms = 8000) {
  clearInterval(refreshTimer);
  refreshTimer = setInterval(() => {
    if (!document.hidden && !document.getElementById('confirm').open) fn();
  }, ms);
}

async function pagePrinters() {
  const render = async () => {
    const data = await api('status');
    const head = h('div', { class: 'page-head hero' },
      h('img', { class: 'hero-bot', src: 'assets/icon.svg', alt: '' }),
      h('div', null, h('h1', null, 'Keep the ink moving.'), h('p', { class: 'sub' }, 'ClogBot prints a small colour page on a schedule so your printers’ heads don’t dry out.')),
      h('a', { class: 'button secondary', href: '#/add' }, '+ Add printer'));
    if (!data.printers.length) {
      app.replaceChildren(head, h('div', { class: 'card empty' },
        h('h2', null, 'No printers yet'),
        h('p', { class: 'muted' }, 'Add your inkjet by its IP address. AirPrint printers need no driver.'),
        h('a', { class: 'button', href: '#/add' }, 'Add a printer')));
      return;
    }
    app.replaceChildren(head, h('div', { class: 'cards' }, data.printers.map(printerCard)));
  };
  await render();
  startRefresh(() => render().catch(() => {}));
}

function printerCard(p) {
  const st = statusOf(p);
  const info = p.printer || {};
  return h('article', { class: 'card' },
    h('div', { class: 'printer-head' },
      h('div', null,
        h('p', { class: 'kicker' }, p.paused ? 'Schedule paused' : `Every ${days(p.every_days)}`),
        h('h2', null, h('a', { href: `#/printer/${enc(p.id)}` }, p.name)),
        h('div', { class: 'muted small' }, info.model || p.uri)),
      stamp(p, st)),
    st.dot !== 'ok' && h('div', { class: 'status' }, h('span', { class: 'dot ' + st.dot }), st.text),
    p.last_result === 'failed' && h('div', { class: 'note bad' }, p.last_reason),
    h('dl', { class: 'facts' },
      h('div', null, h('dt', null, 'Last print'), h('dd', { title: when(p.last_success) }, p.last_success ? rel(p.last_success) : h('span', { class: 'muted' }, 'Never'))),
      h('div', null, h('dt', null, 'Next print'), h('dd', null, nextText(p))),
      h('div', null, h('dt', null, 'Hours'), h('dd', null, p.allowed_hours === '00:00-23:59' ? 'Any time' : p.allowed_hours))),
    inkBars(info.inks),
    actionButtons(p));
}

async function pageDetail(id) {
  const render = async () => {
    const [p, hist] = await Promise.all([api(`printers/${enc(id)}`), api(`printers/${enc(id)}/history`), designCatalogue()]);
    const st = statusOf(p);
    const info = p.printer || {};
    const preview = h('img', { src: `api/printers/${enc(id)}/page.svg`, alt: 'Preview of the test page' });
    app.replaceChildren(
      h('a', { class: 'back', href: '#/' }, '← All printers'),
      h('div', { class: 'page-head' },
        h('div', null, h('h1', null, p.name), h('p', { class: 'sub muted' }, info.model || '', info.model ? ' · ' : '', p.uri)),
        stamp(p, st)),
      h('div', { class: 'stack' },
        h('div', { class: 'card' },
          h('div', { class: 'status' }, h('span', { class: 'dot ' + st.dot }), st.text),
          p.last_result === 'failed' && h('div', { class: 'note bad' }, p.last_reason),
          (p.low_inks || []).length > 0 && h('div', { class: 'note warn' }, `Low ink: ${p.low_inks.map((n) => String(n).replace(/ ink$/i, '')).join(', ')}. Top it up soon so the next test page has ink to flush the nozzles.`),
          inkBars(info.inks),
          actionButtons(p, { detail: true }),
          p.printer_checked && h('p', { class: 'hint' }, 'Printer status from ', h('span', { title: when(p.printer_checked) }, rel(p.printer_checked)), '.')),
        h('div', { class: 'grid-2' },
          h('section', { class: 'card' },
            h('h2', null, 'Schedule'),
            h('dl', { class: 'kv' },
              h('dt', null, 'Prints every'), h('dd', null, days(p.every_days)),
              h('dt', null, 'Allowed hours'), h('dd', null, p.allowed_hours === '00:00-23:59' ? 'Any time' : p.allowed_hours),
              h('dt', null, 'Last print'), h('dd', null, p.last_success ? `${when(p.last_success)} (${rel(p.last_success)})` : 'Never'),
              p.skip_if_used && [h('dt', null, 'Last used'), h('dd', null, p.last_used ? `${when(p.last_used)} (${rel(p.last_used)})` : (p.page_count != null ? 'Not since ClogBot started watching' : h('span', { class: 'muted' }, 'Unknown: the printer doesn’t share its page counter')))],
              h('dt', null, 'Next print'), h('dd', null, nextText(p)),
              h('dt', null, 'Test page'), h('dd', null, designSummary(p)),
              p.nozzle_check_every > 0 && [h('dt', null, 'Nozzle check'), h('dd', null, nozzleText(p.nozzle_check_every, p.every_days),
                p.maintenance ? h('div', { class: 'muted small' }, p.pages_since_check >= p.nozzle_check_every ? 'With the next test page' : `After ${p.nozzle_check_every - p.pages_since_check} more test page${p.nozzle_check_every - p.pages_since_check === 1 ? '' : 's'}`)
                  : h('div', { class: 'muted small' }, p.printer_checked ? 'Not available: this printer doesn’t support Epson’s maintenance commands' : 'Waiting for ClogBot to reach the printer'))],
              h('dt', null, 'Paper'), h('dd', null, p.media === 'auto' ? `Whatever is loaded${info.media ? ` (${paperName(info.media)})` : ''}` : paperName(p.media)))),
          h('section', { class: 'card' },
            h('h2', null, 'Test page'),
            levelOf(p.page) !== 'full' && h('p', { class: 'muted small' }, `Next design: ${designLabel(p.next_design)}`),
            h('div', { class: 'preview' }, preview),
            h('p', { class: 'hint' }, h('a', { href: `api/printers/${enc(id)}/page.pdf`, target: '_blank', rel: 'noopener' }, 'Open as PDF')))),
        h('section', { class: 'card' },
          h('h2', null, 'History'),
          hist.length ? historyTable(hist) : h('p', { class: 'muted' }, 'Nothing yet.'))));
  };
  await render();
  startRefresh(() => render().catch(() => {}), 10000);
}

function paperName(media) {
  const m = Array.isArray(media) ? media[0] : media;
  return PAPER[m] || m || '';
}

function historyTable(rows) {
  const badge = (r) => {
    if (r.result === 'printed') return h('span', { class: 'badge ok' }, r.kind === 'print' || !r.kind ? 'Printed' : 'Done');
    if (r.result === 'failed') return h('span', { class: 'badge bad' }, 'Failed');
    if (r.result === 'skipped') return h('span', { class: 'badge' }, 'Skipped');
    return h('span', { class: 'badge warn' }, r.result === 'deferred' ? 'Postponed' : r.result);
  };
  return h('div', { class: 'table-wrap' }, h('table', null,
    h('thead', null, h('tr', null, ['When', 'What', 'Result', 'Details'].map((t) => h('th', null, t)))),
    h('tbody', null, rows.map((r) => h('tr', null,
      h('td', { class: 'nowrap', title: r.first_time ? `First: ${when(r.first_time)}` : null }, when(r.time)),
      h('td', null, KIND[r.kind || 'print'] || r.kind,
        h('div', { class: 'muted small' }, r.trigger === 'schedule' ? 'Scheduled' : 'Manual', r.design && r.design !== 'bars' ? ` · ${designLabel(r.design)}` : '')),
      h('td', null, badge(r)),
      h('td', null,
        r.result === 'printed' ? '' : r.reason,
        r.count > 1 ? h('div', { class: 'muted small' }, `${r.count} times since ${when(r.first_time)}`) : null,
        r.duration_s != null ? h('div', { class: 'muted small' }, `${Math.round(r.duration_s)} s${r.job_id ? ` · job ${r.job_id}` : ''}`) : null))))));
}

// ------------------------------------------------------------------ designs

let catalogue = null;
async function designCatalogue() {
  if (!catalogue) catalogue = await api('designs');
  return catalogue;
}
const designLabel = (id) => ((catalogue && catalogue.designs.find((d) => d.id === id)) || { label: id }).label;

const LEVELS = {
  light: { label: 'Light', note: 'About 1,000 mm² of each ink. For printers in regular use.' },
  standard: { label: 'Standard', note: 'About 2,000 mm² of each ink. Suits most printers.' },
  heavy: { label: 'Heavy', note: 'About 4,000 mm² of each ink. For printers that sit for weeks or have clogged before.' },
  full: { label: 'Full page', note: 'Big solid bands, about 8,000 mm² of each ink. For a printer that keeps clogging.' },
};
const levelOf = (page) => (page === 'strip' ? 'standard' : page);

function designSummary(p) {
  const level = levelOf(p.page);
  if (level === 'full') return 'Full page (big solid bands)';
  const n = (p.designs || []).length;
  const name = `${LEVELS[level].label} ink`;
  if (n === 1) return `${name} · ${designLabel(p.designs[0])} only`;
  return `${name} · ${n} designs in rotation`;
}

// ------------------------------------------------------------------ add / edit

function normaliseUri(mode, text) {
  const t = text.trim();
  if (!t || /^[a-z][a-z0-9+.-]*:\/\//i.test(t)) return t;
  if (mode === 'ipp') return t.includes('/') ? `ipp://${t}` : `ipp://${t}/ipp/print`;
  return `ipp://${t}`;
}

async function pageEdit(id) {
  const isNew = id == null;
  const cat = await designCatalogue();
  const p = isNew
    ? { name: '', mode: 'ipp', uri: '', every_days: 7, allowed_hours: '09:00-20:00', page: 'standard', designs: cat.default, media: 'auto', paused: false, overdue_after_days: 3, skip_if_used: false, nozzle_check_every: 0 }
    : await api(`printers/${enc(id)}`);

  const anyTime = p.allowed_hours === '00:00-23:59' || p.allowed_hours === '00:00-24:00';
  const [startH, endH] = anyTime ? ['09:00', '20:00'] : p.allowed_hours.split('-');

  const f = {
    name: h('input', { type: 'text', id: 'f-name', value: p.name, required: true, maxlength: 80, autocomplete: 'off', placeholder: 'e.g. Office EcoTank' }),
    mode: h('select', { id: 'f-mode' }, Object.entries(MODES).map(([v, t]) => h('option', { value: v, selected: v === p.mode }, t))),
    uri: h('input', { type: 'text', id: 'f-uri', value: p.uri, required: true, autocomplete: 'off', spellcheck: 'false', inputmode: 'url' }),
    every: h('input', { type: 'number', id: 'f-every', value: p.every_days, min: 0.5, max: 90, step: 0.5, required: true }),
    start: h('input', { type: 'time', id: 'f-start', value: startH, 'aria-label': 'From' }),
    end: h('input', { type: 'time', id: 'f-end', value: endH === '23:59' ? '23:59' : endH, 'aria-label': 'Until' }),
    any: h('input', { type: 'checkbox', id: 'f-any', checked: anyTime }),
    media: h('select', { id: 'f-media' }, ['auto', 'na_letter_8.5x11in', 'iso_a4_210x297mm']
      .concat(['auto', 'na_letter_8.5x11in', 'iso_a4_210x297mm'].includes(p.media) ? [] : [p.media])
      .map((m) => h('option', { value: m, selected: m === p.media }, PAPER[m] || m))),
    paused: h('input', { type: 'checkbox', id: 'f-paused', checked: p.paused }),
    skip: h('input', { type: 'checkbox', id: 'f-skip', checked: !!p.skip_if_used }),
    nozzle: h('select', { id: 'f-nozzle' }, NOZZLE_STEPS.concat(NOZZLE_STEPS.includes(p.nozzle_check_every) ? [] : [p.nozzle_check_every])
      .map((n) => h('option', { value: n, selected: n === (p.nozzle_check_every || 0) }, nozzleText(n)))),
    overdue: h('input', { type: 'number', id: 'f-overdue', value: p.overdue_after_days, min: 0, max: 90, step: 0.5 }),
    id: h('input', { type: 'text', id: 'f-id', value: '', maxlength: 40, pattern: '[a-z0-9][a-z0-9_-]*', placeholder: 'made from the name', autocomplete: 'off' }),
  };
  const pageRadios = Object.keys(LEVELS).map((v) => h('input', { type: 'radio', name: 'page', value: v, checked: levelOf(p.page) === v }));
  const currentLevel = () => pageRadios.find((r) => r.checked).value;

  const uriHint = h('p', { class: 'hint' });
  const setUriHint = () => {
    uriHint.textContent = f.mode.value === 'ipp'
      ? 'The printer’s IP address, like 192.168.1.50 (best in Docker, where .local names often don’t work). A full ipp:// or ipps:// address also works.'
      : 'The shared queue on the CUPS server, like ipp://cups-server:631/printers/OfficeInkjet';
    f.uri.placeholder = f.mode.value === 'ipp' ? '192.168.1.50' : 'ipp://cups-server:631/printers/Queue';
  };
  const skipHint = h('p', { class: 'hint' });
  const syncSkip = () => {
    const remote = f.mode.value !== 'ipp';
    f.skip.disabled = remote;
    skipHint.textContent = remote
      ? 'Only for printers ClogBot talks to directly, not through a CUPS server.'
      : 'ClogBot reads the printer’s page counter every hour. If it went up because someone printed, the timer starts again from then. The counter can’t tell colour pages from black-only ones, so leave this off if you mostly print in black.';
  };
  // Nozzle check frequency: show roughly how often that is with the chosen interval.
  const syncNozzle = () => {
    for (const o of f.nozzle.options) o.textContent = nozzleText(Number(o.value), Number(f.every.value) || 0);
    f.nozzle.disabled = f.mode.value !== 'ipp';
  };
  f.every.addEventListener('input', syncNozzle);
  f.mode.addEventListener('change', syncNozzle);
  setUriHint();
  syncSkip();
  syncNozzle();
  f.mode.addEventListener('change', setUriHint);
  f.mode.addEventListener('change', syncSkip);

  // Interval presets plus any custom value.
  const presets = [3, 5, 7, 10, 14];
  const chips = presets.map((n) => h('button', { type: 'button', class: 'chip', 'data-days': n }, `${n} days`));
  const syncChips = () => chips.forEach((c) => c.setAttribute('aria-pressed', String(Number(c.dataset.days) === Number(f.every.value))));
  chips.forEach((c) => c.addEventListener('click', () => { f.every.value = c.dataset.days; syncChips(); f.every.dispatchEvent(new Event('input')); }));
  f.every.addEventListener('input', syncChips);
  syncChips();

  const syncHours = () => { f.start.disabled = f.end.disabled = f.any.checked; };
  f.any.addEventListener('change', syncHours);
  syncHours();

  // Designs to rotate through (every level but the full page).
  const enabled = new Set(p.designs || cat.default);
  const designBoxes = cat.designs.map((d) => h('input', { type: 'checkbox', value: d.id, checked: enabled.has(d.id) }));
  const designCount = h('span', { class: 'muted small', 'aria-live': 'polite' });
  const syncCount = () => {
    const n = designBoxes.filter((b) => b.checked).length;
    designCount.textContent = n === 0 ? 'Tick at least one design.' : n === 1 ? 'Prints this design every time.' : `Rotates through ${n} designs, one per print.`;
    designCount.classList.toggle('bad-text', n === 0);
  };
  const setAll = (fn) => { designBoxes.forEach((b) => { b.checked = fn(b.value); }); syncCount(); };
  designBoxes.forEach((b) => b.addEventListener('change', syncCount));
  syncCount();
  const designOptions = cat.designs.map((d, i) => h('label', { class: 'design-option' },
    h('img', { src: `api/designs/${enc(d.id)}.svg`, alt: '', loading: 'lazy' }),
    h('span', { class: 'design-text' }, designBoxes[i],
      h('span', null, h('strong', null, d.label), h('span', { class: 'muted small' }, d.note), h('span', { class: 'small level-note' })))));
  const designList = h('div', { class: 'designs-field' },
    h('div', { class: 'row designs-head' },
      h('span', { class: 'label' }, 'Designs'),
      h('div', { class: 'row small-actions' },
        h('button', { type: 'button', class: 'link', onclick: () => setAll(() => true) }, 'All'),
        h('button', { type: 'button', class: 'link', onclick: () => setAll((v) => cat.default.includes(v)) }, 'All patterns'),
        h('button', { type: 'button', class: 'link', onclick: () => setAll(() => false) }, 'None'))),
    h('div', { class: 'design-grid' }, designOptions),
    designCount,
    h('p', { class: 'hint' }, 'Every design puts down the same amount of each ink as the plain bars and ends with a solid check strip, so the anti-clog effect is the same. More ink means more of the pattern, not thinner shapes. Paper narrower than A4 or Letter always gets plain bars.'));
  const fullNote = h('p', { class: 'hint' }, 'The full page always prints big solid bands.');
  const syncPage = () => {
    const level = currentLevel();
    const full = level === 'full';
    designList.hidden = full;
    fullNote.hidden = !full;
    designOptions.forEach((el, i) => {
      const ok = full || (cat.designs[i].levels || []).includes(level);
      el.classList.toggle('unavailable', !ok);
      el.querySelector('.level-note').textContent = ok ? '' : `Prints plain bars at ${LEVELS[level].label} ink.`;
    });
  };
  pageRadios.forEach((r) => r.addEventListener('change', syncPage));
  syncPage();

  // Preview of the chosen page style (only for saved printers; needs the printer's paper).
  let previewImg = null;
  if (!isNew) {
    previewImg = h('img', { alt: 'Preview of the next test page', src: `api/printers/${enc(id)}/page.svg?page=${levelOf(p.page)}` });
    pageRadios.forEach((r) => r.addEventListener('change', () => { previewImg.src = `api/printers/${enc(id)}/page.svg?page=${r.value}`; }));
  }

  // "Check printer": talks to the printer, prints nothing.
  const checkOut = h('div', { class: 'check-result' });
  const checkBtn = h('button', { type: 'button', class: 'secondary' }, 'Check printer');
  checkBtn.addEventListener('click', async () => {
    const uri = normaliseUri(f.mode.value, f.uri.value);
    if (!uri) { f.uri.focus(); return; }
    f.uri.value = uri;
    checkBtn.disabled = true;
    checkBtn.textContent = 'Checking…';
    checkOut.replaceChildren(h('p', { class: 'muted small' }, 'Asking the printer… (nothing will print)'));
    try {
      const r = await api('check', { method: 'POST', body: { mode: f.mode.value, uri, media: f.media.value } });
      const info = r.printer || {};
      if (r.uri) f.uri.value = r.uri;
      checkOut.replaceChildren(h('div', { class: 'note ' + (r.ok ? 'ok' : 'warn') },
        h('strong', null, r.ok ? `Found ${r.name || 'the printer'}. It’s ready for ClogBot.` : (info.model ? `Found ${r.name || info.model}, but:` : 'Couldn’t use this printer:')),
        r.problems.length ? h('ul', null, r.problems.map((x) => h('li', null, x))) : null,
        r.media ? h('div', { class: 'small' }, `Paper: ${paperName(r.media)}`) : null,
        r.maintenance ? h('div', { class: 'small' }, 'Nozzle check and head cleaning are available.') : null,
        f.mode.value === 'ipp' && info.model ? h('div', { class: 'small' }, r.page_count != null
          ? `Page counter: ${r.page_count.toLocaleString()} pages, so “Skip the test page if the printer was used” works.`
          : 'This printer doesn’t share its page counter (SNMP), so “Skip the test page if the printer was used” won’t work.') : null),
        inkBars(info.inks));
      if (!f.name.value.trim() && r.name) f.name.value = r.name;
    } catch (e) {
      checkOut.replaceChildren(h('div', { class: 'note bad' }, e.message));
    } finally {
      checkBtn.disabled = false;
      checkBtn.textContent = 'Check printer';
    }
  });

  // "Find printers": looks for printers on the network, prints nothing.
  const scanNet = h('input', { type: 'text', id: 'f-scan', autocomplete: 'off', spellcheck: 'false', placeholder: '192.168.1.0/24' });
  const scanBtn = h('button', { type: 'button', class: 'secondary' }, 'Search');
  const scanOut = h('div', { class: 'scan-results', 'aria-live': 'polite' });
  const scanBox = h('div', { class: 'scan-box', id: 'scan-box', hidden: true },
    h('label', { for: 'f-scan' }, 'Your network'),
    h('div', { class: 'row' }, scanNet, scanBtn),
    h('p', { class: 'hint' }, 'Like 192.168.1.0/24, or just 192.168.1. It’s the start of your computer’s or the printer’s IP address. Takes a few seconds; nothing prints.'),
    scanOut);
  const findBtn = h('button', { type: 'button', class: 'find-btn', 'aria-expanded': 'false', 'aria-controls': 'scan-box' }, 'Find printers on my network');
  const usePrinter = (x) => {
    f.mode.value = x.mode;
    setUriHint();
    f.uri.value = x.uri;
    if (!f.name.value.trim() && x.name) f.name.value = x.name;
    scanBox.hidden = true;
    findBtn.setAttribute('aria-expanded', 'false');
    checkBtn.click();
  };
  const foundRow = (x) => h('li', { class: 'scan-item' },
    h('div', { class: 'scan-text' },
      h('strong', null, x.name || x.model || x.address),
      h('span', { class: 'muted small' }, [x.model && x.model !== x.name ? x.model : null, x.address, x.mode === 'cups_remote' ? 'shared by a CUPS server' : null].filter(Boolean).join(' · ')),
      !x.driverless && h('span', { class: 'small warn-text' }, 'Needs a printer driver, which ClogBot doesn’t support yet.')),
    x.added
      ? h('a', { class: 'badge ok', href: `#/printer/${enc(x.added)}` }, 'Already added')
      : h('button', { type: 'button', class: 'secondary', disabled: !x.driverless, onclick: () => usePrinter(x) }, 'Use this'));
  const runScan = async () => {
    const network = scanNet.value.trim();
    if (!network) { scanNet.focus(); return; }
    scanBtn.disabled = true;
    scanBtn.textContent = 'Searching…';
    scanOut.replaceChildren(h('p', { class: 'muted small' }, 'Looking for printers…'));
    try {
      const r = await api('scan', { method: 'POST', body: { network } });
      scanNet.value = r.network;
      try { localStorage.setItem('clogbot.scan', r.network); } catch { /* private window */ }
      scanOut.replaceChildren(
        r.printers.length
          ? h('ul', { class: 'scan-list' }, r.printers.map(foundRow))
          : h('div', { class: 'note warn' }, `No printers answered in ${r.network}. Check the printer is on and connected, and that this is the network it’s on.`),
        h('p', { class: 'hint' }, `Searched ${r.scanned} addresses in ${r.seconds} s.`));
    } catch (e) {
      scanOut.replaceChildren(h('div', { class: 'note bad' }, e.message));
    } finally {
      scanBtn.disabled = false;
      scanBtn.textContent = 'Search';
    }
  };
  scanBtn.addEventListener('click', runScan);
  scanNet.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); runScan(); } });
  findBtn.addEventListener('click', async () => {
    scanBox.hidden = !scanBox.hidden;
    findBtn.setAttribute('aria-expanded', String(!scanBox.hidden));
    if (scanBox.hidden) return;
    scanNet.focus();
    if (scanNet.value) return;
    let saved = null;
    try { saved = localStorage.getItem('clogbot.scan'); } catch { /* private window */ }
    if (saved) { scanNet.value = saved; return; }
    try {
      const { networks } = await api('scan');
      if (networks.length && !scanNet.value) scanNet.value = networks[0];
    } catch { /* type it instead */ }
  });

  const errors = h('div');
  const field = (label, control, ...extra) => h('div', { class: 'field' }, h('label', { for: control.id }, label), control, ...extra);

  const form = h('form', { class: 'card', novalidate: true },
    errors,
    field('Name', f.name),
    field('Connection', f.mode),
    h('div', { class: 'field' },
      h('label', { for: 'f-uri' }, 'Address'),
      h('div', { class: 'row' }, f.uri, checkBtn),
      uriHint, findBtn, scanBox, checkOut),
    h('div', { class: 'field' },
      h('span', { class: 'label' }, 'Print every'),
      h('div', { class: 'chips', role: 'group', 'aria-label': 'Common intervals' }, chips),
      h('div', { class: 'interval' }, f.every, h('span', null, 'days')),
      h('p', { class: 'hint' }, 'Any value from 0.5 to 90 days. ClogBot prints when the last successful print is older than this, so a print missed while the printer was off happens as soon as it’s back. Weekly suits most printers; use 3–5 days if yours has clogged before.'),
      h('label', { class: 'check spaced' }, f.skip, 'Skip the test page if the printer was used'),
      skipHint),
    h('div', { class: 'field' },
      h('span', { class: 'label' }, 'Allowed hours'),
      h('div', { class: 'hours' }, f.start, h('span', null, 'to'), f.end,
        h('label', { class: 'check' }, f.any, 'Any time')),
      h('p', { class: 'hint' }, `Prints only start in this window (timezone: ${(session.info && session.info.timezone) || 'server'}).`)),
    h('div', { class: 'field' },
      h('span', { class: 'label' }, 'Ink per print'),
      h('div', { class: 'radio-cards' }, pageRadios.map((r) => h('label', { class: 'radio-card' }, r,
        h('span', null, h('strong', null, LEVELS[r.value].label), h('span', { class: 'muted small' }, LEVELS[r.value].note))))),
      h('p', { class: 'hint' }, 'What keeps nozzles clear is firing every one of them regularly, which every level does. More ink flushes harder.'),
      designList, fullNote,
      previewImg && h('div', { class: 'preview' }, h('p', { class: 'muted small' }, 'Next page:'), previewImg)),
    field('Paper', f.media, h('p', { class: 'hint' }, 'ClogBot reads the loaded paper from the printer, so it never stops at a paper-size prompt.')),
    field('Nozzle check', f.nozzle, h('p', { class: 'hint' }, 'Epson printers only. Prints Epson’s nozzle check pattern right after a scheduled test page, so you can spot a clog early: look for gaps or missing lines. Uses a little extra ink and a sheet of paper.')),
    h('div', { class: 'field' }, h('label', { class: 'check' }, f.paused, 'Pause the schedule'), h('p', { class: 'hint' }, 'Manual prints still work while paused.')),
    h('details', { class: 'advanced' },
      h('summary', null, 'Advanced'),
      field('Overdue warning after (days)', f.overdue, h('p', { class: 'hint' }, 'Sends an “overdue” webhook when a print is this late, for example because the printer was off.')),
      isNew && field('Printer ID', f.id, h('p', { class: 'hint' }, 'A short code name other tools use for this printer: Home Assistant uses it to link the printer to its entities, and it appears in webhook messages and API addresses. Leave it empty to make one from the name (“Office EcoTank” becomes office-ecotank). It can’t be changed later, because that would break those links. Lowercase letters, numbers, - and _ only.'))),
    h('div', { class: 'form-actions' },
      h('div', { class: 'actions' },
        h('button', { type: 'submit' }, isNew ? 'Add printer' : 'Save'),
        h('a', { class: 'button secondary', href: isNew ? '#/' : `#/printer/${enc(id)}` }, 'Cancel')),
      !isNew && h('button', { type: 'button', class: 'ghost-danger', onclick: () => removePrinter(p) }, 'Remove printer')));

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    f.uri.value = normaliseUri(f.mode.value, f.uri.value);
    const body = {
      name: f.name.value.trim(),
      mode: f.mode.value,
      uri: f.uri.value,
      every_days: Number(f.every.value),
      allowed_hours: f.any.checked ? '00:00-24:00' : `${f.start.value}-${f.end.value}`,
      page: pageRadios.find((r) => r.checked).value,
      designs: designBoxes.filter((b) => b.checked).map((b) => b.value),
      media: f.media.value,
      paused: f.paused.checked,
      skip_if_used: f.skip.checked && f.mode.value === 'ipp',
      nozzle_check_every: f.mode.value === 'ipp' ? Number(f.nozzle.value) : 0,
      overdue_after_days: Number(f.overdue.value || 0),
    };
    const local = [];
    if (!body.name) local.push('Give the printer a name.');
    if (!body.uri) local.push('Enter the printer’s address.');
    if (!(body.every_days >= 0.5 && body.every_days <= 90)) local.push('“Print every” must be between 0.5 and 90 days.');
    if (!f.any.checked && (!f.start.value || !f.end.value)) local.push('Set both allowed hours, or tick “Any time”.');
    if (!body.designs.length) local.push('Tick at least one test page design.');
    if (isNew && f.id.value.trim()) body.id = f.id.value.trim();
    if (local.length) { showErrors(errors, local); return; }
    try {
      const saved = isNew
        ? await api('printers', { method: 'POST', body })
        : await api(`printers/${enc(id)}`, { method: 'PUT', body });
      toast(isNew ? `Added ${saved.name}` : 'Saved');
      location.hash = `#/printer/${enc(saved.id)}`;
    } catch (e) {
      if (e.status !== 401) showErrors(errors, (e.data && e.data.problems) || [e.message]);
    }
  });

  app.replaceChildren(
    h('a', { class: 'back', href: isNew ? '#/' : `#/printer/${enc(id)}` }, isNew ? '← All printers' : `← ${p.name}`),
    h('div', { class: 'page-head' }, h('h1', null, isNew ? 'Add a printer' : `Edit ${p.name}`)),
    form);
  (isNew ? f.uri : f.name).focus();
}

function showErrors(box, problems) {
  box.replaceChildren(h('div', { class: 'note bad' }, h('strong', null, 'Please fix:'), h('ul', null, problems.map((x) => h('li', null, x.replace(/^printer [^:]+: /, ''))))));
  box.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function removePrinter(p) {
  const ok = await confirmDialog({ title: `Remove ${p.name}?`, body: 'ClogBot stops printing on it and forgets its history. The printer itself isn’t changed.', ok: 'Remove', danger: true });
  if (!ok) return;
  try {
    await api(`printers/${enc(p.id)}`, { method: 'DELETE' });
    toast(`Removed ${p.name}`);
    location.hash = '#/';
  } catch (e) {
    if (e.status !== 401) toast(e.message, 'bad');
  }
}

// ------------------------------------------------------------------ logs, settings

async function pageLogs() {
  const level = h('select', { 'aria-label': 'Minimum level' }, ['info', 'warning', 'error', 'debug'].map((l) => h('option', { value: l }, l === 'debug' ? 'Everything' : l[0].toUpperCase() + l.slice(1) + (l === 'info' ? '' : ' and worse'))));
  const box = h('div', { class: 'logs' });
  const load = async () => {
    const lines = await api('logs?level=' + level.value);
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    box.replaceChildren(...(lines.length ? lines.map((l) => h('div', { class: 'log-line' },
      h('span', { class: 'muted' }, new Date(l.time).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' })),
      h('span', { class: 'lvl-' + l.level }, l.level),
      h('span', null, l.message))) : [h('p', { class: 'muted center' }, 'No log lines yet.')]));
    if (nearBottom) box.scrollTop = box.scrollHeight;
  };
  level.addEventListener('change', load);
  app.replaceChildren(
    h('div', { class: 'page-head' }, h('h1', null, 'Logs'), h('div', { class: 'row' }, level)),
    box,
    h('p', { class: 'hint' }, 'The last 500 lines since ClogBot started. The full log is in the container output (docker compose logs).'));
  await load();
  box.scrollTop = box.scrollHeight;
  startRefresh(() => load().catch(() => {}), 5000);
}

async function pageSettings() {
  const s = await api('settings');
  const row = (k, v) => [h('dt', null, k), h('dd', null, v)];
  app.replaceChildren(
    h('div', { class: 'page-head' }, h('h1', null, 'Settings')),
    h('div', { class: 'card' },
      h('dl', { class: 'kv' },
        row('Version', s.version),
        row('Timezone', s.timezone),
        row('Webhook', s.webhook || h('span', { class: 'muted' }, 'Not set')),
        row('Checks every', `${s.check_interval_minutes} minutes`),
        row('Gap between printers', `${s.stagger_minutes} minutes`),
        row('Job timeout', `${s.job_timeout_minutes} minutes`),
        row('Web admin login', { disabled: 'Off', homeassistant: 'Home Assistant' }[s.auth] || 'Password'),
        row('Home Assistant entities (MQTT)', MQTT_LABELS[s.mqtt] || s.mqtt),
        row('Config folder', h('code', null, s.config_dir))),
      h('p', { class: 'hint' }, s.homeassistant
        ? 'These come from the ClogBot app’s Configuration tab in Home Assistant. Change them there and restart the app.'
        : 'These come from environment variables (CLOGBOT_*, TZ) or clogbot.yaml in the config folder. Change them there and restart ClogBot.')));
}

const MQTT_LABELS = {
  off: 'Off',
  connecting: 'Connecting…',
  connected: 'Connected',
  retrying: 'Can’t reach the MQTT broker; retrying',
  no_broker: 'No MQTT broker found. Install the Mosquitto broker app.',
};

// ------------------------------------------------------------------ login and routing

function showLogin() {
  clearInterval(refreshTimer);
  document.getElementById('nav').hidden = true;
  const info = session.info || {};
  if (info.auth === 'unconfigured') {
    app.replaceChildren(h('div', { class: 'card login' },
      h('h1', null, 'Set an admin password'),
      h('p', null, 'The web admin needs a password before anyone can use it. Add it to your docker-compose.yml and restart:'),
      h('pre', null, 'environment:\n  CLOGBOT_ADMIN_PASSWORD: "choose-a-long-password"'),
      h('p', { class: 'hint' }, 'To run without a login on a trusted network, set CLOGBOT_AUTH: "disabled" instead.')));
    return;
  }
  const pw = h('input', { type: 'password', id: 'pw', autocomplete: 'current-password', required: true });
  const err = h('div');
  const btn = h('button', { type: 'submit' }, 'Sign in');
  const form = h('form', { class: 'card login' },
    h('h1', null, 'Sign in'),
    h('p', { class: 'muted' }, 'Enter the ClogBot admin password.'),
    err,
    h('div', { class: 'field' }, h('label', { for: 'pw' }, 'Password'), pw),
    btn);
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    btn.disabled = true;
    try {
      await api('login', { method: 'POST', body: { password: pw.value } });
      await boot();
    } catch (e) {
      err.replaceChildren(h('div', { class: 'note bad' }, e.message));
      pw.select();
    } finally {
      btn.disabled = false;
    }
  });
  app.replaceChildren(form);
  pw.focus();
}

async function route() {
  clearInterval(refreshTimer);
  if (!session.info || !session.info.signed_in) return showLogin();
  const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  const section = parts[0] === 'logs' ? 'logs' : parts[0] === 'settings' ? 'settings' : 'printers';
  document.querySelectorAll('[data-nav]').forEach((a) => a.classList.toggle('active', a.dataset.nav === section));
  try {
    if (!parts.length) await pagePrinters();
    else if (parts[0] === 'add') await pageEdit(null);
    else if (parts[0] === 'printer' && parts[1]) await (parts[2] === 'edit' ? pageEdit(parts[1]) : pageDetail(parts[1]));
    else if (parts[0] === 'logs') await pageLogs();
    else if (parts[0] === 'settings') await pageSettings();
    else location.hash = '#/';
  } catch (e) {
    if (e.status === 401) return;
    app.replaceChildren(h('div', { class: 'card empty' }, h('h2', null, e.status === 404 ? 'Not found' : 'Something went wrong'), h('p', { class: 'muted' }, e.message), h('a', { class: 'button secondary', href: '#/' }, 'Back to printers')));
  }
}

async function boot() {
  try {
    session.info = await api('session');
  } catch (e) {
    app.replaceChildren(h('div', { class: 'card empty' }, h('h2', null, 'Can’t reach ClogBot'), h('p', { class: 'muted' }, e.message)));
    return;
  }
  if (session.info.signed_in) {
    try { Object.assign(session.info, { timezone: (await api('settings')).timezone }); } catch { /* not essential */ }
  }
  document.getElementById('nav').hidden = !session.info.signed_in;
  document.getElementById('signout').hidden = session.info.auth !== 'password';
  route();
}

document.getElementById('signout').addEventListener('click', async () => {
  try { await api('logout', { method: 'POST' }); } catch { /* ignore */ }
  session.info.signed_in = false;
  showLogin();
});
window.addEventListener('hashchange', () => { window.scrollTo(0, 0); route(); });
boot();
