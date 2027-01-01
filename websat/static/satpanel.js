// The satellite tab: live numbers, orbit, elements, next passes and frequencies of the selected one.
import * as sat from './globe/lib/satellite/satellite.js';
import {$, h, api, act, toast, dialog, copy, age, fmtDateTime, fmtTime, fmtDay, fmtSpan, fmtNum, fmtMHz, zone, DAY} from './util.js';
import {t} from './i18n.js';
import {look, ground, compass, locator, downlinkAt, uplinkAt, footprintKm} from './orbit.js';
import {elColor} from './passes.js';

const STEP_DAYS = 3,
  MAX_DAYS = 31; // what the server accepts in one request

/** Revolution number at ms, counted like the server does (orbit_number of orbit.py). */
function orbitNumber(e, s, ms) {
  let rec;
  try {
    rec = s.omm && sat.json2satrec(s.omm);
  } catch {
    return null;
  }
  if (!rec || !Number.isFinite(rec.mdot)) return null;
  const turn = 2 * Math.PI,
    u0 = ((e.arg_perigee + e.mean_anomaly) * Math.PI) / 180,
    since = ms - e.epoch_ms,
    revs = (u0 + ((rec.mdot + rec.argpdot) * since) / 60000) / turn + e.mean_motion_dot * (since / DAY) ** 2;
  return e.rev_at_epoch + Math.floor(revs) - Math.floor(u0 / turn);
}

export class SatPanel {
  data = null;
  next = [];
  past = [];
  ahead = 0; // days of passes asked for beyond the configured hours
  back = STEP_DAYS;
  seq = 0;

  constructor(app) {
    this.app = app;
    this.root = $('tab-satellites');
  }
  shown() {
    this.load();
  }

  async load(force) {
    const id = this.app.selected;
    if (this.app.tab !== 'satellites' || (!force && this.data?.id === id && id != null)) return;
    const n = ++this.seq;
    if (this.data?.id !== id) {
      this.ahead = 0;
      this.back = STEP_DAYS;
    }
    if (id == null) {
      this.data = null;
      this.root.replaceChildren(h('div', {class: 'empty'}, t('Choose a satellite in the list or on the globe.')));
      return;
    }
    try {
      const now = Math.round(this.app.view.now()),
        hours = Math.min(MAX_DAYS * 24, this.app.settings.pass_hours + this.ahead * 24);
      const [data, passes, before] = await Promise.all([
        api(`satellites/${id}`),
        api(`passes?ids=${id}&from=${now}&hours=${hours}`),
        api(`passes?ids=${id}&from=${now - this.back * DAY}&hours=${this.back * 24}`),
      ]);
      if (n !== this.seq) return;
      this.data = data;
      this.next = this.ahead ? passes.passes : passes.passes.slice(0, 5);
      this.past = before.passes.filter(p => p.los < now).reverse();
      this.render();
    } catch (e) {
      if (n === this.seq) this.root.replaceChildren(h('div', {class: 'empty bad'}, e.message));
    }
  }

