// The page: holds what is known of the server and ties the globe, the panels and the time bar to the shared view.
import {$, h, api, act, toast, clock, age, phone, keepAwake} from './util.js';
import {t, translate} from './i18n.js';
import {Shared} from './view.js';
import {Globe, stamp} from './bridge.js';
import {look, ground, compass} from './orbit.js';
import {SatList} from './sidebar.js';
import {Passes} from './passes.js';
import {SatPanel} from './satpanel.js';
import {Sky} from './sky.js';
import {TimeBar} from './timebar.js';
import {Timeline} from './timeline.js';
import {sourcesDialog, uploadFile, refreshSources} from './sources.js';
import {welcome, glossary} from './guide.js';
import {settingsDialog, robotDialog, helpDialog} from './settings.js';

const IMAGERY = [
  ['offline', 'Offline map'],
  ['bluemarble', 'Blue Marble'],
  ['satellite', 'Satellite'],
  ['streets', 'Streets'],
  ['dark', 'Dark'],
];
const TABS = ['passes', 'satellites', 'sky'];

class App {
  settings = null;
  sources = [];
  sats = new Map(); // the followed set, plus the selected one if it is not in it
  catalog = null; // every satellite, read when it is needed
  globeSent = {};
  tab = 'passes';

  async start() {
    translate(document);
    this.view = new Shared({
      view: (a, b, info) => this.onView(a, b, info),
      online: ok => this.onOnline(ok),
      reload: kind => this.reload(kind),
      screenshot: id => this.screenshot(id),
    });
    this.globe = new Globe({
      ready: () => this.syncGlobe(true),
      pick: id => this.select(id),
      place: (lat, lon) => this.placing?.at(lat, lon),
      error: msg => toast(`${t('Globe')}: ${msg}`),
      camera: kind => {
        if (this.view.view.camera !== kind) this.view.set({camera: kind});
      },
    });
    this.list = new SatList(this);
    this.passes = new Passes(this);
    this.satPanel = new SatPanel(this);
    this.sky = new Sky(this);
    this.bar = new TimeBar(this);
    this.timeline = new Timeline(this);
    this.controls();
    keepAwake();
    document.addEventListener('visibilitychange', () => keepAwake());
    await this.loadState();
    await this.loadSatellites();
    this.view.connect();
    this.showTab(this.view.view.panel, !phone());
    this.onView(this.view.view, this.view.view, {first: true, mine: true});
    this.passes.load();
    this.timeline.load();
    let tick = 0;
    setInterval(() => this.tick(tick++), 250);
    welcome(this);
  }

  get station() {
    return this.settings?.stations[this.settings.station] || null;
  }
  get selected() {
    return this.view.view.selected;
  }
  sat(id) {
    return this.sats.get(id) || this.catalog?.get(id) || null;
  }

  async loadState(withView = true) {
    const s = await api('state');
    this.settings = s.settings;
    this.sources = s.sources;
    this.counts = s.counts;
    clock.utc = !!this.settings.utc;
    if (withView && s.view) this.view.view = s.view;
    this.showHeader();
    this.list.options();
  }
  async loadCatalog() {
    this.catalog ||= new Map((await api('satellites?view=0')).map(s => [s.id, s]));
    return this.catalog;
  }
  async loadSatellites() {
    this.sats = new Map((await api('satellites?view=1')).map(s => [s.id, s]));
    this.globeSent.sats = null;
    await this.includeSelected();
    this.list.refresh();
    this.syncGlobe();
  }
  async includeSelected() {
    const id = this.selected;
    if (id == null || this.sats.has(id)) return;
    const found = (await this.loadCatalog()).get(id);
    if (found) {
      this.sats.set(id, found);
      this.globeSent.sats = null;
      this.list.refresh();
    }
  }

