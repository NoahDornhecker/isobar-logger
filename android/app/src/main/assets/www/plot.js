'use strict';
// The plots: one channel (or several with their own y axes) over time, index or another channel. The engine sends what fits on
// the screen, long ranges as a min/max envelope, so every extremum stays visible; zoomed in, the raw samples come back.
//
// Drag sideways to move in time, pinch sideways to zoom it; pinch up and down to zoom the values; drag on the y axis to
// move them. Tap for the values at a point, tap twice (or "Live") to follow the data again.

const TITLES = { t: 'Time', p: 'Pressure', T: 'Temperature', RH: 'Humidity', dt: 'Sample spacing', seq: 'Sample number',
  p_lp: 'Pressure, low-passed', p_hp: 'Pressure, high-passed', dp12: 'Pressure difference (1 − 2)', pavg: 'Pressure, average of 1 and 2', index: 'Index' };
const titleOf = k => TITLES[k] || (TITLES[k.slice(0, -1)] ? TITLES[k.slice(0, -1)] + ' (sensor 2)' : k);
const isTime = k => k === 't' || k === 't2';
const CUTS = [[0, 'all'], [10, '10 s'], [30, '30 s'], [60, '1 min'], [300, '5 min'], [600, '10 min'], [3600, '1 h'], [21600, '6 h']];
const KIND_COLOR = { pulse: '--s1', note: '--good', alarm: '--bad' };

/** Round numbers between lo and hi, about n of them, and their decimals. */
function ticks(lo, hi, n) {
  const raw = (hi - lo) / Math.max(n, 1);
  if (!(raw > 0) || !finite(raw)) return [[], 0];
  const p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map(m => m * p).find(s => s >= raw * 0.999);
  const out = [];
  for (let i = Math.ceil(lo / step - 1e-9); i * step <= hi + step * 1e-9 && out.length < 40; i++) out.push(i * step);
  return [out, Math.min(9, Math.max(0, -Math.floor(Math.log10(step) + 1e-9)))];
}

/** Sets the canvas to the screen's resolution; returns the context and its size in CSS pixels. */
function prepare(canvas) {
  const r = Math.min(window.devicePixelRatio || 1, 3), w = canvas.clientWidth, hgt = canvas.clientHeight;
  if (canvas.width !== Math.round(w * r) || canvas.height !== Math.round(hgt * r)) {
    canvas.width = Math.round(w * r);
    canvas.height = Math.round(hgt * r);
  }
  const c = canvas.getContext('2d');
  c.setTransform(r, 0, 0, r, 0, 0);
  c.clearRect(0, 0, w, hgt);
  c.font = '12px Barlow';
  c.lineJoin = 'round';
  return [c, w, hgt];
}

let plotId = 0;
class Plot {
  constructor(cfg) {
    this.cfg = { type: 'single', x: 't', y: 'p', cut: 0, lines: {}, ...cfg };
    this.id = ++plotId;
    this.view = { x: null, y: [] };  // null: follow the data
    this.curves = [];
    this.cross = null;
    this.pointers = new Map();
    this.build();
  }

  get multi() { return this.cfg.type === 'multi'; }
  get keys() { return this.multi ? Object.keys(this.cfg.lines) : [this.cfg.y]; }
  axisOf(k) { return this.multi ? (this.cfg.lines[k] || { a: 0 }).a : 0; }
  colorOf(k) { return this.multi ? `--s${(this.cfg.lines[k] || { c: 0 }).c % 5}` : '--s0'; }
  get axes() { return this.keys.reduce((m, k) => Math.max(m, this.axisOf(k)), 0) + 1; }

  // ---- parts ----

  build() {
    this.title = h('h2');
    this.live = h('button.live', { textContent: 'Live', hidden: true, onclick: () => this.follow() });
    this.canvas = h('canvas');
    this.legend = h('div.legend', { hidden: !this.multi });
    this.value = h('div.value', { hidden: true });
    this.last = h('output');
    this.ev = h('div.ev', { hidden: true });
    this.selY = h('select', { 'aria-label': 'Channel', hidden: this.multi, onchange: () => { this.cfg.y = this.selY.value; this.view.y = []; this.changed(); } });
    this.selX = h('select', { 'aria-label': 'X axis', onchange: () => { this.cfg.x = this.selX.value; this.cross = null; this.follow(); this.changed(); } });
    this.selCut = h('select', { 'aria-label': 'Time shown', onchange: () => this.chooseCut() });
    this.el = h(this.multi ? 'article.plot.multi' : 'article.plot', null,
      h('header', null, this.title, this.live, h('button.icon', { 'aria-label': 'Plot options', onclick: () => this.menu() }, icon('more'))),
      this.legend, this.canvas, this.value,
      h('div.bar', null, this.multi ? h('button.plain', { textContent: 'Lines', style: 'min-height:28px;padding:0 10px;font-size:13px', onclick: () => this.lineSheet() }) : this.selY,
        h('span', { textContent: 'over', style: 'color:var(--text2);font-size:13px' }), this.selX, this.selCut, this.last),
      this.ev);
    this.gestures();
    new ResizeObserver(() => this.draw()).observe(this.canvas);
    this.fill();
  }

