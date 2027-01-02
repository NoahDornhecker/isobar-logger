'use strict';
// The app: asks the engine for a frame several times a second and shows it.

const app = {
  config: {}, frame: {}, events: [], plots: [], tab: 'plots', wide: false,
  seen: { rev: 0, erev: 0, drev: 0, aid: 0, toast: 0 },
  plotsEl: $('plots'),

  async start() {
    for (const [b, i] of [['note', 'note'], ['more', 'more']]) $(b).append(icon(i));
    $('port').onclick = () => this.portSheet();
    $('connect').onclick = () => this.toggle();
    $('note').onclick = () => this.addNote();
    $('more').onclick = () => this.menu();
    $('statusText').onclick = $('statusMore').onclick = () => this.statusSheet();
    for (const [id, name, ic] of [['plots', 'Plots', 'plot'], ['events', 'Events', 'flag'], ['analysis', 'Analysis', 'spectrum'], ['settings', 'Settings', 'sliders']])
      $('nav').append(h('button', { 'data-tab': id, onclick: () => this.show(id) }, icon(ic), name));
    await this.loadConfig();
    this.setTheme(this.config.theme || 'dark', true);
    this.buildReadout();
    this.buildEvents();
    this.buildAnalysis();
    settingsPage.build($('settings'));
    settingsPage.update(this.config);
    const saved = this.config.plots;
    for (const p of Array.isArray(saved) ? saved : [{ type: 'single', x: 't', y: 'p' }, { type: 'single', x: 't', y: 'dt' }]) this.addPlot(p, true);
    this.show('plots');
    const wide = matchMedia('(min-width: 840px) and (min-height: 521px)');
    const fit = () => { this.wide = wide.matches; this.show(this.wide && this.tab === 'plots' ? 'settings' : this.tab); };
    wide.addEventListener('change', fit);
    if (wide.matches) fit();
    document.addEventListener('keydown', ev => this.key(ev));
    document.fonts.ready.then(() => this.plots.forEach(p => p.draw()));
    cmd('search');
    this.loop();
  },

  // ---- the loop ----

  hurry() { if (this.wake) this.wake(); this.soon = true; },

  async loop() {
    for (;;) {
      const t = performance.now();
      this.soon = false;
      if (!document.hidden) {
        try {
          await this.step();
          this.failed = 0;
        } catch (e) {
          if (++this.failed === 20) toast('The app’s engine does not answer: ' + e.message);
        }
      }
      const f = this.frame, every = document.hidden ? 1000 : this.soon ? 16 : f.connected || f.busy ? 66 : 300;
      await Promise.race([sleep(Math.max(8, every - (performance.now() - t))), new Promise(r => { this.wake = r; }).then(() => sleep(16))]);
    }
  },

  async step() {
    const visible = this.wide || this.tab === 'plots' ? this.plots : [];
    const q = { toast: this.seen.toast, plots: visible.map(p => p.request()) };
    const [f, data] = await getBinary('/api/frame?q=' + encodeURIComponent(JSON.stringify(q)));
    this.frame = f;
    const s = this.seen;
    if (f.rev !== s.rev) { s.rev = f.rev; await this.loadConfig(); settingsPage.update(this.config); this.plots.forEach(p => p.fill()); this.fillAnalysis(); }
    if (f.erev !== s.erev) { s.erev = f.erev; await this.loadEvents(); }
    if (f.drev !== s.drev) { if (s.drev) this.plots.forEach(p => { p.view = { x: null, y: [] }; p.cross = null; }); s.drev = f.drev; }
    if (f.aid !== s.aid) { s.aid = f.aid; await this.loadAnalysis(); }
    for (const [id, text] of f.toasts) { s.toast = id; toast(text); }
    for (const p of f.plots) { const v = this.plots.find(x => x.id === p.id); if (v) v.receive(p, data); }
    this.showFrame(f);
  },

  async loadConfig() {
    this.config = await getJson('/api/config');
    const c = this.config, p = c.ports.find(x => x.id === c.port);
    $('portName').textContent = p ? p.title : c.port.startsWith('usb:') || !c.port ? 'Choose a board' : c.port;
    this.port = p || (!c.port.startsWith('usb:') && c.port) ? c.port : '';
    // nothing chosen, or a board that is not plugged in any more: take the one on USB
    const usb = c.ports.find(x => x.kind === 'usb');
    if (!this.port && usb && !this.frame.connected) { this.port = usb.id; $('portName').textContent = usb.title; }
    if (this.portList) this.portList();
  },

  showFrame(f) {
    document.body.classList.toggle('on', !!f.connected);
    document.body.classList.toggle('lost', f.connected && f.alarm.includes('Connection to'));
    $('connect').textContent = f.connected ? 'Disconnect' : 'Connect';
    $('alarm').hidden = !f.alarm;
    if (f.alarm) $('alarm').textContent = 'Alarm: ' + f.alarm;
    $('statusText').textContent = f.busy || f.status;
    $('statusMore').replaceChildren(`${f.count}, ${f.gaps.charAt(0).toLowerCase() + f.gaps.slice(1)}, `, h('span', { textContent: f.rec.charAt(0).toLowerCase() + f.rec.slice(1), className: f.recOk ? '' : 'bad' }));
    const v = f.live || {};
    $('p').textContent = num(v.p, 2);
    const show = { dp: [true, signed(v.dp, 2) + ' Pa'], T: [true, num(v.T, 2) + ' °C'], RH: [f.hum, num(v.RH, 1) + ' %'], p2: [f.two, num(v.p2, 2)],
      d12: [f.two, signed(v.d12, 2) + ' Pa'], rate: [true, num(v.rate, 1) + ' Sa/s'], sigma: [true, num(v.sigma, 2) + ' Pa'] };
    for (const [k, [on, text]] of Object.entries(show)) { const e = $('v-' + k); e.textContent = text; e.parentNode.hidden = !on; }
    if (this.wide || this.tab === 'settings') settingsPage.frame(f);
    this.pbAnalyse.disabled = this.analysing && performance.now() - this.analysing < 20000;
  },

  buildReadout() {
    for (const [k, name] of [['dp', 'Δp vs 10 s median'], ['T', 'Temperature'], ['RH', 'Humidity'], ['p2', 'Sensor 2 (Pa)'], ['d12', 'p − p2'], ['rate', 'Sample rate'], ['sigma', 'Noise σ (2 s)']])
      $('values').append(h('div', null, h('dt', { textContent: name }), h('dd', { id: 'v-' + k, textContent: '–' })));
  },

  // ---- navigation ----

  show(tab) {
    if (this.wide && tab === this.tab && tab !== 'plots') tab = 'plots';  // beside the plots: tap again to close
    this.tab = tab;
    $('main').classList.toggle('split', this.wide && tab !== 'plots');
    for (const s of document.querySelectorAll('.tab')) s.classList.toggle('show', s.id === tab || (this.wide && s.id === 'plots'));
    for (const b of $('nav').children) b.setAttribute('aria-current', b.dataset.tab === tab);
    if (tab === 'analysis') this.analyse();
    this.hurry();
  },

  /** The back button. False: nothing left to go back from. */
  back() {
    if (sheets.length) { sheets[sheets.length - 1].close(); return true; }
    if (!this.wide && this.tab !== 'plots') { this.show('plots'); return true; }
    return false;
  },

  key(ev) {  // the shortcuts of the desktop viewer, for a keyboard
    const f = { F2: 'settings', F3: 'events', F4: 'analysis' }[ev.key];
    if (f) this.show(f);
    else if (ev.key === 'Escape') this.back();
    else if (ev.ctrlKey) {
      const run = { r: () => this.toggle(), o: () => this.openSheet(), s: () => this.saveSheet(), n: () => this.addNote(), l: () => this.clear(), p: () => this.addPlot({ type: 'single' }),
        m: () => this.addPlot({ type: 'multi' }), t: () => this.setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark') }[ev.key];
      if (!run) return;
      run();
    } else return;
    ev.preventDefault();
  },

  setTheme(name, first) {
    document.documentElement.dataset.theme = name;
    if (!first) cmd('ui', { key: 'theme', value: name });
    this.plots.forEach(p => p.draw());
    this.drawAnalysis();
    if (!first) settingsPage.sync();
  },

  menu() {
    const run = f => () => { s.close(); f(); }, light = document.documentElement.dataset.theme === 'light';
    const s = sheet('Isobar Logger', [
      item('plot', 'Add a plot', null, run(() => this.addPlot({ type: 'single' }))),
      item('multi', 'Add a plot with several y axes', null, run(() => this.addPlot({ type: 'multi' }))),
      item('close', 'Close all plots', null, run(() => { this.plots.slice().forEach(p => this.closePlot(p)); })),
      item('open', 'Open recordings', null, run(() => this.openSheet())),
      item('save', 'Save CSV', 'All samples in memory', run(() => this.saveSheet())),
      item('trash', 'Clear data', 'Files stay', run(() => this.clear())),
      item('theme', light ? 'Dark theme' : 'Light theme', null, run(() => this.setTheme(light ? 'dark' : 'light'))),
    ]);
  },

  // ---- connection ----

  toggle() {
    if (this.frame.connected) return cmd('disconnect');
    if (!this.port) return this.portSheet();
    this.show(this.wide ? 'plots' : this.tab === 'events' || this.tab === 'analysis' ? 'plots' : this.tab);
    return cmd('connect', { port: this.port });
  },

  portSheet() {
    if (this.frame.connected) return this.statusSheet();
    cmd('search');
    const list = h('div'), hint = h('p.hint');
    const go = port => { s.close(); this.port = port; cmd('connect', { port }); };
    const address = h('input', { type: 'text', placeholder: 'Address, e.g. 192.168.1.20', autocomplete: 'off', autocapitalize: 'off', spellcheck: false, inputMode: 'url',
      onkeydown: ev => ev.key === 'Enter' && address.value.trim() && go(address.value.trim()) });
    this.portList = () => {
      const c = this.config;
      list.replaceChildren(...c.ports.map(p => item(p.kind, p.title, p.more, () => go(p.id))));
      hint.textContent = c.searching ? 'Looking for boards on the WiFi …' : c.ports.length > 1 ? '' : 'No board found. Plug one in with a USB-OTG cable or adapter, or join the WiFi network it is on.';
      hint.hidden = !hint.textContent;
    };
    this.portList();
    const s = sheet('Connect to', [list, hint, h('div.row', null, h('div.grow', null, address), h('button.plain', { textContent: 'Connect', style: 'flex:none', onclick: () => address.value.trim() && go(address.value.trim()) }))],
      [['Search again', () => { cmd('search'); return false; }], ['Close']]);
    s.onclose = () => { this.portList = null; };
  },

  statusSheet() {
    const f = this.frame, line = (k, v) => h('div', null, h('small', { textContent: k, style: 'color:var(--text2)' }), h('p.val', { textContent: v, style: 'margin:0' }));
    sheet(f.connected ? 'Connected' : 'Status', [line('Status', f.status), line('Sensor', f.sensor), line('Samples', f.count), line('Gaps', f.gaps + '\n\n' + f.gapsMore), line('Recording', f.recText)],
      f.connected ? [['Disconnect', () => cmd('disconnect')], ['Close', null, true]] : [['Close', null, true]]);
  },

  // ---- data ----

  /** Local clock time of t (seconds since the record's UTC midnight). */
  clock(t, decimals = 0) {
    if (this.frame.midnight == null) return '';
    const k = 10 ** decimals, d = new Date((Math.floor((this.frame.midnight + t) * k) / k) * 1000), p = x => String(x).padStart(2, '0');
    return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}` + (decimals ? '.' + String(Math.round(d.getMilliseconds() / 1000 * k)).padStart(decimals, '0') : '');
  },

  async addNote() {
    const n = await cmd('noteTime');  // the time of the tap, not of when the text is finished
    if (n.t == null) return;
    const text = await askText(`Note at ${n.clock}`, '', 'Add note');
    if (text && text.trim()) cmd('addNote', { t: n.t, text });
  },

  async clear() {
    if (!this.frame.n || !await ask('Clear data', 'All samples and events leave the app. Files that were saved stay.', 'Clear')) return;
    const a = await cmd('clear');
    if (a.ask && await ask('Clear data', a.ask, 'Discard')) cmd('clear', { force: true });
  },

  async saveSheet() {
    const n = await cmd('saveName');
    if (!n.n) return toast('No samples yet. Connect to record some.');
    let share = false;
    const more = [h('p.hint', { textContent: `Goes to ${this.config.folder}, with a file each for sensor 2 and for the events if there are any.` }),
      this.config.canShare ? h('label.sw', null, h('span', { textContent: 'Share it afterwards' }), h('input', { type: 'checkbox', onchange: ev => { share = ev.target.checked; } })) : null].filter(Boolean);
    const name = await askText('Save CSV', n.name, 'Save', h('div', null, more));
    if (name) cmd('save', { name, share });
  },

  async openSheet() {
    const r = await cmd('recordings'), chosen = new Set();
    const day = t => new Date(t).toLocaleString([], { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
    const run = async (c, args) => {
      let a = await cmd(c, args);
      if (a.ask) { if (!await ask('Open a recording', a.ask, 'Discard')) return; a = await cmd(c, { ...args, force: true }); }
      this.show(this.wide ? this.tab : 'plots');
    };
    const list = r.files.map(f => h('label.item', null, h('input', { type: 'checkbox', disabled: false, onchange: ev => { if (ev.target.checked) chosen.add(f.name); else chosen.delete(f.name); } }),
      h('span', null, f.name, h('small', { textContent: `${day(f.time)}, ${size(f.size)}${f.s2 ? ', 2 sensors' : ''}${f.events ? ', with events' : ''}${f.now ? ', being written' : ''}` }))));
    const some = () => { if (chosen.size) return true; toast('Choose a recording first.'); return false; };
    const off = () => { if (!this.frame.connected) return true; toast('Disconnect first: opening a recording replaces the data shown.'); return false; };
    sheet('Recordings', [h('p.hint', { textContent: r.files.length ? `In ${r.folder}. Several files open as one record; sensor 2 and events files come along by themselves.` : `No recordings in ${r.folder} yet.` }), h('div', null, list)],
      [['Other files …', () => off() && void run('pick', {})], this.config.canShare && r.files.length ? ['Share', () => some() && void cmd('share', { files: [...chosen] })] : null,
        r.files.length ? ['Open', () => some() && off() && void run('open', { files: [...chosen] }), true] : null].filter(Boolean));
  },

  // ---- plots ----

  addPlot(cfg, quiet) {
    const p = new Plot(cfg);
    this.plots.push(p);
    this.layoutPlots();
    if (!quiet) {
      this.show(this.wide ? this.tab : 'plots');
      this.savePlots();
      p.el.scrollIntoView();
      if (p.multi && !p.keys.length) p.lineSheet();
    }
  },
  closePlot(p) {
    this.plots.splice(this.plots.indexOf(p), 1);
    p.el.remove();
    this.layoutPlots();
    this.savePlots();
  },
  layoutPlots() {
    for (const p of this.plots) if (!p.el.isConnected) this.plotsEl.append(p.el);
    const none = this.plotsEl.querySelector('.empty');
    if (this.plots.length) { if (none) none.remove(); }
    else if (!none) this.plotsEl.append(h('div.empty', null, 'No plots open.', h('br'), h('button.plain', { textContent: 'Add a plot', onclick: () => this.addPlot({ type: 'single' }) })));
  },
  savePlots() {
    clearTimeout(this.saveTimer);
    this.saveTimer = setTimeout(() => cmd('ui', { key: 'plots', value: this.plots.map(p => p.cfg) }), 400);
  },

  // ---- events ----

  buildEvents() {
    const c = () => this.config, sp = settingsPage, send = () => cmd('eventsCfg', { detect: c().detect, threshold: c().threshold });
    const thr = sp.number(() => c().threshold, v => { c().threshold = v; send(); }, 'Pa', { min: 0.2, max: 1000, 'aria-label': 'Threshold' });
    this.evCount = h('span.grow');
    this.evList = h('div');
    $('events').append(h('div.toolbar', null, sp.sw('Detect pulses', () => c().detect, v => { c().detect = v; send(); }), h('div.unit', null, 'above', thr), this.evCount,
      h('button.plain', { textContent: 'Clear list', style: 'min-height:34px;padding:0 12px;font-size:14px', onclick: async () => { if (this.events.length && await ask('Clear the list', 'The entries leave the app and the plots. Files keep them.', 'Clear')) cmd('clearEvents'); } })), this.evList);
  },

  async loadEvents() {
    const r = await getJson('/api/events'), pl = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
    this.events = r.events;
    this.evCount.textContent = pl(r.pulses, 'pulse') + (r.all > r.pulses ? `, ${r.all - r.pulses} other` : '');
    const pa = v => signed(v, 1) + ' Pa';
    const row = e => {
      const kind = { pulse: 'Pulse', note: 'Note', alarm: 'Alarm' }[e.kind] || e.kind;
      let more = e.text;
      if (e.kind === 'pulse') more = [`FWHM ${num(e.fwhm, 0)} ms`, `rise ${num(e.rise, 0)} ms`, `${num(e.dur, 2)} s long`,
        e.peak2 != null ? `sensor 2: ${pa(e.peak2)}` + (e.delay != null ? `, ${signed(e.delay, 0)} ms later`.replace('+', '') : '') : null].filter(Boolean).join(', ');
      return h('button.ev-row', { onclick: () => this.showTime(e.t) }, h('time', { textContent: e.clock }), h('b', null, h('i', { style: `background:var(${KIND_COLOR[e.kind] || '--text2'})` }), kind + (e.cls ? ` (${e.cls})` : '')),
        h('strong', { textContent: e.kind === 'pulse' ? pa(e.peak) : '' }), h('p', { textContent: more }));
    };
    const rows = r.events.slice().reverse().map(row);
    if (r.all > r.events.length) rows.push(h('p.hint', { style: 'padding:12px 14px', textContent: `The newest ${r.events.length} of ${r.all}. The events file has all of them.` }));
    if (!rows.length) rows.push(h('div.empty', { textContent: 'Door and window pulses appear here about 5 s after they happen, together with notes and alarms. Tap one to see it in the plots.' }));
    this.evList.replaceChildren(...rows);
  },

  showTime(t) {
    if (!this.wide) this.show('plots');
    this.plots.forEach(p => p.show(t));
  },

  // ---- analysis ----

  buildAnalysis() {
    this.anKey = h('select', { 'aria-label': 'Channel', onchange: () => { this.fillAnalysis(); this.analyse(); } });
    this.anRange = h('select', { 'aria-label': 'Range', onchange: () => this.analyse() },
      [[10, 'Last 10 s'], [60, 'Last minute'], [600, 'Last 10 minutes'], [3600, 'Last hour'], [0, 'All data']].map(([value, textContent]) => h('option', { value, textContent })));
    this.anRange.value = 60;
    this.anAuto = h('input', { type: 'checkbox' });
    this.pbAnalyse = h('button.primary', { textContent: 'Update', onclick: () => this.analyse() });
    this.cvAsd = h('canvas');
    this.cvAdev = h('canvas');
    this.anText = h('p.hint', { textContent: 'Noise density and Allan deviation of the chosen channel.' });
    $('analysis').append(h('div.controls', null, this.anKey, this.anRange, h('label.sw', null, h('span', { textContent: 'Every 2 s' }), this.anAuto), this.pbAnalyse), this.cvAsd, this.cvAdev, this.anText);
    const ro = new ResizeObserver(() => this.drawAnalysis());
    ro.observe(this.cvAsd);
    ro.observe(this.cvAdev);
    setInterval(() => { if (this.anAuto.checked && this.tab === 'analysis' && !document.hidden) this.analyse(); }, 2000);
    this.fillAnalysis();
  },
  fillAnalysis() {
    if (!this.anKey) return;
    const keys = this.config.keys.filter(k => !/^(t2?|seq2?|dt2?)$/.test(k)), v = this.anKey.value || 'p';
    fillList(this.anKey, keys.map(k => [k, k]), keys.includes(v) ? v : 'p');
  },
  analyse() {
    if (this.analysing && performance.now() - this.analysing < 20000) return;
    this.analysing = performance.now();
    cmd('analyse', { key: this.anKey.value, range: Number(this.anRange.value) });
  },
  async loadAnalysis() {
    const [r, data] = await getBinary('/api/analysis');
    this.analysing = 0;
    this.anText.textContent = r.text || '';
    const part = ([at, n], other) => [data.slice(at, at + n), data.slice(other, other + n)];
    this.result = r.f ? { ...r, F: part(r.f, r.asd), A: part(r.tau, r.adev) } : null;
    this.drawAnalysis();
  },
  drawAnalysis() {
    if (!this.cvAsd) return;
    const r = this.result, u = r ? r.unit : '', d = r && r.ref;
    drawLog(this.cvAsd, r && r.F[0], r && r.F[1], d ? [d, d] : null, 'f (Hz)', `Noise density (${u}/√Hz)`, false);
    const tau = r && r.A[0];
    drawLog(this.cvAdev, tau, r && r.A[1], d ? [tau[0], tau[tau.length - 1]].map(t => d / Math.sqrt(2 * t)) : null, 'τ (s)', `Allan deviation (${u})`, true);
  },
};

app.start();