  async reload(kind) {
    try {
      if (kind === 'sources') {
        await this.loadState(false);
        refreshSources(this);
      } else if (kind === 'catalog') {
        this.catalog = null;
        await this.loadState(false);
        await this.loadSatellites();
        this.satPanel.load(true);
        this.passes.load();
        this.timeline.load();
        refreshSources(this);
      } else if (kind === 'passes') {
        await this.loadState(false);
        this.syncGlobe();
        this.passes.load();
        this.timeline.load();
        this.satPanel.load(true);
      }
    } catch (e) {
      toast(e.message);
    }
  }
  async onOnline(ok) {
    $('offline').hidden = ok;
    if (ok && this.lost) {
      this.lost = false;
      this.view.seen = false;
      this.view.pending = {};
      await this.reload('catalog');
      this.syncGlobe(true);
    }
    if (!ok) this.lost = true;
  }

  // ---- the view

  onView(before, v, {mine, by, first}) {
    const changed = k => JSON.stringify(before[k]) !== JSON.stringify(v[k]);
    const timeChanged = ['live', 'simMs', 'atMs', 'rate'].some(changed);
    this.syncGlobe(first);
    if (changed('selected') || first) {
      this.includeSelected().then(() => {
        this.list.mark();
        this.syncGlobe();
        this.satPanel.load();
        this.sky.draw();
      });
    }
    if (changed('panel') && !first) this.showPanel(v.panel, !(mine && phone()));
    if (changed('pass')) this.passes.viewPass(v.pass, !(mine && phone()));
    if (timeChanged) {
      this.bar.show();
      this.passes.timeMoved();
      this.timeline.draw();
    }
    for (const b of $('cams').children) b.setAttribute('aria-pressed', String(b.dataset.cam === v.camera));
    for (const b of $('modes').children) b.setAttribute('aria-pressed', String(b.dataset.mode === v.options.mode));
    $('imagery').value = v.options.imagery;
    this.showLayers();
    $('note').hidden = !v.note;
    $('noteText').textContent = v.note ? `${v.note.by && v.note.by !== 'user' ? `🤖 ${v.note.by}: ` : ''}${v.note.text}` : '';
    const view = o => JSON.stringify([o.live, o.live ? 0 : o.simMs, o.rate, o.selected, o.pass, o.camera, o.options, o.note]);
    if (!first && !mine && view(before) !== view(v)) this.external(by);
  }
  /** Somebody else changed what is seen: say so, without getting in the way. */
  external(by) {
    if (!by) return;
    const n = $('notice');
    n.textContent = by === 'user' ? t('View changed from another window') : `🤖 ${t('View changed by {who}', {who: by})}`;
    n.hidden = false;
    clearTimeout(this.noticeTimer);
    this.noticeTimer = setTimeout(() => (n.hidden = true), 4000);
  }

  /** Sends to the globe what differs from what it has. */
  syncGlobe(force) {
    const v = this.view.view,
      sent = this.globeSent,
      g = this.globe;
    if (force) for (const k of Object.keys(sent)) delete sent[k];
    const once = (key, value, fn) => {
      const s = JSON.stringify(value);
      if (sent[key] !== s) {
        sent[key] = s;
        fn();
      }
    };
    if (!sent.sats) {
      sent.sats = true;
      sent.selected = undefined;
      g.call(
        'setSatellites',
        [...this.sats.values()].map(s => ({id: s.id, name: s.name, color: s.color, omm: s.omm})),
      );
    }
    const s = this.settings;
    if (s) {
      const list = s.stations
        .map((st, i) => ({name: st.name, lat: st.lat, lon: st.lon, altM: st.alt_m, active: i === s.station}))
        .filter((st, i) => i === s.station || i === s.second_station);
      once('stations', list, () => g.call('setStations', list));
    }
    once('clock', [v.live, v.live ? 0 : v.simMs, v.live ? 0 : v.atMs, v.rate], () => g.call('setClock', this.view.now(), v.live ? 1 : v.rate));
    once('selected', v.selected, () => g.call('select', v.selected));
    const arc = v.pass && v.pass.id === v.selected ? {fromMs: v.pass.fromMs, toMs: v.pass.toMs} : null;
    const options = {...v.options, passArc: arc};
    once('options', options, () => g.call('setOptions', options));
    // Only a change of the camera moves it: the user may have moved it by hand since.
    once('camera', [v.camera, ['follow', 'sky'].includes(v.camera) ? v.selected : 0], () => g.call('camera', v.camera));
  }