  /** Fills the channel lists. A channel that is missing right now (second sensor unplugged) stays selected. */
  fill() {
    const c = this.cfg, keys = app.config.keys || ['t', 'p'];
    const set = (sel, list, v) => fillList(sel, (list.includes(v) ? list : [...list, v]).map(k => [k, k]), v);
    set(this.selY, keys, c.y);
    set(this.selX, ['index', ...keys], c.x);
    const cuts = CUTS.some(x => x[0] === c.cut) ? CUTS : [...CUTS, [c.cut, c.cut + ' s']];
    fillList(this.selCut, [...cuts, [-1, 'other …']], c.cut);
    const names = this.multi ? this.keys.map(titleOf) : [titleOf(c.y)];
    this.title.textContent = (names.join(', ') || 'Multi-axis plot') + (isTime(c.x) || c.x === 'index' ? '' : ' vs ' + titleOf(c.x));
    this.legend.hidden = !this.multi || !this.keys.length;
    this.legend.replaceChildren(...(this.multi ? this.keys.map(k => h('span', { 'data-k': k }, h('i', { style: `background:var(${this.colorOf(k)})` }),
      h('b', { textContent: k, style: 'font-weight:500' }), this.axisOf(k) ? h('small', { textContent: `right ${this.axisOf(k)}`, style: 'color:var(--text2)' }) : null)) : []));
    this.ev.hidden = !c.ev;
    this.value.hidden = !c.big;
    this.el.classList.toggle('big', !!c.big);
    this.last.hidden = !!c.big || this.multi;
  }

  async chooseCut() {
    let v = Number(this.selCut.value);
    if (v < 0) {
      const t = await askText('Show the last … seconds', String(this.cfg.cut || 120), 'Show');
      v = t == null ? this.cfg.cut : Math.max(0, Math.min(1e6, Math.round(Number(t) || 0)));
    }
    this.cfg.cut = v;
    this.follow();
    this.changed();
  }

  changed() {
    this.fill();
    app.savePlots();
    app.hurry();
    this.draw();
  }

  /** Back to following the data. */
  follow() {
    this.view = { x: null, y: [] };
    this.cross = null;
    app.hurry();
    this.draw();
  }

  /** Shows t with 3 s before and 5 s after it. */
  show(t) {
    if (!isTime(this.cfg.x)) return;
    this.view = { x: [t - 3, t + 5], y: [] };
    app.hurry();
  }

  menu() {
    const c = this.cfg;
    const sw = (text, more, on, run) => h('label.sw.item', null, h('span', null, text, more ? h('small', { textContent: more }) : null),
      h('input', { type: 'checkbox', checked: !!on, onchange: ev => { run(ev.target.checked); this.changed(); } }));
    const y = () => { const r = this.range && this.range.y[0]; return r ? (r[0] + r[1]) / 2 : 0; };
    const s = sheet(this.title.textContent, [
      this.multi ? item('sliders', 'Lines …', 'Channels, colours and axes', () => { s.close(); this.lineSheet(); }) : null,
      this.multi ? null : sw('Dots', 'Instead of a line', c.dots, v => { c.dots = v; }),
      sw('Yellow line', 'Drag it to a value', finite(c.ly), v => { c.ly = v ? y() : null; }),
      sw('Green line', 'Drag it to a value', finite(c.lg), v => { c.lg = v ? y() : null; }),
      this.multi ? null : sw('Limits of all data', 'Red dashed lines at the minimum and maximum', c.mm, v => { c.mm = v; }),
      this.multi ? null : sw('Limits of what is shown', 'Orange dashed lines', c.lmm, v => { c.lmm = v; }),
      sw('Large value', null, c.big, v => { c.big = v; }),
      sw('Two vertical lines', 'They limit the evaluation', c.vls, v => {
        const r = this.range && this.range.x;
        c.vls = v ? (r ? [r[0] + (r[1] - r[0]) / 3, r[0] + 2 * (r[1] - r[0]) / 3] : [0, 1]) : null;
      }),
      sw('Evaluate', 'Mean and standard deviation' + (this.multi ? ' of the first line' : ''), c.ev, v => { c.ev = v; }),
      item('close', 'Close this plot', null, () => { s.close(); app.closePlot(this); }),
    ].filter(Boolean));
  }

