'use strict';
// The settings page. Sensor settings are a draft until "Apply settings" sends them; everything else takes effect at once.

const settingsPage = {
  draft: null,
  dirty: false,
  syncs: [],

  // ---- controls; each one follows the configuration unless it is being edited ----

  bind(el, get, set) {
    this.syncs.push(() => { if (document.activeElement !== el) set(el, get()); });
    return el;
  },
  text(get, save, attrs) {
    const el = h('input', { type: 'text', autocomplete: 'off', autocapitalize: 'off', spellcheck: false, ...attrs,
      onkeydown: ev => ev.key === 'Enter' && el.blur(), onchange: () => save(el.value.trim()) });
    return this.bind(el, get, (e, v) => { e.value = v ?? ''; });
  },
  number(get, save, unit, attrs) {
    const el = h('input', { type: 'number', inputMode: 'decimal', step: 'any', ...attrs,
      onkeydown: ev => ev.key === 'Enter' && el.blur(),
      onchange: () => {
        let v = Number(el.value);
        if (el.value === '' || !finite(v)) { el.value = get(); return; }
        if (attrs && attrs.min != null) v = Math.max(attrs.min, v);
        if (attrs && attrs.max != null) v = Math.min(attrs.max, v);
        el.value = v;
        save(v);
      } });
    this.bind(el, get, (e, v) => { e.value = v ?? ''; });
    const box = h('div.unit', null, el, unit || null);
    box.input = el;
    return box;
  },
  select(options, get, save) {
    const el = h('select', { onchange: () => { const o = options().find(x => String(x[0]) === el.value); save(o[0]); el.blur(); } });
    this.syncs.push(() => fillList(el, options(), get()));
    return el;
  },
  seg(options, get, save) {
    const el = h('div.seg', { role: 'group' }, options.map(([v, t]) => h('button', { textContent: t, onclick: () => save(v), 'data-v': v })));
    this.syncs.push(() => { const v = String(get()); for (const b of el.children) b.setAttribute('aria-pressed', b.dataset.v === v); });
    return el;
  },
  sw(label, get, save) {
    const el = h('input', { type: 'checkbox', onchange: () => save(el.checked) });
    this.syncs.push(() => { el.checked = !!get(); });
    const box = h('label.sw', null, h('span', { textContent: label }), el);
    box.input = el;
    return box;
  },
  show(el, when) { this.syncs.push(() => { el.hidden = !when(); }); return el; },
  enable(el, when) { this.syncs.push(() => { el.disabled = !when(); }); return el; },
  live(el, get) { this.syncs.push(() => { el.textContent = get(); }); return el; },
  field(label, control, hint) { return h('div.f', null, h('span', { textContent: label }), control, hint ? h('p.hint', { textContent: hint }) : null); },
  section(name, title, summary, open, ...children) {
    const d = h('details', { open, 'data-name': name }, h('summary', null, title, summary ? this.live(h('em'), summary) : null), h('div', null, children));
    return d;
  },

  // ---- draft of the sensor settings ----

  get sensor() { return this.draft.sensor === 'auto' ? app.config.detected : this.draft.sensor; },
  set(k, v) {
    this.draft[k] = v;
    this.snap();
    this.dirty = JSON.stringify(this.draft) !== JSON.stringify(app.config.settings);
    this.sync();
    this.predict();
  },
  /** Only values that the sensor has: snapped down, like the firmware does. */
  snap() {
    const d = this.draft, sp = app.config.specs[this.sensor], down = (v, o) => o.filter(x => x <= v).pop() ?? o[0];
    d.osr_p = down(d.osr_p, sp.osr);
    d.osr_t = down(d.osr_t, sp.osr);
    d.iir = down(d.iir, sp.iir);
    for (const [s, a] of [['sensor', 'addr'], ['s2_mode', 's2_addr']]) if (!this.addresses(d[s]).some(x => x[0] === d[a])) d[a] = 'auto';
  },
  addresses(sensor) {
    const specs = app.config.specs, list = specs[sensor] ? specs[sensor].addrs : [...new Set(['bmp581', 'bmp280', 'bme280'].flatMap(k => specs[k].addrs))];
    return [['auto', 'Auto'], ...list.map(a => [a, a])];
  },
  async predict() {
    const p = await cmd('predict', this.draft);
    for (const k of ['conv', 'rate', 'sigma', 'dens', 'f3db']) $('pred-' + k).textContent = p[k] || '–';
    $('perfNote').textContent = p.note || '';
    $('perfNote').hidden = !p.note;
  },
  apply() {
    this.dirty = false;
    cmd('apply', { settings: this.draft, clear: $('clearOnApply').checked });
    this.sync();
  },

  /** New configuration from the engine. */
  update(c) {
    const before = this.draft && this.sensor;
    if (!this.draft || !this.dirty) this.draft = { ...c.settings };
    this.snap();
    this.sync();
    if (before !== this.sensor || !this.predicted) { this.predicted = true; this.predict(); }
  },
  sync() { for (const s of this.syncs) s(); },

  // ---- the page ----

  build(root) {
    const c = () => app.config, d = () => this.draft, set = k => v => this.set(k, v);
    const save = (what, k) => v => { c()[what][k] = v; cmd(what, c()[what]); this.sync(); };
    const x = v => v === 0 ? 'Off' : '×' + v, osr = k => () => c().specs[this.sensor][k].map(v => [v, x(v)]);
    const cs = k => this.number(() => d()[k], v => this.set(k, Math.round(v)), null, { min: 0, max: 54, step: 1, inputMode: 'numeric' });
    const buttons = h('div.row', null, h('button.primary', { textContent: 'Apply settings', onclick: () => this.apply() }), h('button.plain', { textContent: 'Scan bus', onclick: () => cmd('scan') }));

    const cs1 = cs('cs'), cs2 = cs('s2_cs');
    this.syncs.push(() => { for (const e of [cs1, cs2]) e.input.max = c().csMax; });
    const connection = [
      this.field('Sensor', this.seg([['auto', 'Auto'], ['bmp280', 'BMP280'], ['bme280', 'BME280'], ['bmp581', 'BMP581']], () => d().sensor, set('sensor'))),
      this.field('Bus', this.seg([['i2c', 'I²C'], ['spi', 'SPI']], () => d().bus, set('bus'))),
      this.show(this.field('I²C address', this.select(() => this.addresses(d().sensor), () => d().addr, set('addr'))), () => d().bus === 'i2c'),
      this.show(this.field('SPI chip select', cs1), () => d().bus === 'spi'),
      this.show(this.live(h('p.hint'), () => c().csHint), () => d().bus === 'spi' || d().s2_bus === 'spi'),
      this.field('Bus clock', this.number(() => d().clk_khz, v => this.set('clk_khz', Math.round(v)), 'kHz', { min: 0, max: 20000 }),
        '0 is the default: I²C 1 MHz (XIAO 400 kHz, at most 800 kHz), SPI 10 MHz.'),
    ];
    const fixed = this.number(() => d().rate || this.lastRate || 100, v => { this.lastRate = v; this.set('rate', v); }, 'Hz', { min: 0.01, max: 1000 });
    const acquisition = [
      this.field('Pressure OSR', this.select(osr('osr'), () => d().osr_p, set('osr_p'))),
      this.field('Temperature OSR', this.select(osr('osr'), () => d().osr_t, set('osr_t'))),
      this.show(this.field('Humidity OSR', this.select(() => c().specs.bme280.osrH.map(v => [v, x(v)]), () => d().osr_h, set('osr_h'))), () => this.sensor === 'bme280'),
      this.field('IIR filter', this.select(() => c().specs[this.sensor].iir.map(v => [v, v ? 'Coefficient ' + v : 'Off']), () => d().iir, set('iir'))),
      this.field('Rate', this.seg([['max', 'Max'], ['fixed', 'Fixed']], () => d().rate > 0 ? 'fixed' : 'max', v => this.set('rate', v === 'max' ? 0 : this.lastRate || 100))),
      this.show(this.field('', fixed), () => d().rate > 0),
    ];
    const second = this.show(h('div', { style: 'display:grid;gap:12px;border-top:1px solid var(--border);padding-top:14px' },
      h('strong', { textContent: 'Second sensor', style: 'font-weight:600' }),
      this.seg([['off', 'Off'], ['auto', 'Auto'], ['bmp280', 'BMP280'], ['bme280', 'BME280'], ['bmp581', 'BMP581']], () => d().s2_mode, set('s2_mode')),
      this.show(h('div', { style: 'display:grid;gap:12px' },
        this.field('Bus', this.seg([['i2c', 'I²C'], ['spi', 'SPI']], () => d().s2_bus, set('s2_bus'))),
        this.show(this.field('I²C address', this.select(() => this.addresses(d().s2_mode), () => d().s2_addr, set('s2_addr'))), () => d().s2_bus === 'i2c'),
        this.show(this.field('SPI chip select', cs2), () => d().s2_bus === 'spi')), () => d().s2_mode !== 'off'),
      h('p.hint', { textContent: 'Uses the acquisition settings above. On the same I²C bus the two sensors need different addresses (BMP581: SDO low = 0x46, high = 0x47) and share the bus clock.' }),
      this.field('p − p2 offset', h('div.row', null, this.live(h('span.grow'), () => c().offset ? signed(c().offset, 2) + ' Pa' : 'none'),
        h('button.plain', { textContent: 'Zero', style: 'flex:none', onclick: () => cmd('zero', { on: true }) }),
        h('button.plain', { textContent: 'Reset', style: 'flex:none', onclick: () => cmd('zero', { on: false }) })),
        'Zero takes the median of p − p2 over the last 10 s as the offset and subtracts it from p − p2. p and p2 stay as measured.')), () => c().s2show);
    const clear = this.sw('Clear data on apply', () => c().clearOnApply, v => { c().clearOnApply = v; });
    clear.input.id = 'clearOnApply';

    const row = (k, name) => h('tr', null, h('td', { textContent: name }), h('td', { id: 'pred-' + k, textContent: '–' }), h('td', { id: 'meas-' + k }));
    const perf = [h('table.perf', null, h('tr', null, h('th'), h('th', { textContent: 'Datasheet' }), h('th', { textContent: 'Measured' })),
      row('conv', 'Conversion'), row('rate', 'Sample rate'), row('sigma', 'Noise σ'), row('dens', 'Noise density'), row('f3db', 'IIR −3 dB')), h('p.hint', { id: 'perfNote', hidden: true }),
      h('p.hint', { textContent: 'Measured: jitter of the sample spacing, rate without gaps, and σ over the last 2 s with a linear trend removed.' })];

    const name = this.text(() => c().board.name, v => cmd('nameBoard', { name: v }), { maxLength: 24 });
    this.enable(name, () => c().board.editable);
    this.syncs.push(() => { name.placeholder = c().board.editable ? 'Not named' : c().board.id ? 'Not named' : app.frame.connected ? 'This port has no board ID' : 'Connect a board to name it'; });
    const device = [
      this.field('Board name', name, 'E.g. where it stands. It is remembered by the board’s ID and goes into the name and the header of the files.'),
      this.field('Board ID', this.live(h('span.val'), () => c().board.id || '–')),
      this.field('Sensor 1', this.live(h('span.val'), () => c().applied)),
      this.show(this.field('Sensor 2', this.live(h('span.val'), () => c().applied2)), () => c().s2show),
      this.field('On the bus', this.live(h('span.val'), () => c().found.length ? c().found.join('\n') : c().scanned ? 'Nothing found' : '–')),
    ];

    const wf = () => c().wifi || { networks: [] }, usb = () => wf().link === 'usb';
    const ssid = h('input', { type: 'text', placeholder: 'Network name', autocomplete: 'off', autocapitalize: 'off', spellcheck: false });
    const pass = h('input', { type: 'password', maxLength: 64, placeholder: 'Empty for an open network', autocomplete: 'off' });
    let joined = 0, listed = false;
    this.syncs.push(() => {
      if (!ssid.value && wf().ssid && document.activeElement !== ssid) ssid.value = wf().ssid;
      if (wf().joined > joined) pass.value = '';
      joined = wf().joined || 0;
      if (listed && c().wifi && !wf().searching) {  // the answer to "Find"
        listed = false;
        if (wf().networks.length) {
          const s = sheet('Networks the board receives', wf().networks.map(n => item('wifi', n.ssid, `${n.rssi} dBm` + (n.sec === 'open' ? ', open' : n.sec === 'enterprise' ? ', needs a user name: not supported' : ''),
            () => { ssid.value = n.ssid; s.close(); })), [['Cancel']]);
        }
      }
    });
    const find = this.live(h('button.plain', { style: 'flex:none', onclick: () => { listed = true; cmd('wifiFind'); } }), () => wf().searching ? 'Searching' : 'Find');
    const sleepSw = this.sw('Radio sleep', () => wf().sleep, v => cmd('wifiSleep', { on: v }));
    const wifi = [
      this.show(h('div', { style: 'display:grid;gap:12px' },
        this.field('Network', h('div.row', null, h('div.grow', null, ssid), find)),
        this.field('Password', pass),
        this.sw('Show password', () => pass.type === 'text', v => { pass.type = v ? 'text' : 'password'; }),
        h('div.row', null, h('button.primary', { textContent: 'Save on board', onclick: () => cmd('wifiJoin', { ssid: ssid.value, password: pass.value }) }),
          this.enable(h('button.plain', { textContent: 'Forget', onclick: () => cmd('wifiForget') }), () => wf().saved)),
        h('p.hint', { textContent: 'The password goes to the board over USB and is stored there, unencrypted. The app does not save it.' })), usb),
      this.show(sleepSw, () => wf().sleep != null),
      this.show(h('p.hint', { textContent: 'Lets the radio sleep between data packets: the case stays cooler, and the data arrives every 0.25 s.' }), () => wf().sleep != null),
      this.live(h('p.val', { id: 'wifiText', style: 'margin:0' }), () => wf().text || ''),
      this.show(h('button.plain', { textContent: 'Switch to WiFi', onclick: () => cmd('wifiUse') }), () => usb() && wf().address),
    ];
    this.syncs.push(() => $('wifiText').classList.toggle('bad', wf().ok === false));

    const filters = [
      this.field('Low-pass (p_lp)', this.number(() => c().filters.lp_s, v => { c().filters.lp_s = v; cmd('filters', c().filters); }, 's', { min: 0, max: 600 }), 'Moving average of p over this time. 0 is off.'),
      this.field('High-pass (p_hp)', this.number(() => c().filters.hp_s, v => { c().filters.hp_s = v; cmd('filters', c().filters); }, 's', { min: 0.1, max: 86400 }), 'p minus its moving average over this time: removes the weather drift.'),
      h('p.hint', { textContent: 'Extra channels for the plots, also for sensor 2 (p_lp2, p_hp2). The files stay raw.' }),
    ];

    const rec = k => save('recording', k), on = () => c().recording.enabled, alone = (e, w) => this.enable(e, w);
    const keep = [[1, 'Last hour'], [6, 'Last 6 hours'], [24, 'Last 24 hours'], [0, 'Everything']], every = [[1, 'Every hour'], [6, 'Every 6 hours'], [24, 'Every day']];
    const recording = [
      this.sw('Save all samples automatically', on, rec('enabled')),
      this.field('Folder', alone(this.text(() => c().recording.folder, rec('folder'), { placeholder: 'Documents/Isobar logs' }), on), 'In Documents or Download, so other apps and a computer can read the files.'),
      this.field('New file', alone(this.select(() => every, () => c().recording.every_h, rec('every_h')), on)),
      this.sw('Compress finished files (.csv.gz)', () => c().recording.compress, rec('compress')),
      this.field('In memory', alone(this.select(() => keep, () => c().recording.keep_h, rec('keep_h')), on), 'Older samples leave the plots but stay in the files. An hour at 500 Sa/s takes about 90 MB of the phone’s storage while the app runs.'),
      h('p.hint', { id: 'recText' }),
      h('button.plain', { textContent: 'Show the recordings', onclick: () => app.openSheet() }),
    ];

    const al = k => save('alarms', k), av = k => () => c().alarms[k];
    const alarms = [
      this.sw('Pressure outside a range', av('pressure'), al('pressure')),
      this.show(this.field('Range', h('div.row', null, this.number(av('p_min'), al('p_min'), null, { min: 30000, max: 125000 }), '–', this.number(av('p_max'), al('p_max'), 'Pa', { min: 30000, max: 125000 })), 'The mean of the last second counts, so a door pulse does not trigger it.'), av('pressure')),
      this.sw('A sensor stops sending (2 s)', av('stopped'), al('stopped')),
      this.sw('Strong pulse', av('pulse'), al('pulse')),
      this.show(this.field('Stronger than', this.number(av('pulse_pa'), al('pulse_pa'), 'Pa', { min: 0.5, max: 10000 }), 'Needs “Detect pulses” on the Events page.'), av('pulse')),
      this.sw('Beep when an alarm starts', av('sound'), al('sound')),
    ];

    const le = k => save('leco', k), lv = k => () => c().leco[k];
    const leco = [
      this.sw('Publish live values', lv('enabled'), le('enabled')),
      this.field('Name', this.text(lv('name'), le('name'))),
      this.field('Host', this.text(lv('host'), le('host'), { placeholder: 'e.g. 192.168.1.10' }), 'Computer running the Coordinator and the proxy server.'),
      this.field('Namespace', this.text(lv('namespace'), le('namespace'), { placeholder: 'from the Coordinator' })),
      this.field('Rate', this.number(lv('rate'), le('rate'), 'Hz', { min: 1, max: 200 }), 'About twice the DataLogger’s rate, so each of its data points gets a value.'),
      h('p.val', { id: 'lecoText', style: 'margin:0' }),
      this.live(h('p.hint'), () => 'DataLogger variables: ' + c().lecoVars),
    ];

    const about = [
      this.sw('Light theme', () => document.documentElement.dataset.theme === 'light', v => app.setTheme(v ? 'light' : 'dark')),
      this.sw('Keep the screen on while connected', () => c().screen, v => { c().screen = v; cmd('ui', { key: 'screen', value: v }); }),
      h('p.hint', { textContent: 'Isobar Logger for Android 1.3. MIT License, © 2026 Noah Dornhecker. Font: Barlow, SIL Open Font License 1.1.' }),
    ];

    const osrText = () => { const s = d(); return `OSR ×${s.osr_p}/×${s.osr_t}, IIR ${s.iir || 'off'}, ${s.rate > 0 ? s.rate + ' Hz' : 'max rate'}`; };
    root.append(
      this.section('sensor', 'Sensor', () => osrText(), true, connection, acquisition, second, clear, buttons),
      this.section('perf', 'Performance', null, true, perf),
      this.section('device', 'Board', () => c().board.name || c().board.id || '', false, device),
      this.show(this.section('wifi', 'WiFi of the board', () => wf().ssid || '', false, wifi), () => !!c().wifi),
      this.section('recording', 'Recording', () => on() ? 'On' : 'Off', false, recording),
      this.section('alarms', 'Alarms', () => ['pressure', 'stopped', 'pulse'].filter(k => c().alarms[k]).map(k => ({ pressure: 'range', stopped: 'no data', pulse: 'pulse' }[k])).join(', ') || 'Off', false, alarms),
      this.section('filters', 'Display filters', () => `${c().filters.lp_s} s, ${c().filters.hp_s} s`, false, filters),
      this.section('leco', 'LECO', () => c().leco.enabled ? 'On' : 'Off', false, leco),
      this.section('about', 'Appearance and about', null, false, about),
      this.show(h('div', { id: 'applyBar' }, h('span', { textContent: 'Not sent to the board yet' }),
        h('button.plain', { textContent: 'Discard', onclick: () => { this.dirty = false; this.draft = { ...c().settings }; this.sync(); this.predict(); } }),
        h('button.primary', { textContent: 'Apply', onclick: () => this.apply() })), () => this.dirty));
  },

  /** Values that change all the time. */
  frame(f) {
    const v = f.live || {}, set = (k, t) => { $('meas-' + k).textContent = t; };
    set('conv', finite(v.jitter_us) ? `±${v.jitter_us.toFixed(0)} µs` : '');
    set('rate', finite(v.rate) ? v.rate.toFixed(1) + ' Sa/s' : '');
    set('sigma', finite(v.sigma) ? v.sigma.toFixed(2) + ' Pa' : '');
    set('dens', finite(v.sigma) && v.rate ? (v.sigma / Math.sqrt(v.rate / 2) * 1e3).toFixed(0) + ' mPa/√Hz' : '');
    $('recText').textContent = f.recText;
    $('recText').classList.toggle('bad', !f.recOk);
    $('lecoText').textContent = f.leco;
    $('lecoText').classList.toggle('bad', !f.lecoOk);
  },
};