  select(id) {
    if (id === this.selected) return;
    this.view.set({selected: id, pass: this.view.view.pass?.id === id ? this.view.view.pass : null});
  }
  flyTo(id) {
    if (phone()) this.closeSheets();
    this.select(id);
    this.view.set({camera: 'free'});
    this.globe.call('flyTo', id);
  }

  /** Puts the whole page on one pass: the globe goes a little before it rises. */
  simulate(p) {
    if (phone()) this.closeSheets();
    this.view.set({
      selected: p.id,
      pass: {id: p.id, fromMs: p.aos, tcaMs: p.tca, toMs: p.los},
      live: false,
      simMs: p.aos - 30e3,
      rate: 10,
      camera: 'follow',
    });
  }

  async screenshot(id) {
    try {
      const v = this.view.view,
        now = this.view.now(),
        s = this.sat(v.selected),
        at = s && look(s, this.station, now);
      const lines = [`${stamp(now)} ${clock.utc ? 'UTC' : t('local')}`];
      if (s) lines.push(at ? `${s.name}  az ${at.az.toFixed(0)}°  el ${at.el.toFixed(0)}°  ${at.range.toFixed(0)} km` : s.name);
      const url = await this.globe.capture(lines, v.note?.text);
      this.view.send({type: 'screenshot', id, png: url.slice(url.indexOf(',') + 1)});
    } catch (e) {
      this.view.send({type: 'screenshot', id, error: e.message});
    }
  }

  // ---- the page

  async saveSettings(patch) {
    const s = await act('settings', 'POST', patch);
    if (!s) return false;
    const before = this.settings;
    this.settings = s;
    clock.utc = !!s.utc;
    this.showHeader();
    this.list.options();
    this.bar.show();
    if (s.follow !== before.follow || JSON.stringify([s.favourites, s.groups]) !== JSON.stringify([before.favourites, before.groups]))
      await this.loadSatellites();
    else this.list.refresh();
    this.syncGlobe();
    this.passes.load();
    this.timeline.load();
    this.satPanel.load(true);
    return true;
  }

  showHeader() {
    const st = this.station;
    $('stationBtn').textContent = st
      ? `📍 ${st.name}${this.settings.station_chosen === false ? ` (${t('set yours')})` : ''}`
      : `📍 ${t('No station')}`;
    const bad = this.sources.filter(s => s.enabled && s.error).length;
    const newest = Math.max(0, ...this.sources.filter(s => s.enabled && s.kind !== 'manual').map(s => s.newest_epoch));
    const a = age(newest);
    $('status').replaceChildren(
      newest ? h('span', {class: a.cls}, `${t('orbit data')}: ${a.text} · ${a.word}`) : '',
      bad ? h('span', {class: 'bad'}, ` ⚠ ${t('{n} sources with errors', {n: bad})}`) : '',
    );
    $('clock').title = `${t('Change between UTC and local time')} (${clock.utc ? 'UTC' : t('local')})`;
  }