  lineSheet() {
    const c = this.cfg, keys = [...new Set([...(app.config.keys || []).filter(k => !isTime(k)), ...Object.keys(c.lines)])];
    const free = () => [0, 1, 2, 3, 4].find(i => !Object.values(c.lines).some(l => l.c === i)) ?? 0;
    const row = k => {
      const l = () => c.lines[k];
      const swatch = h('button.swatch', { 'aria-label': 'Colour of ' + k, onclick: () => { if (l()) { l().c = (l().c + 1) % 5; sync(); this.changed(); } } });
      const axis = h('select', { 'aria-label': 'Axis of ' + k, onchange: () => { l().a = Number(axis.value); this.view.y = []; this.changed(); } },
        ['left', 'right 1', 'right 2'].map((t, i) => h('option', { value: i, textContent: t })));
      const box = h('input', { type: 'checkbox', checked: !!l(), id: 'line-' + k, onchange: () => {
        if (box.checked) c.lines[k] = { c: free(), a: 0 }; else delete c.lines[k];
        sync();
        this.changed();
      } });
      const sync = () => {
        swatch.style.background = l() ? `var(${this.colorOf(k)})` : 'transparent';
        swatch.style.visibility = axis.style.visibility = l() ? 'visible' : 'hidden';
        if (l()) axis.value = l().a;
      };
      sync();
      return h('div.item', null, box, h('label', { htmlFor: 'line-' + k, style: 'flex:1;min-width:0' }, k, h('small', { textContent: titleOf(k) })), swatch, axis);
    };
    sheet('Lines', [h('p.hint', { textContent: 'Tap a colour to change it. Channels of very different size need an axis of their own.' }), h('div', null, keys.map(row))], [['Done', null, true]]);
  }

  // ---- data ----

  request() {
    const c = this.cfg, main = this.keys[0] || '';
    return { id: this.id, x: c.x, y: main, ys: this.keys, cut: c.cut, range: this.view.x, width: Math.max(100, Math.round(this.canvas.clientWidth * 1.5)),
      mm: !!c.mm && !this.multi, ev: !!c.ev && !!main, vls: c.vls || null };
  }

  receive(p, data) {
    this.curves = p.curves.map(c => ({ ...c, x: data.subarray(c.at, c.at + c.n), y: data.subarray(c.at + c.n, c.at + 2 * c.n) }));
    const units = app.config.units || {}, main = this.curves[0];
    const text = main ? `${sig(main.last)} ${units[main.k] || ''}` : '–';
    this.last.textContent = text;
    this.value.textContent = text;
    if (this.multi) for (const c of this.curves) {
      const s = this.legend.querySelector(`[data-k="${c.k}"]`);
      if (s) (s.querySelector('em') || s.appendChild(h('em', { style: 'font-style:normal;color:var(--text2)' }))).textContent = `${sig(c.last, 7)} ${units[c.k] || ''}`;
    }
    if (this.cfg.ev) this.ev.textContent = `${main ? main.k + ': ' : ''}${p.ev || 'no values'} ${main && p.ev !== 'no values' ? units[main.k] || '' : ''}`;
    this.draw();
  }

  clear() {
    this.curves = [];
    this.draw();
  }

  // ---- drawing ----

