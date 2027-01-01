'use strict';
// Small helpers: DOM, requests, icons, sheets.

const $ = id => document.getElementById(id);

/** h('div.class', {attributes, onclick}, children…) */
function h(tag, attrs, ...children) {
  const [name, ...cls] = tag.split('.');
  const e = document.createElement(name);
  if (cls.length) e.className = cls.join(' ');
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k in e && k !== 'list') e[k] = v;
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const c of children.flat(9)) if (c != null) e.append(c);
  return e;
}

const ICONS = {  // the icons of the desktop viewer, plus a few
  plot: '<path d="M4.5 4.5v15h15"/><path d="M7.5 15l3.5-4.5 3 2.5 4.5-6"/>',
  multi: '<path d="M4.5 4.5v15h15"/><path d="M7.5 16l3.5-4 3 2 4.5-5.5"/><path d="M7.5 10.5l3.5 1.5 3-3 4.5 1" opacity=".55"/>',
  flag: '<path d="M6.5 20.5v-16"/><path d="M6.5 5h11l-2.5 3.75L17.5 12.5h-11"/>',
  spectrum: '<path d="M4.5 4.5v15h15"/><path d="M7.5 7.5c1.5 0 1.5 8 3 8s1.5-4.5 3-4.5 1.5 3 3 3 1.5-1 2-1"/>',
  sliders: '<path d="M4.5 7h9"/><path d="M17.5 7h2"/><circle cx="15.5" cy="7" r="2"/><path d="M4.5 12h3"/><path d="M11.5 12h8"/><circle cx="9.5" cy="12" r="2"/><path d="M4.5 17h11"/><path d="M19.5 17h0"/><circle cx="17.5" cy="17" r="2"/>',
  note: '<path d="M5 19.5l1-4.2L15.8 5.5l3.2 3.2-9.8 9.8z"/><path d="M13.5 7.8l3.2 3.2"/>',
  more: '<circle cx="12" cy="5.5" r=".8"/><circle cx="12" cy="12" r=".8"/><circle cx="12" cy="18.5" r=".8"/>',
  open: '<path d="M3.5 18.5v-12h6l2 2.5h9v9.5z"/>',
  save: '<path d="M12 4v11"/><path d="M7.5 10.5 12 15l4.5-4.5"/><path d="M5 19.5h14"/>',
  trash: '<path d="M4.5 7h15"/><path d="M9.5 7V4.5h5V7"/><path d="M6.5 7l.9 12.5h9.2L17.5 7"/>',
  close: '<path d="M7 7l10 10"/><path d="M17 7 7 17"/>',
  theme: '<circle cx="12" cy="12" r="7.5"/><path d="M12 4.5a7.5 7.5 0 0 1 0 15z" fill="currentColor"/>',
  refresh: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4.2h-4.2"/>',
  usb: '<path d="M12 20V5"/><path d="M9.5 7.5 12 4.5l2.5 3"/><path d="M12 16.5l-4.5-3V11"/><path d="M12 14l4.5-2.5V9.5"/><circle cx="7.5" cy="10" r="1"/><circle cx="16.5" cy="8.5" r="1"/>',
  wifi: '<path d="M4 9.5a12 12 0 0 1 16 0"/><path d="M7 13a7.5 7.5 0 0 1 10 0"/><path d="M10 16.3a3.2 3.2 0 0 1 4 0"/><path d="M12 19h0"/>',
  sim: '<path d="M3.5 12h3l2-6 3.5 13 3-10 1.5 3h4"/>',
  share: '<path d="M12 15V4"/><path d="M8.5 7.5 12 4l3.5 3.5"/><path d="M7 11H5.5v9h13v-9H17"/>',
};
const icon = n => { const t = document.createElement('template'); t.innerHTML = `<svg class="i" viewBox="0 0 24 24" aria-hidden="true">${ICONS[n]}</svg>`; return t.content.firstChild; };

const cssVar = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const sleep = ms => new Promise(r => setTimeout(r, ms));
const finite = Number.isFinite;

async function cmd(c, args) {
  const r = await fetch(`/api/cmd?c=${c}&q=${encodeURIComponent(JSON.stringify(args || {}))}`);
  app.hurry();
  return r.json();
}
const getJson = async path => (await fetch(path)).json();

/** {json, data}: see Api.binary */
async function getBinary(path) {
  const b = await (await fetch(path)).arrayBuffer();
  const n = new DataView(b).getInt32(0, true);
  const head = JSON.parse(new TextDecoder().decode(new Uint8Array(b, 4, n)));
  return [head, new Float64Array(b, Math.ceil((4 + n) / 8) * 8)];
}