  render() {
    const d = this.data,
      app = this.app,
      s = app.settings,
      fav = s.favourites.includes(d.id),
      e = d.elements,
      o = d.orbit;
    const a = age(e.epoch_ms),
      kv = rows =>
        h(
          'dl',
          {class: 'kv'},
          rows.map(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]),
        );
    const live = key => h('span', {'data-live': key}, '—');
    const open = Object.fromEntries([...this.root.querySelectorAll('details[data-k]')].map(x => [x.dataset.k, x.open]));
    const groups = Object.entries(s.groups);
    this.root.replaceChildren(
      h(
        'div',
        {class: 'pad'},
        h(
          'div',
          {class: 'row', style: {'--c': d.color}},
          h('span', {class: 'dot'}),
          h('b', {class: 'grow'}, d.name),
          h(
            'button',
            {class: 'btn sq', 'aria-pressed': String(fav), onclick: () => app.list.favourite(d.id)},
            fav ? `★ ${t('Favourite')}` : `☆ ${t('Favourite')}`,
          ),
        ),
        h('div', {class: 'muted small'}, `NORAD ${d.id}${e.intl_des ? ` · ${e.intl_des}` : ''}${d.source ? ` · ${d.source.name}` : ''}`),
        h(
          'div',
          {class: 'row'},
          h('button', {class: 'btn sq', onclick: () => app.flyTo(d.id)}, t('Fly to')),
          h(
            'select',
            {'aria-label': t('Groups'), onchange: ev => this.group(ev.target.value)},
            h('option', {value: ''}, t('Group…')),
            groups.map(([id, g]) => h('option', {value: id}, `${g.members.includes(d.id) ? '✓ ' : ''}${g.name}`)),
            h('option', {value: '+'}, t('New group…')),
          ),
          d.source?.kind === 'manual'
            ? h(
                'button',
                {class: 'btn sq bad', onclick: () => confirm(t('Delete {name}?', {name: d.name})) && act(`manual/${d.id}`, 'DELETE')},
                t('Delete'),
              )
            : null,
        ),
        h('h3', {}, t('Now')),
        kv([
          ['Azimuth', live('az')],
          [t('Elevation'), live('el')],
          [t('Range'), live('range')],
          [t('Range rate'), live('rate')],
          [t('Height'), live('alt')],
          [t('Speed'), live('speed')],
          [t('Subpoint'), live('sub')],
          [t('Locator'), live('loc')],
          [t('Sunlight'), live('sun')],
          [t('Footprint diameter'), live('foot')],
          [t('Orbit number'), live('orbit')],
        ]),
        h('h3', {}, t('Next passes')),
        this.next.length ? this.next.map(p => this.pass(p)) : h('div', {class: 'muted'}, t('None in the next hours.')),
        this.app.settings.pass_hours + this.ahead * 24 < MAX_DAYS * 24 ? this.more(() => (this.ahead += STEP_DAYS)) : null,
        h(
          'details',
          {'data-k': 'past', open: open.past},
          h('summary', {}, t('Previous passes')),
          this.past.length ? this.past.map(p => this.pass(p)) : h('div', {class: 'muted'}, t('None.')),
          this.back < MAX_DAYS ? this.more(() => (this.back = Math.min(MAX_DAYS, this.back + STEP_DAYS))) : null,
        ),
        h('h3', {}, t('Frequencies')),
        d.transmitters.length ? d.transmitters.map(x => this.transmitter(x)) : h('div', {class: 'muted'}, t('No frequencies known.')),
        this.form(),
        h('h3', {}, t('Orbit')),
        kv([
          [t('Type'), o.type],
          [t('Period'), `${o.period_min.toFixed(1)} min`],
          [t('Apogee'), `${fmtNum(o.apogee_km)} km`],
          [t('Perigee'), `${fmtNum(o.perigee_km)} km`],
          [t('Inclination'), `${e.inclination.toFixed(2)}°`],
          [t('Eccentricity'), e.eccentricity.toFixed(5)],
        ]),
        h('h3', {}, t('Orbit data (TLE, elements)')),
        h('div', {}, `${t('Epoch')} ${fmtDateTime(e.epoch_ms)} ${zone()} · `, h('span', {class: a.cls}, `${a.text} · ${a.word}`)),
        h(
          'details',
          {'data-k': 'tle', open: open.tle},
          h('summary', {}, 'TLE'),
          d.tle
            ? [h('pre', {}, d.tle), h('button', {class: 'btn sq', onclick: () => copy(d.tle)}, t('Copy TLE'))]
            : h('div', {class: 'muted'}, t('The number does not fit in a TLE.')),
        ),
        h('h3', {}, t('Links')),
        h(
          'div',
          {class: 'row'},
          [
            ['SatNOGS', `https://db.satnogs.org/satellite/${Number(d.id)}`],
            ['CelesTrak', `https://celestrak.org/satcat/table-satcat.php?CATNR=${Number(d.id)}`],
          ].map(([name, href]) => h('a', {class: 'btn sq link', href, target: '_blank', rel: 'noopener'}, name)),
        ),
      ),
    );
    this.tick();
  }

  pass(p) {
    return h(
      'button',
      {class: 'pass', onclick: () => this.app.passes.open(p)},
      h('span', {class: 't'}, fmtTime(p.aos, false)),
      h('span', {class: 'nm'}, fmtDay(p.aos)),
      h('span', {class: 'max', style: {color: elColor(p.max_el)}}, `${p.max_el.toFixed(0)}° max`),
      h('span'),
      h('span', {class: 'sub'}, `${fmtSpan(p.los - p.aos)} · ${compass(p.aos_az)}→${compass(p.los_az)}`),
    );
  }

  more(change) {
    return h(
      'button',
      {
        class: 'btn wide more',
        onclick: () => {
          change();
          this.load(true);
        },
      },
      t('Load {n} more days', {n: STEP_DAYS}),
    );
  }

  transmitter(x) {
    const line = (label, lo, hi, key) =>
      lo
        ? h(
            'div',
            {class: 'row'},
            h('span', {class: 'muted'}, label),
            h('span', {class: 'grow'}, hi ? `${fmtMHz(lo)} – ${fmtMHz(hi)}` : fmtMHz(lo)),
            h('span', {class: 'ok', title: t('Corrected for Doppler now'), 'data-hz': lo, 'data-dir': key}, ''),
          )
        : null;
    return h(
      'div',
      {class: 'card'},
      h(
        'div',
        {class: 'row'},
        h('b', {class: 'grow'}, x.description || t('Transmitter')),
        x.alive ? null : h('span', {class: 'tag bad'}, t('inactive')),
        h('button', {class: 'icon', 'aria-label': t('Edit'), title: t('Edit'), onclick: () => this.edit(x)}, '✎'),
        x.manual
          ? h(
              'button',
              {
                class: 'icon',
                'aria-label': t('Delete'),
                title: t('Delete'),
                onclick: () => act(`transmitters/${encodeURIComponent(x.uid)}`, 'DELETE'),
              },
              '✕',
            )
          : null,
      ),
      h(
        'div',
        {class: 'tags'},
        [x.mode, x.uplink_mode && `↑ ${x.uplink_mode}`, x.baud && `${x.baud} Bd`, x.inverting && t('inverting')]
          .filter(Boolean)
          .map(v => h('span', {class: 'tag'}, v)),
      ),
      line('↓', x.downlink, x.downlink_high, 'down'),
      line('↑', x.uplink, x.uplink_high, 'up'),
    );
  }

  form() {
    return h('details', {'data-k': 'tx'}, h('summary', {}, t('Add a frequency')), this.txForm(null, () => this.load(true)));
  }

  /** A copy of the transmitter under the same uid replaces that of the database; deleting it brings the original back. */
  edit(x) {
    const d = dialog(
      t('Edit frequency'),
      this.txForm(x, () => {
        d.close();
        this.load(true);
      }),
    );
  }

  txForm(x, done) {
    const id = x ? x.sat : this.data.id;
    const input = (name, label, value, type = 'text') => [
      h('label', {}, t(label)),
      h('input', {name, type, step: 'any', 'aria-label': t(label), value: value ?? ''}),
    ];
    const check = (name, label, checked) => h('label', {class: 'row wide'}, h('input', {name, type: 'checkbox', checked}), t(label));
    const inMHz = hz => (hz ? hz / 1e6 : '');
    return h(
      'form',
      {
        class: 'form',
        onsubmit: async ev => {
          ev.preventDefault();
          const f = new FormData(ev.target),
            mhz = k => (f.get(k) ? Math.round(+f.get(k) * 1e6) : null);
          const body = {
            sat: id,
            description: f.get('description'),
            mode: f.get('mode'),
            uplink_mode: f.get('uplink_mode'),
            downlink: mhz('down'),
            downlink_high: mhz('down_high'),
            uplink: mhz('up'),
            uplink_high: mhz('up_high'),
            baud: +f.get('baud') || null,
            inverting: f.has('inverting'),
            alive: f.has('alive'),
          };
          if (x) body.uid = x.uid;
          if (!body.downlink && !body.uplink) return toast(t('Write at least one frequency'));
          for (const k of ['downlink', 'uplink'])
            if (body[`${k}_high`] && !(body[k] && body[`${k}_high`] >= body[k])) return toast(t('The upper limit is below the frequency'));
          if (await act('transmitters', 'POST', body)) done();
        },
      },
      input('description', 'Description', x?.description),
      input('down', 'Downlink MHz', inMHz(x?.downlink), 'number'),
      input('down_high', 'Downlink up to MHz', inMHz(x?.downlink_high), 'number'),
      input('up', 'Uplink MHz', inMHz(x?.uplink), 'number'),
      input('up_high', 'Uplink up to MHz', inMHz(x?.uplink_high), 'number'),
      input('mode', 'Mode', x?.mode),
      input('uplink_mode', 'Uplink mode', x?.uplink_mode),
      input('baud', 'Baud', x?.baud, 'number'),
      check('inverting', 'Inverting transponder', !!x?.inverting),
      check('alive', 'Active', x ? x.alive : true),
      h('button', {class: 'btn wide'}, t(x ? 'Save' : 'Add')),
    );
  }

  async group(id) {
    const groups = structuredClone(this.app.settings.groups),
      sat = this.data.id;
    if (id === '+') {
      const name = prompt(t('Name of the group'))?.trim();
      if (!name) return this.render();
      groups[`g${Date.now().toString(36)}`] = {name, members: [sat]};
    } else if (groups[id]) {
      const m = groups[id].members;
      groups[id].members = m.includes(sat) ? m.filter(x => x !== sat) : [...m, sat];
      if (!groups[id].members.length) delete groups[id];
    } else return;
    const patch = {groups};
    const followed = this.app.settings.follow.replace('group:', '');
    if (this.app.settings.follow.startsWith('group:') && !groups[followed]) patch.follow = 'all';
    this.app.saveSettings(patch);
  }

  tick() {
    const app = this.app,
      s = this.data && app.sat(this.data.id);
    if (!s) return;
    const now = app.view.now(),
      at = look(s, app.station, now),
      g = ground(s, now);
    const values = {
      az: at && `${at.az.toFixed(1)}° ${compass(at.az)}`,
      el: at && `${at.el.toFixed(1)}°`,
      range: at && `${fmtNum(at.range)} km`,
      rate: at && `${at.rate.toFixed(2)} km/s`,
      alt: g && `${fmtNum(g.alt)} km`,
      speed: g && `${g.speed.toFixed(2)} km/s`,
      sub: g && `${g.lat.toFixed(2)}°, ${g.lon.toFixed(2)}°`,
      loc: g && locator(g.lat, g.lon),
      orbit: orbitNumber(this.data.elements, s, now),
      sun: g && (g.sunlit ? `☀ ${t('sunlit')}` : `● ${t('in shadow')}`),
      foot: g && `${fmtNum(footprintKm(g.alt))} km`,
    };
    for (const e of this.root.querySelectorAll('[data-live]')) e.textContent = values[e.dataset.live] ?? '—';
    for (const e of this.root.querySelectorAll('[data-hz]'))
      e.textContent = at ? `→ ${fmtMHz((e.dataset.dir === 'down' ? downlinkAt : uplinkAt)(+e.dataset.hz, at.rate))}` : '';
  }
}