  /** Visible range of x and of every y axis. */
  ranges() {
    const curves = this.curves;
    let x = this.view.x;
    if (!x) {
      let lo = Infinity, hi = -Infinity;
      const sorted = isTime(this.cfg.x) || this.cfg.x === 'index';
      for (const c of curves) {
        if (!c.n) continue;
        if (sorted) { lo = Math.min(lo, c.x[0]); hi = Math.max(hi, c.x[c.n - 1]); }
        else for (const v of c.x) { if (v < lo) lo = v; if (v > hi) hi = v; }
      }
      if (!(hi > lo)) { const m = finite(lo) ? lo : 0; lo = m - 0.5; hi = m + 0.5; }
      const pad = sorted ? 0 : 0.04 * (hi - lo);
      x = [lo - pad, hi + pad];
    }
    const y = [];
    for (let a = 0; a < this.axes; a++) {
      if (this.view.y[a]) { y.push(this.view.y[a]); continue; }
      let lo = Infinity, hi = -Infinity;
      for (const c of curves) if (this.axisOf(c.k) === a) for (let i = 0; i < c.n; i++) if (c.x[i] >= x[0] && c.x[i] <= x[1]) {
        const v = c.y[i];
        if (v < lo) lo = v;
        if (v > hi) hi = v;
      }
      if (!(hi >= lo)) { lo = 0; hi = 1; }
      const pad = hi > lo ? 0.06 * (hi - lo) : Math.max(Math.abs(hi) * 1e-6, 0.5);
      y.push([lo - pad, hi + pad]);
    }
    return { x, y };
  }