  showPanel(panel, reveal = true) {
    for (const d of document.querySelectorAll('dialog')) if (panel !== 'sources' && panel !== 'settings') d.close();
    if (panel === 'sources') sourcesDialog(this);
    else if (panel === 'settings') settingsDialog(this);
    else this.showTab(panel, reveal);
  }
  showTab(name, reveal = true) {
    if (!TABS.includes(name)) return;
    this.tab = name;
    for (const b of document.querySelectorAll('.ptabs button')) b.setAttribute('aria-selected', String(b.dataset.tab === name));
    for (const n of TABS) $('tab-' + n).hidden = n !== name;
    if (reveal) this.column('right', true);
    ({passes: this.passes, satellites: this.satPanel, sky: this.sky})[name].shown();
  }
  openTab(name) {
    this.showTab(name);
    this.view.set({panel: name});
  }
  column(side, open = $(side).hidden) {
    $(side).hidden = !open;
    $(side + 'Btn').setAttribute('aria-pressed', String(open));
    // On a phone one sheet at a time, and it is not remembered: the globe is what is seen first.
    if (!phone()) localStorage['ws' + side] = open ? '1' : '0';
    else if (open) this.column(side === 'left' ? 'right' : 'left', false);
  }
  closeSheets() {
    this.column('left', false);
    this.column('right', false);
  }
  menu(open) {
    $('tools').classList.toggle('open', open);
    $('menuBtn').setAttribute('aria-expanded', String(open));
  }

  showLayers() {
    const o = this.view.view.options,
      set = patch => this.view.set({options: patch});
    if ($('layers').hidden || ($('layers').contains(document.activeElement) && document.activeElement.tagName === 'SELECT')) return;
    const choice = (key, label, values) =>
      h(
        'label',
        {},
        t(label),
        h(
          'select',
          {onchange: e => set({[key]: key === 'tracks' ? +e.target.value : e.target.value})},
          values.map(([v, n]) => h('option', {value: v, selected: o[key] === v}, t(n))),
        ),
      );
    const which = [
      ['none', 'None'],
      ['selected', 'Selected'],
      ['all', 'All'],
    ];
    $('layers').replaceChildren(
      h('label', {}, t('Day and night'), h('input', {type: 'checkbox', checked: o.lighting, onchange: e => set({lighting: e.target.checked})})),
      choice('labels', 'Names', which),
      choice('orbits', 'Orbits', which),
      choice('footprints', 'Footprints', which),
      choice('tracks', 'Ground track ahead', [
        [0, 'None'],
        [1, '1 orbit'],
        [2, '2 orbits'],
        [3, '3 orbits'],
        [5, '5 orbits'],
      ]),
    );
  }

  controls() {
    $('leftBtn').onclick = () => this.column('left');
    $('rightBtn').onclick = () => this.column('right');
    for (const side of ['left', 'right']) if (phone() || localStorage['ws' + side] === '0') this.column(side, false);
    for (const b of document.querySelectorAll('.sheetclose')) b.onclick = () => this.column(b.dataset.side, false);
    $('menuBtn').onclick = () => this.menu(!$('tools').classList.contains('open'));
    $('tools').addEventListener('click', () => this.menu(false));
    for (const b of document.querySelectorAll('.ptabs button')) b.onclick = () => this.openTab(b.dataset.tab);
    $('sourcesBtn').onclick = () => sourcesDialog(this);
    $('settingsBtn').onclick = $('stationBtn').onclick = () => settingsDialog(this);
    $('robot').onclick = () => robotDialog();
    $('help').onclick = () => helpDialog();
    $('words').onclick = () => glossary();
    $('cams').dataset.label = t('Camera');
    for (const b of $('cams').children)
      b.onclick = () => {
        const camera = b.dataset.cam;
        if ((camera === 'follow' || camera === 'sky') && this.selected == null) return toast(t('Choose a satellite first'));
        this.view.set({camera});
        this.globe.call('camera', camera); // also when it is the same: home, station again
      };
    for (const b of $('modes').children) b.onclick = () => this.view.set({options: {mode: b.dataset.mode}});
    $('imagery').replaceChildren(...IMAGERY.map(([v, n]) => h('option', {value: v}, t(n))));
    $('imagery').onchange = e => this.view.set({options: {imagery: e.target.value}});
    $('layersBtn').onclick = () => {
      $('layers').hidden = !$('layers').hidden;
      $('layersBtn').setAttribute('aria-expanded', String(!$('layers').hidden));
      this.showLayers();
    };
    $('noteClose').onclick = () => this.view.set({note: null});
    document.addEventListener('pointerdown', e => {
      if (!e.target.closest('#tools, #menuBtn')) this.menu(false);
      if (!e.target.closest('#layers, #layersBtn')) {
        $('layers').hidden = true;
        $('layersBtn').setAttribute('aria-expanded', 'false');
      }
    });
    document.addEventListener('keydown', e => this.key(e));
    addEventListener('pointerdown', () => (this.tabbed = false), true);
    // A picture is asked to the page that was used last.
    let active = 0;
    const used = () => {
      if (Date.now() - active > 5000) {
        active = Date.now();
        this.view.send({type: 'active'});
      }
    };
    for (const type of ['pointerdown', 'keydown', 'focus']) addEventListener(type, used);
    this.globe.frame.addEventListener('load', () => this.globe.frame.contentWindow.addEventListener('pointerdown', used));
    this.globe.frame.addEventListener('load', () => this.globe.frame.contentDocument?.addEventListener('keydown', e => this.key(e)));
    addEventListener('dragover', e => {
      if (e.dataTransfer.types.includes('Files')) {
        e.preventDefault();
        $('drop').hidden = false;
      }
    });
    addEventListener('dragleave', e => {
      if (!e.relatedTarget) $('drop').hidden = true;
    });
    addEventListener('drop', e => {
      $('drop').hidden = true;
      if (!e.dataTransfer.files.length) return;
      e.preventDefault();
      for (const f of e.dataTransfer.files) uploadFile(this, f);
    });
  }