/** Number with thin spaces between the thousands. */
function num(x, decimals) {
  if (x == null || !finite(x)) return '–';
  const s = Math.abs(x).toFixed(decimals), i = s.indexOf('.') < 0 ? s.length : s.indexOf('.');
  const whole = s.slice(0, i);
  return (x < 0 && Number(s) !== 0 ? '−' : '') + (whole.length > 4 ? whole.replace(/\B(?=(\d{3})+$)/g, '\u202F') : whole) + s.slice(i);
}
const signed = (x, d) => x == null || !finite(x) ? '–' : (x >= 0 ? '+' : '') + num(x, d);
/** Up to 8 significant digits, as the desktop plots show the last value. */
function sig(x, d = 8) {
  if (x == null || !finite(x)) return '–';
  if (x !== 0 && (Math.abs(x) < 1e-4 || Math.abs(x) >= 1e9)) return x.toExponential(3);
  const s = String(Number(Math.abs(x).toPrecision(d)));
  return num(x, s.includes('.') ? s.length - s.indexOf('.') - 1 : 0);
}
const size = b => b < 1e6 ? Math.max(1, Math.round(b / 1e3)) + ' kB' : (b / 1e6).toFixed(b < 1e7 ? 1 : 0) + ' MB';

// ---- drop-down lists ----

// Android shows them in a dialog of its own, and opens that dialog a second time when the page touches the list meanwhile,
// even without changing anything. So only real changes go in, and those have to wait until the dialog is closed.
let openList = null, late = null;

/** Gives a drop-down its [value, text] pairs and selects a value. */
function fillList(sel, options, value) {
  if (sel === openList) { late = [sel, options, value]; return; }
  const sign = JSON.stringify(options);
  if (sel.sign !== sign) {
    sel.replaceChildren(...options.map(([v, t]) => h('option', { value: v, textContent: t })));
    sel.sign = sign;
  }
  if (sel.value !== String(value)) sel.value = value;
}

// Nothing tells that the dialog was closed without a choice. But as long as it is open, the page gets no input.
for (const e of ['pointerdown', 'keydown']) document.addEventListener(e, () => {
  const l = late;
  openList = late = null;
  if (l) fillList(...l);
}, true);
// a tap opens the dialog, some keys do as well
for (const e of ['mousedown', 'keydown']) document.addEventListener(e, ev => { if (ev.target.tagName === 'SELECT') openList = ev.target; }, true);
document.addEventListener('change', ev => { if (ev.target === openList) openList = late = null; }, true);  // whoever handles the choice fills the list again

// ---- sheets: dialogs that slide up from the bottom ----

const sheets = [];
function sheet(title, body, actions = []) {
  const back = h('div', { onclick: ev => ev.target === back && close() });
  const s = { close, back };
  function close() {
    const i = sheets.indexOf(s);
    if (i < 0) return;
    sheets.splice(i, 1);
    back.remove();
    if (s.onclose) s.onclose();
  }
  back.append(h('div.sheet', { role: 'dialog', 'aria-label': title }, h('h3', { textContent: title }), h('div.body', null, body),
    actions.length ? h('div.actions', null, actions.map(([text, run, primary]) => h(primary ? 'button.primary' : 'button.plain',
      { textContent: text, onclick: async () => { if (!run || await run() !== false) close(); } }))) : null));
  $('sheets').append(back);
  sheets.push(s);
  return s;
}
const item = (ic, title, more, run) => h('button.item', { onclick: run }, ic ? icon(ic) : null, h('span', null, title, more ? h('small', { textContent: more }) : null));

function ask(title, text, yes) {
  return new Promise(done => {
    let answer = false;
    const s = sheet(title, h('p.hint', { textContent: text }), [['Cancel'], [yes, () => { answer = true; }, true]]);
    s.onclose = () => done(answer);
  });
}

function askText(title, value, yes, more) {
  return new Promise(done => {
    let answer = null;
    const inp = h('input', { type: 'text', value, autocapitalize: 'sentences', onkeydown: ev => { if (ev.key === 'Enter') { answer = inp.value; s.close(); } } });
    const s = sheet(title, [inp, more || null].filter(Boolean), [['Cancel'], [yes, () => { answer = inp.value; }, true]]);
    s.onclose = () => done(answer);
    inp.focus();
    inp.select();
  });
}

function toast(text) {
  const t = h('div', { textContent: text });
  $('toasts').append(t);
  setTimeout(() => t.remove(), Math.max(3000, 60 * text.length));
}