  draw() {
    const [c, w, hgt] = prepare(this.canvas);
    if (w < 60 || hgt < 50) return;
    const r = this.range = this.ranges(), units = app.config.units || {}, col = n => cssVar(n);
    const text = col('--text2'), grid = col('--border');
    const label = (k, multi) => multi ? '' : k + (units[k] ? ` (${units[k]})` : '');
    const top = 24, bottom = hgt - 34;
    if (!this.curves.some(q => q.n)) {
      c.fillStyle = text;
      c.textAlign = 'center';
      c.textBaseline = 'middle';
      c.fillText(!this.keys.length ? 'No lines chosen' : app.frame.connected ? 'Waiting for data' : 'No data yet. Connect a board or open a recording.', w / 2, hgt / 2);
      this.box = null;
      this.live.hidden = !this.view.x;
      return;
    }
    // y axes: the first one on the left, the others on the right
    const yt = r.y.map(([lo, hi]) => { const n = Math.max(2, (bottom - top) / 38), t = ticks(lo, hi, n); return t[0].length > 1 ? t : ticks(lo, hi, 2 * n); });
    const widths = yt.map(([t, d]) => Math.max(20, ...t.map(v => c.measureText(num(v, d)).width)) + 10);
    const L = Math.ceil(widths[0]) + 2;
    let R = w - 10;
    const right = [];
    for (let a = r.y.length - 1; a > 0; a--) { right[a] = R - widths[a] + 10; R -= widths[a]; }
    if (r.y.length > 1) R += 6;
    this.box = { L, R, top, bottom };
    const X = v => L + (v - r.x[0]) / (r.x[1] - r.x[0]) * (R - L);
    const Y = (v, a = 0) => bottom - (v - r.y[a][0]) / (r.y[a][1] - r.y[a][0]) * (bottom - top);
    this.X = X; this.Y = Y;
    c.lineWidth = 1;
    c.textBaseline = 'middle';
    // grid and labels
    c.fillStyle = text;
    c.strokeStyle = grid;
    c.beginPath();
    for (const v of yt[0][0]) { const y = Math.round(Y(v)) + 0.5; c.moveTo(L, y); c.lineTo(R, y); }
    const probe = c.measureText(num(r.x[1], 1)).width + 26;
    const [xt, xd] = ticks(r.x[0], r.x[1], Math.max(2, (R - L) / probe));
    for (const v of xt) { const x = Math.round(X(v)) + 0.5; c.moveTo(x, top); c.lineTo(x, bottom); }
    c.stroke();
    yt.forEach(([t, d], a) => {
      const line = this.multi && this.keys.filter(k => this.axisOf(k) === a);
      if (line && line.length === 1) c.fillStyle = col(this.colorOf(line[0]));  // a line alone on its axis: same colour
      c.textAlign = a ? 'left' : 'right';
      for (const v of t) c.fillText(num(v, d), a ? right[a] - 2 : L - 6, Y(v, a));
      c.textAlign = a ? 'right' : 'left';
      const keys = this.multi ? line : [this.cfg.y];
      if (keys.length) c.fillText(keys.map(k => label(k)).join(', '), a ? Math.min(w - 2, right[a] + widths[a] - 10) : 4, 8);
      c.fillStyle = text;
    });
    c.textAlign = 'center';
    for (const v of xt) { const x = X(v), half = c.measureText(num(v, xd)).width / 2; if (x + half < w - 1 && x - half > 0) c.fillText(num(v, xd), x, bottom + 10); }
    c.fillText(label(this.cfg.x), (L + R) / 2, bottom + 25);
    if (isTime(this.cfg.x) && app.frame.midnight != null && this.curves.some(q => q.n)) {  // clock times at the ends
      c.textAlign = 'left'; c.fillText(app.clock(r.x[0]), L, bottom + 25);
      c.textAlign = 'right'; c.fillText(app.clock(r.x[1]), R, bottom + 25);
    }

    c.save();
    c.beginPath();
    c.rect(L, top, R - L, bottom - top);
    c.clip();
    // events
    if (isTime(this.cfg.x)) {
      c.setLineDash([4, 4]);
      c.textAlign = 'left';
      for (const e of app.events) {
        if (e.t < r.x[0] || e.t > r.x[1]) continue;
        const x = Math.round(X(e.t)) + 0.5;
        c.strokeStyle = c.fillStyle = col(KIND_COLOR[e.kind] || '--text2');
        c.globalAlpha = 0.8;
        c.beginPath(); c.moveTo(x, top); c.lineTo(x, bottom); c.stroke();
        c.globalAlpha = 1;
        if (e.kind === 'note') c.fillText(e.text.length > 32 ? e.text.slice(0, 31) + '…' : e.text, x + 4, top + 9);
      }
      c.setLineDash([]);
    }
    // curves
    for (const q of this.curves) {
      const a = this.axisOf(q.k), sx = (R - L) / (r.x[1] - r.x[0]), sy = (bottom - top) / (r.y[a][1] - r.y[a][0]);
      const x0 = r.x[0], y0 = r.y[a][0];
      c.strokeStyle = c.fillStyle = col(this.colorOf(q.k));
      if (this.cfg.dots && !this.multi) {
        for (let i = 0; i < q.n; i++) c.fillRect(L + (q.x[i] - x0) * sx - 1.5, bottom - (q.y[i] - y0) * sy - 1.5, 3, 3);
        continue;
      }
      c.lineWidth = q.n < 1500 ? 1.5 : 1.1;
      c.beginPath();
      let pen = false;
      for (let i = 0; i < q.n; i++) {
        const v = q.y[i];
        if (v !== v) { pen = false; continue; }
        const px = L + (q.x[i] - x0) * sx, py = bottom - (v - y0) * sy;
        if (pen) c.lineTo(px, py); else c.moveTo(px, py);
        pen = true;
      }
      c.stroke();
    }
    c.lineWidth = 1.25;
    // limits
    const across = (v, color, dash, name) => {
      if (v == null || !finite(v)) return;
      const y = Y(v);
      c.strokeStyle = c.fillStyle = col(color);
      c.setLineDash(dash);
      c.beginPath(); c.moveTo(L, y); c.lineTo(R, y); c.stroke();
      c.setLineDash([]);
      if (name) {  // on a patch of background, so the curve does not cross the number
        const s = num(v, yt[0][1] + 1), ty = y + (y < top + 16 ? 10 : -9), tw = c.measureText(s).width;
        const ink = c.fillStyle;
        c.fillStyle = col('--surface');
        c.globalAlpha = 0.85;
        c.fillRect(R - tw - 8, ty - 8, tw + 8, 16);
        c.globalAlpha = 1;
        c.fillStyle = ink;
        c.textAlign = 'right';
        c.fillText(s, R - 4, ty);
      }
    };
    if (this.cfg.mm && this.curves[0] && this.curves[0].mm) for (const v of this.curves[0].mm) across(v, '--bad', [5, 4], true);
    if (this.cfg.lmm && !this.multi && this.curves[0]) {
      let lo = Infinity, hi = -Infinity;
      const q = this.curves[0];
      for (let i = 0; i < q.n; i++) if (q.x[i] >= r.x[0] && q.x[i] <= r.x[1]) { if (q.y[i] < lo) lo = q.y[i]; if (q.y[i] > hi) hi = q.y[i]; }
      if (hi >= lo) { across(lo, '--orange', [5, 4], true); across(hi, '--orange', [5, 4], true); }
    }
    across(this.cfg.ly, '--yellow', [], true);
    across(this.cfg.lg, '--green', [], true);
    if (this.cfg.vls) for (const v of this.cfg.vls) {
      const x = X(v);
      c.strokeStyle = c.fillStyle = col('--yellow');
      c.beginPath(); c.moveTo(x, top); c.lineTo(x, bottom); c.stroke();
      c.beginPath(); c.arc(x, bottom - 12, 5, 0, 7); c.fill();
    }
    c.restore();
    if (this.cross != null) this.drawCross(c, w);
    this.live.hidden = !this.view.x && !this.view.y.some(Boolean);
    this.live.textContent = app.frame.connected && isTime(this.cfg.x) ? 'Live' : 'Show all';
  }