  key(e) {
    if (e.key === 'Tab') this.tabbed = true; // a button reached with the keyboard is pressed with Space
    if (e.ctrlKey || e.metaKey || e.altKey || document.querySelector('dialog[open]')) return;
    const el = e.target,
      typing = el.matches?.('input:not([type=range]):not([type=checkbox]), textarea, select');
    if (e.key === 'Escape') {
      if (!$('layers').hidden) $('layers').hidden = true;
      else if (this.placing) {
        e.preventDefault(); // or the same key closes the form that this opens
        this.placing.cancel();
      }
      else if (typing) el.blur();
      else if (this.passes.detail) this.passes.back();
      else if (this.view.view.note) this.view.set({note: null});
      return;
    }
    if (typing) return;
    if (e.key === '/') {
      e.preventDefault();
      this.column('left', true);
      $('search').focus();
    } else if (e.key === ' ' && !el.matches?.('input, summary') && !(this.tabbed && el.matches?.('button'))) {
      e.preventDefault();
      el.blur?.();
      this.bar.toggle();
    } else if ((e.key === 'ArrowLeft' || e.key === 'ArrowRight') && !el.matches?.('input')) {
      e.preventDefault();
      this.bar.step((e.key === 'ArrowLeft' ? -1 : 1) * (e.shiftKey ? 60 : 10));
    }
  }

  tick(n) {
    this.bar.show();
    if (n % 4) return;
    const now = this.view.now(),
      s = this.sat(this.selected),
      at = s && look(s, this.station, now),
      g = s && ground(s, now);
    $('hud').hidden = !s;
    if (s)
      $('hud').textContent = at
        ? `${s.name}\naz ${at.az.toFixed(1)}° ${compass(at.az)} · el ${at.el.toFixed(1)}°\n` +
          `${at.range.toFixed(0)} km · ${t('height')} ${g.alt.toFixed(0)} km`
        : `${s.name}\n${t('no position')}`;
    this.list.tick();
    this.passes.tick();
    if (this.tab === 'satellites') this.satPanel.tick();
    if (this.tab === 'sky') this.sky.draw();
    this.timeline.tick();
    if (n % 120 === 0 && this.view.view.live) {
      this.globeSent.clock = null;
      this.syncGlobe();
    }
    if (n % (4 * 60) === 0) this.showHeader();
  }
}

export const app = new App();
app.start().catch(e => toast(e.message));
window.websat = app;