  /** Values at the point that was tapped. */
  drawCross(c, w) {
    const { L, R, top, bottom } = this.box, r = this.range;
    if (this.cross < r.x[0] || this.cross > r.x[1]) return;
    const units = app.config.units || {}, rows = [];
    let at = this.cross;
    for (const q of this.curves) {
      if (!q.n) continue;
      let lo = 0, hi = q.n - 1;
      while (lo < hi) { const m = (lo + hi) >> 1; if (q.x[m] < this.cross) lo = m + 1; else hi = m; }
      if (lo > 0 && this.cross - q.x[lo - 1] < q.x[lo] - this.cross) lo--;
      if (!rows.length) at = q.x[lo];
      const pair = [q.y[lo]];  // an envelope has the minimum and the maximum at the same place
      if (lo + 1 < q.n && q.x[lo + 1] === q.x[lo]) pair.push(q.y[lo + 1]);
      else if (lo > 0 && q.x[lo - 1] === q.x[lo]) pair.unshift(q.y[lo - 1]);
      rows.push([this.multi ? q.k + ' ' : '', pair.map(v => sig(v, 8)).join(' … ') + ' ' + (units[q.k] || ''), this.colorOf(q.k)]);
      c.fillStyle = cssVar(this.colorOf(q.k));
      for (const v of pair) if (finite(v)) { c.beginPath(); c.arc(this.X(q.x[lo]), this.Y(v, this.axisOf(q.k)), 3.5, 0, 7); c.fill(); }
    }
    if (!rows.length) return;
    const x = this.X(at);
    c.strokeStyle = cssVar('--text2');
    c.beginPath(); c.moveTo(x, top); c.lineTo(x, bottom); c.stroke();
    const head = isTime(this.cfg.x) ? `${app.clock(at, 2)}  t = ${num(at, 3)} s` : `index ${num(at, 0)}`;
    const lines = [[head], ...rows];
    c.font = '500 12.5px Barlow';
    const width = Math.max(...lines.map(l => c.measureText(l.slice(0, 2).join('')).width)) + 16, height = 17 * lines.length + 8;
    const bx = Math.max(2, Math.min(w - width - 2, x > (L + R) / 2 ? x - width - 8 : x + 8)), by = top + 14;
    c.fillStyle = cssVar('--raised');
    c.strokeStyle = cssVar('--border');
    c.beginPath(); c.rect(bx, by, width, height); c.fill(); c.stroke();
    c.textAlign = 'left';
    c.fillStyle = cssVar('--text');
    lines.forEach((l, i) => c.fillText(l.slice(0, 2).join(''), bx + 8, by + 12.5 + 17 * i));
  }

  // ---- touch ----

  gestures() {
    const el = this.canvas, P = this.pointers;
    let mode = null, start = null, line = null, tapAt = 0;
    const pos = ev => { const b = el.getBoundingClientRect(); return { x: ev.clientX - b.left, y: ev.clientY - b.top }; };
    const unX = (px, r = start.r) => r.x[0] + (px - this.box.L) / (this.box.R - this.box.L) * (r.x[1] - r.x[0]);
    const unY = (py, a, r = start.r) => r.y[a][0] + (this.box.bottom - py) / (this.box.bottom - this.box.top) * (r.y[a][1] - r.y[a][0]);
    const begin = () => {
      const p = [...P.values()];
      start = { p: p.map(q => ({ ...q })), r: { x: [...this.range.x], y: this.range.y.map(v => [...v]) } };
      if (p.length === 2) mode = Math.abs(p[0].x - p[1].x) >= Math.abs(p[0].y - p[1].y) ? 'zoomX' : 'zoomY';
    };
    const apply = () => { app.hurry(); if (!this.drawing) { this.drawing = true; requestAnimationFrame(() => { this.drawing = false; this.draw(); }); } };

    el.addEventListener('pointerdown', ev => {
      if (!this.box || P.size >= 2) return;
      el.setPointerCapture(ev.pointerId);
      const p = pos(ev);
      P.set(ev.pointerId, p);
      mode = null;
      line = null;
      if (P.size === 1) {
        // a line close to the finger is dragged
        const c = this.cfg, near = [];
        if (finite(c.ly)) near.push([Math.abs(this.Y(c.ly) - p.y), 'ly']);
        if (finite(c.lg)) near.push([Math.abs(this.Y(c.lg) - p.y), 'lg']);
        if (c.vls) c.vls.forEach((v, i) => near.push([Math.abs(this.X(v) - p.x), i]));
        near.sort((a, b) => a[0] - b[0]);
        if (near.length && near[0][0] < 20 && p.x > this.box.L) line = near[0][1];
      }
      begin();
    });
    el.addEventListener('pointermove', ev => {
      if (!P.has(ev.pointerId) || !start) return;
      P.set(ev.pointerId, pos(ev));
      const p = [...P.values()], s = start.p;
      if (p.length === 1) {
        const dx = p[0].x - s[0].x, dy = p[0].y - s[0].y;
        if (!mode) {
          if (Math.hypot(dx, dy) < 7) return;
          mode = line != null ? 'line' : s[0].x < this.box.L ? 'panY' : Math.abs(dx) >= Math.abs(dy) ? 'panX' : 'scroll';
          if (mode === 'scroll') start.top = app.plotsEl.scrollTop;
        }
        if (mode === 'line') {
          if (line === 'ly' || line === 'lg') this.cfg[line] = unY(p[0].y, 0); else this.cfg.vls[line] = unX(p[0].x);
        } else if (mode === 'panX') {
          const d = unX(p[0].x) - unX(s[0].x);
          this.view.x = [start.r.x[0] - d, start.r.x[1] - d];
        } else if (mode === 'panY') {
          this.view.y = start.r.y.map((v, a) => { const d = unY(p[0].y, a) - unY(s[0].y, a); return [v[0] - d, v[1] - d]; });
        } else if (mode === 'scroll') {
          app.plotsEl.scrollTop = start.top - dy;
          return;
        }
      } else if (p.length === 2 && s.length === 2) {
        // the values under the two fingers stay under them
        if (mode === 'zoomX') {
          const a = unX(s[0].x), b = unX(s[1].x), d = p[1].x - p[0].x;
          if (Math.abs(d) < 12 || a === b) return;
          const k = (b - a) / d;
          if (!(k > 0)) return;
          const span = Math.max(k * (this.box.R - this.box.L), isTime(this.cfg.x) ? 1e-3 : 1e-9), x0 = a - (p[0].x - this.box.L) * k;
          this.view.x = [x0, x0 + span];
        } else {
          this.view.y = start.r.y.map((_v, i) => {
            const a = unY(s[0].y, i), b = unY(s[1].y, i), d = p[1].y - p[0].y;
            if (Math.abs(d) < 12 || a === b) return this.view.y[i] || start.r.y[i];
            const k = (b - a) / d;  // negative: y goes down on the screen
            if (!(k < 0)) return this.view.y[i] || start.r.y[i];
            const hi = a - (p[0].y - this.box.top) * k;
            return [hi + k * (this.box.bottom - this.box.top), hi];
          });
        }
      }
      apply();
    });
    const end = ev => {
      if (!P.delete(ev.pointerId)) return;
      if (ev.type === 'pointerup' && !mode && !P.size) {  // a tap
        if (ev.timeStamp - tapAt < 320) { tapAt = 0; return this.follow(); }
        tapAt = ev.timeStamp;
        const p = start.p[0], sorted = isTime(this.cfg.x) || this.cfg.x === 'index';
        const x = unX(p.x);
        this.cross = !sorted || p.x < this.box.L || (this.cross != null && Math.abs(this.X(this.cross) - p.x) < 14) ? null : x;
        this.draw();
      }
      if (mode === 'line') { app.savePlots(); app.hurry(); }
      if (P.size) begin(); else { mode = null; start = null; }
    };
    el.addEventListener('pointerup', end);
    el.addEventListener('pointercancel', end);
    el.addEventListener('wheel', ev => {  // mouse or touchpad
      if (!this.box) return;
      ev.preventDefault();
      const p = pos(ev), f = Math.exp(Math.max(-1, Math.min(1, ev.deltaY / 300))), r = this.range;
      const zoom = ([a, b], v) => [v - (v - a) * f, v + (b - v) * f];
      if (ev.shiftKey || p.x < this.box.L) this.view.y = r.y.map((v, a) => zoom(v, unY(p.y, a, r)));
      else this.view.x = zoom(r.x, unX(p.x, r));
      apply();
    }, { passive: false });
  }
}

/** Log-log plot with decades as grid, for the analysis. */
function drawLog(canvas, x, y, ref, xLabel, yLabel, dots) {
  const [c, w, hgt] = prepare(canvas);
  if (w < 80 || hgt < 60) return;
  const L = 58, R = w - 14, top = 20, bottom = hgt - 34, text = cssVar('--text2');
  c.fillStyle = text;
  c.textBaseline = 'middle';
  c.textAlign = 'left';
  c.fillText(yLabel, 6, 9);
  c.textAlign = 'center';
  c.fillText(xLabel, (L + R) / 2, bottom + 25);
  if (!x || !x.length) return;
  let y0 = Infinity, y1 = -Infinity;
  for (const v of ref ? [...y, ...ref] : y) if (v > 0) { y0 = Math.min(y0, v); y1 = Math.max(y1, v); }
  if (!(y1 > 0)) return;
  const lx = [Math.log10(x[0]), Math.log10(x[x.length - 1])], ly = [Math.log10(y0) - 0.08, Math.log10(y1) + 0.08];
  if (lx[1] - lx[0] < 0.01) lx[1] = lx[0] + 0.01;
  const X = v => L + (Math.log10(v) - lx[0]) / (lx[1] - lx[0]) * (R - L), Y = v => bottom - (Math.log10(v) - ly[0]) / (ly[1] - ly[0]) * (bottom - top);
  const marks = ([lo, hi], room) => {  // decades, and 2 and 5 where few of them show
    const out = [], few = hi - lo < 1.6 || room > 70 * (hi - lo) * 3;
    for (let d = Math.floor(lo); d <= hi; d++) for (const m of [1, 2, 5]) {
      const v = m * 10 ** d, l = Math.log10(v);
      if (l >= lo - 1e-9 && l <= hi + 1e-9) out.push([v, m === 1 || few]);
    }
    return out;
  };
  const name = v => { const s = String(Number(v.toPrecision(2))); return s.length > 6 ? v.toExponential(0).replace('e+', 'e') : s; };
  c.strokeStyle = cssVar('--border');
  c.lineWidth = 1;
  for (const [v, lab] of marks(lx, R - L)) {
    const px = Math.round(X(v)) + 0.5;
    c.globalAlpha = lab ? 1 : 0.4; c.beginPath(); c.moveTo(px, top); c.lineTo(px, bottom); c.stroke(); c.globalAlpha = 1;
    if (lab && px < w - 12) c.fillText(name(v), px, bottom + 10);
  }
  c.textAlign = 'right';
  for (const [v, lab] of marks(ly, bottom - top)) {
    const py = Math.round(Y(v)) + 0.5;
    c.globalAlpha = lab ? 1 : 0.4; c.beginPath(); c.moveTo(L, py); c.lineTo(R, py); c.stroke(); c.globalAlpha = 1;
    if (lab) c.fillText(name(v), L - 6, py);
  }
  c.save();
  c.beginPath(); c.rect(L, top - 2, R - L + 4, bottom - top + 4); c.clip();
  c.strokeStyle = c.fillStyle = cssVar('--s0');
  c.lineWidth = dots ? 1.75 : 1.1;
  c.beginPath();
  // more points than pixels at high frequencies: draw the span within each pixel
  let px = null, lo = 0, hi = 0;
  for (let i = 0; i < x.length; i++) {
    const q = X(x[i]), v = Y(y[i]);
    if (px != null && q - px < 0.6) { lo = Math.min(lo, v); hi = Math.max(hi, v); continue; }
    if (px != null && lo !== hi) { c.moveTo(px, lo); c.lineTo(px, hi); }
    if (px == null) c.moveTo(q, v); else c.lineTo(q, v);
    px = q; lo = hi = v;
  }
  if (lo !== hi) { c.moveTo(px, lo); c.lineTo(px, hi); }
  c.stroke();
  if (dots) for (let i = 0; i < x.length; i++) { c.beginPath(); c.arc(X(x[i]), Y(y[i]), 2.75, 0, 7); c.fill(); }
  if (ref) {
    c.strokeStyle = text;
    c.lineWidth = 1.25;
    c.setLineDash([5, 4]);
    c.beginPath(); c.moveTo(X(x[0]), Y(ref[0])); c.lineTo(X(x[x.length - 1]), Y(ref[1])); c.stroke();
    c.setLineDash([]);
  }
  c.restore();
}
