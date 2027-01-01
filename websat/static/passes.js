// The passes tab: the list by days and the detail of one pass.
import {$, h, put, api, act, fmtTime, fmtDay, fmtSpan, fmtNum, fmtMHz, fmtShift, dayStart, shiftDays, zone, copy, HOUR, DAY} from './util.js';
import {t} from './i18n.js';
import {compass, downlinkAt, uplinkAt, look} from './orbit.js';
import {polar, lineChart} from './charts.js';
import {headline, toListen, nextCard, tickNext, problems, quality} from './guide.js';
import {settingsDialog} from './settings.js';

export const elColor = el => (el >= 45 ? '#3ddc97' : el >= 20 ? '#4cc2ff' : el >= 10 ? '#ffd54a' : '#c99bff');
export const passKey = p => `${p.id}/${Math.round(p.tca / 60000)}`;

export class Passes {
  list = [];
  overlaps = new Set();
  day = null; // null: from now on
  detail = null;
  seq = 0;

  constructor(app) {
    this.app = app;
    this.filter = JSON.parse(localStorage.wsFilter || '{}');
    const root = $('tab-passes'),
      check = (key, label) =>
        h('label', {}, h('input', {type: 'checkbox', checked: this.filter[key], onchange: e => this.setFilter(key, e.target.checked)}), t(label));
    this.minEl = h('input', {
      type: 'number',
      class: 'num',
      min: 0,
      max: 90,
      step: 5,
      'aria-label': t('Minimum elevation'),
      onchange: e => this.setFilter('minEl', e.target.value === '' ? null : +e.target.value),
      value: this.filter.minEl ?? '',
    });
    this.dayLabel = h('button', {class: 'btn grow', title: t('From now on'), onclick: () => this.goDay(null)});
    this.nextBox = h('div');
    this.problemBox = h('div');
    this.listView = h(
      'div',
      {},
      this.problemBox,
      this.nextBox,
      h(
        'div',
        {class: 'filters'},
        h(
          'div',
          {class: 'row'},
          h('button', {class: 'btn sq', 'aria-label': t('Previous day'), title: t('Previous day'), onclick: () => this.moveDay(-1)}, '◀'),
          this.dayLabel,
          h('button', {class: 'btn sq', 'aria-label': t('Next day'), title: t('Next day'), onclick: () => this.moveDay(1)}, '▶'),
        ),
        h('div', {class: 'row'}, h('label', {}, t('Min. elevation'), this.minEl, '°')),
        h('div', {class: 'row'}, h('span', {class: 'muted'}, t('Show only:')), check('visible', 'Visible'), check('favourites', 'Favourites'), check('selected', 'Selected only'), check('downlink', 'With known downlink')),
        h(
          'div',
          {class: 'row'},
          h('span', {class: 'muted'}, t('Export the list:')),
          h('button', {class: 'btn sq', onclick: () => this.export('ics'), title: t('Calendar file of these passes')}, '.ics'),
          h('button', {class: 'btn sq', onclick: () => this.export('csv'), title: t('Table of these passes')}, '.csv'),
        ),
      ),
      (this.rows = h('div', {})),
    );
    this.detailView = h('div', {class: 'pad', hidden: true});
    root.append(this.listView, this.detailView);
  }

  setFilter(key, value) {
    this.filter[key] = value;
    localStorage.wsFilter = JSON.stringify(this.filter);
    this.load();
  }
  moveDay(n) {
    const now = this.app.view.now();
    this.goDay(shiftDays(this.day ?? dayStart(now), n));
  }
  goDay(ms) {
    this.day = ms;
    this.load();
  }

  /** Query of /api/passes and /api/export, or null when the filters leave nothing. */
  query() {
    const s = this.app.settings,
      f = this.filter,
      q = new URLSearchParams();
    this.from = this.day ?? Math.floor(this.app.view.now() / 60000) * 60000;
    q.set('from', this.from);
    q.set('hours', this.day == null ? s.pass_hours : 24);
    if (f.minEl != null) q.set('min_el', f.minEl);
    let ids = null;
    if (f.favourites) ids = s.favourites;
    if (f.selected) ids = this.app.selected == null || (ids && !ids.includes(this.app.selected)) ? [] : [this.app.selected];
    if (ids && !ids.length) return null;
    if (ids) q.set('ids', ids.join(','));
    return q;
  }
  export(format) {
    const q = this.query();
    if (!q) return;
    if (this.filter.downlink) q.set('ids', [...new Set(this.list.map(p => p.id))].join(',') || '0');
    q.set('format', format);
    location.assign(`api/export?${q}`);
  }

  async load() {
    if (!this.app.settings) return;
    const n = ++this.seq,
      q = this.query();
    this.loadedAt = Date.now();
    this.dayLabel.textContent = this.day == null ? t('Next {n} h', {n: this.app.settings.pass_hours}) : fmtDay(this.day + 12 * HOUR);
    if (!this.list.length) this.rows.replaceChildren(h('div', {class: 'empty'}, t('Calculating…')));
    let r = {passes: [], conflicts: [], truncated: false};
    if (q)
      try {
        r = await api(`passes?${q}`);
      } catch (e) {
        if (n === this.seq) this.rows.replaceChildren(h('div', {class: 'empty bad'}, e.message));
        return;
      }
    let heard = null;
    if (this.filter.downlink) {
      const ids = [...new Set(r.passes.map(p => p.id))];
      const known = await Promise.all(ids.map(id => this.hasDownlink(id)));
      heard = new Set(ids.filter((_, i) => known[i]));
    }
    if (n !== this.seq) return;
    this.list = r.passes.filter(p => (!this.filter.visible || p.visible) && (!heard || heard.has(p.id)));
    this.overlaps = new Set(r.conflicts.flat());
    this.truncated = r.truncated;
    this.render();
    this.showNext();
  }

  hasDownlink(id) {
    // Asked once for each satellite; a new set of satellites (new frequencies too) starts again.
    if (this.downlinkOf !== this.app.sats) [this.downlinkOf, this.downlinks] = [this.app.sats, new Map()];
    if (!this.downlinks.has(id))
      this.downlinks.set(
        id,
        api(`satellites/${id}`).then(
          s => s.transmitters.some(x => x.alive && x.downlink),
          () => false,
        ),
      );
    return this.downlinks.get(id);
  }

  /** The card on top: only when the list starts now. */
  async showNext() {
    const app = this.app,
      p = this.day == null ? headline(this.list, app.view.now(), app.settings.favourites) : null;
    put(this.problemBox, problems(app, this.list, () => settingsDialog(app)));
    const key = p && JSON.stringify([p.id, p.aos, app.station, app.settings.utc]);
    this.nextKey = key;
    if (!p) return this.nextBox.replaceChildren();
    const info = await api(`satellites/${p.id}`).catch(() => null);
    if (this.nextKey !== key) return;
    const open = this.nextBox.querySelector('details')?.open;
    put(this.nextBox, nextCard(app, p, toListen(info?.transmitters || []), x => this.open(x)));
    if (open) this.nextBox.querySelector('details').open = true;
  }

  render() {
    const now = this.app.view.now(),
      marked = this.app.view.view.pass,
      out = [];
    let day = null;
    for (const p of this.list) {
      const d = dayStart(p.aos);
      if (d !== day) {
        day = d;
        out.push(h('div', {class: 'day'}, fmtDay(p.aos)));
      }
      const current = p.aos <= now && now <= p.los,
        over = this.overlaps.has(p.key);
      out.push(
        h(
          'button',
          {
            class: 'pass' + (current ? ' now' : '') + (marked?.id === p.id && Math.abs(marked.tcaMs - p.tca) < 60000 ? ' marked' : ''),
            onclick: () => this.open(p),
          },
          h('span', {class: 't'}, fmtTime(p.aos, false)),
          h('span', {class: 'nm'}, p.name),
          h('span', {class: 'max', title: quality(p.max_el)}, `${p.max_el.toFixed(0)}° max`),
          h('span', {class: 'sub cd', 'data-aos': p.aos, 'data-los': p.los}, this.countdown(p.aos, p.los, now)),
          h(
            'span',
            {class: 'sub'},
            `${quality(p.max_el)} · ${p.continuous ? t('always above') : fmtSpan(p.los - p.aos)} · ${compass(p.aos_az)}→${compass(p.los_az)}`,
            p.visible ? h('span', {class: 'warn', title: t('Visible to the naked eye')}, ` 👁 ${t('visible')}`) : null,
            over ? h('span', {class: 'bad', title: t('Overlaps with another pass')}, ` ⧉ ${t('overlap')}`) : null,
          ),
          h('span', {class: 'meter', title: t('Maximum elevation')}, h('i', {style: {width: `${p.max_el / 0.9}%`, background: elColor(p.max_el)}})),
        ),
      );
    }
    if (!out.length) out.push(h('div', {class: 'empty'}, t('No passes with these filters.')));
    if (this.truncated)
      out.push(h('div', {class: 'empty warn'}, t('Too many satellites: only the first ones were calculated. Follow a smaller set.')));
    this.rows.replaceChildren(...out);
  }
  countdown(aos, los, now) {
    if (now > los) return t('ended');
    if (now >= aos) return `● ${t('now')} · ${fmtSpan(los - now)}`;
    return aos - now < DAY ? `${t('in')} ${fmtSpan(aos - now)}` : '';
  }

  // ---- detail

  async open(pass) {
    const data = await act(`pass?id=${pass.id}&tca=${Math.round(pass.tca)}`);
    if (!data) return;
    const detail = (this.detail = {data, p: data.pass, tx: null, hz: null, sat: null});
    this.listView.hidden = true;
    this.detailView.hidden = false;
    this.detailView.replaceChildren(h('div', {class: 'empty'}, t('Calculating…')));
    this.app.openTab('passes');
    const info = await api(`satellites/${pass.id}`).catch(() => null);
    if (this.detail !== detail) return;
    detail.tx = info?.transmitters.filter(x => x.downlink || x.uplink) || [];
    const first = detail.tx.find(x => x.alive && x.downlink) || detail.tx[0];
    detail.uid = first?.uid ?? '';
    detail.hz = first ? null : 145.8e6;
    this.renderDetail();
    $('tab-passes').scrollTop = 0;
  }
  back() {
    this.detail = null;
    this.detailView.hidden = true;
    this.listView.hidden = false;
  }
  shown() {
    if (this.detail) this.draw();
  }

  frequencies() {
    const d = this.detail,
      tx = d.tx.find(x => x.uid === d.uid);
    return tx ? {down: tx.downlink || null, up: tx.uplink || null} : {down: d.hz, up: null};
  }

  renderDetail() {
    const d = this.detail,
      {p, data} = d,
      app = this.app;
    const nav = (other, label) =>
      h('button', {class: 'btn sq', disabled: !other, onclick: () => this.open(other), title: other ? fmtTime(other.aos) : ''}, label);
    const at = (label, ms, az) => {
      const point = data.track.reduce((a, b) => (Math.abs(b.t - ms) < Math.abs(a.t - ms) ? b : a));
      return h(
        'tr',
        {},
        h('th', {}, label),
        h('td', {}, fmtTime(ms)),
        h('td', {}, `${az.toFixed(0)}° ${compass(az)}`),
        h('td', {}, `${Math.max(0, point.el).toFixed(1)}°`),
        h('td', {}, `${fmtNum(point.range)} km`),
      );
    };
    this.plot = h('canvas', {
      class: 'polar',
      role: 'img',
      'aria-label': t('Path across the sky: rises at {a}, highest {m}°, sets at {b}', {
        a: compass(p.aos_az),
        m: p.max_el.toFixed(0),
        b: compass(p.los_az),
      }),
    });
    this.elChart = lineChart({
      points: data.track.map(x => ({t: x.t, v: x.el, range: x.range, rate: x.rate})),
      more: x => {
        const {down, up} = this.frequencies(),
          loss = 20 * Math.log10(x.range) + 20 * Math.log10((down || up) / 1e6) + 32.44;
        return ` · ${fmtNum(x.range)} km · ${x.rate.toFixed(1)} km/s · ${loss.toFixed(0)} dB`;
      },
      color: '#4cc2ff',
      unit: '°',
      format: v => v.toFixed(0),
      time: fmtTime,
      marker: () => app.view.now(),
    });
    const select = h(
      'select',
      {
        'aria-label': t('Transmitter'),
        class: 'grow',
        onchange: e => {
          d.uid = e.target.value;
          if (!d.uid) d.hz ||= 145.8e6;
          this.renderDetail();
        },
      },
      d.tx.map(x =>
        h(
          'option',
          {value: x.uid, selected: x.uid === d.uid},
          `${x.description || x.mode} — ${fmtMHz(x.downlink || x.uplink)}${x.alive ? '' : ` (${t('inactive')})`}`,
        ),
      ),
      h('option', {value: '', selected: !d.uid}, t('Other frequency…')),
    );
    const manual = d.uid
      ? null
      : h(
          'label',
          {class: 'row'},
          t('Frequency (MHz)'),
          h('input', {
            type: 'number',
            step: 'any',
            min: 0,
            class: 'grow',
            value: d.hz / 1e6,
            onchange: e => {
              if (+e.target.value > 0) {
                d.hz = +e.target.value * 1e6;
                this.renderDetail();
              }
            },
          }),
        );
    const {down, up} = this.frequencies();
    this.dopplerChart = lineChart({
      points: data.track.map(x => ({t: x.t, v: downlinkAt(down || up, x.rate) - (down || up)})),
      color: '#ffb84d',
      unit: 'kHz',
      format: v => (v / 1000).toFixed(2),
      time: fmtTime,
      marker: () => app.view.now(),
    });
    const n = data.track.length - 1;
    const times = [...new Set([p.aos, ...[1, 2, 3].map(i => data.track[Math.round((n * i) / 4)].t), p.tca, p.los])].sort((a, b) => a - b);
    const tuned = times.map(ms => {
      const x = data.track.reduce((a, b) => (Math.abs(b.t - ms) < Math.abs(a.t - ms) ? b : a));
      return h(
        'tr',
        {class: ms === p.tca ? 'ok' : ''},
        h('td', {}, fmtTime(x.t)),
        down ? h('td', {}, fmtMHz(downlinkAt(down, x.rate))) : null,
        up ? h('td', {}, fmtMHz(uplinkAt(up, x.rate))) : null,
        h('td', {}, fmtShift(downlinkAt(down || up, x.rate) - (down || up))),
      );
    });
    const sunlit = data.track.filter(x => x.sunlit).length / data.track.length;
    const range = `ids=${p.id}&from=${Math.round(p.aos)}&hours=${Math.max(0.01, (p.los - p.aos) / HOUR).toFixed(3)}&min_el=0`;
    put(
      this.detailView,
      h(
        'div',
        {class: 'row'},
        h('button', {class: 'btn sq', onclick: () => this.back()}, `← ${t('List')}`),
        h('span', {class: 'grow'}),
        nav(data.previous, `◀ ${t('Previous')}`),
        nav(data.next, `${t('Next')} ▶`),
      ),
      h(
        'div',
        {},
        h('b', {}, p.name),
        h('div', {}, `${quality(p.max_el)} (${t('max {n}°', {n: p.max_el.toFixed(0)})})`),
        h('div', {class: 'muted'}, `${fmtDay(p.aos)} · ${t('orbit')} ${p.orbit} · ${fmtSpan(p.los - p.aos)} (${zone()})`),
        h('div', {class: 'cdbig', 'data-aos': p.aos, 'data-los': p.los}, this.countdown(p.aos, p.los, app.view.now())),
      ),
      h('button', {class: 'btn pri', onclick: () => app.simulate(p)}, `▶ ${t('Simulate on the globe')}`),
      this.plot,
      h(
        'table',
        {},
        h(
          'tr',
          {},
          ['', t('Time'), t('Direction'), t('Height °'), t('Range')].map(x => h('th', {}, x)),
        ),
        at(t('Rises'), p.aos, p.aos_az),
        at(t('Highest'), p.tca, p.tca_az),
        at(t('Sets'), p.los, p.los_az),
      ),
      h(
        'div',
        {class: 'small muted'},
        `${p.visible ? `👁 ${t('Visible to the naked eye')} · ` : ''}${t('sunlit {n}% of the pass', {n: Math.round(sunlit * 100)})}` +
          ` · ${t('orbit data {n} d old', {n: p.age_days.toFixed(1)})}`,
      ),
      data.mutual?.length
        ? h(
            'div',
            {class: 'card'},
            h('b', {}, t('Seen from both stations')),
            data.mutual.map(([a, b]) => h('div', {}, `${fmtTime(a)} – ${fmtTime(b)} (${fmtSpan(b - a)})`)),
          )
        : null,
      h('h3', {}, t('Elevation')),
      this.elChart,
      h('h3', {}, t('Doppler')),
      h('div', {class: 'muted small'}, t('Retune during the pass: the speed of the satellite shifts the frequency (Doppler).')),
      h('div', {class: 'row'}, select),
      manual,
      this.dopplerChart,
      h(
        'table',
        {},
        h('tr', {}, h('th', {}, t('Time')), down ? h('th', {}, t('Receive')) : null, up ? h('th', {}, t('Transmit')) : null, h('th', {}, t('Shift'))),
        tuned,
      ),
      h(
        'div',
        {class: 'row'},
        h(
          'button',
          {
            class: 'btn',
            onclick: () => {
              const text = [
                `${p.name} · ${fmtDay(p.aos)} (${zone()})`,
                `${t('Rises')} ${fmtTime(p.aos)} ${compass(p.aos_az)}`,
                `${t('Highest')} ${fmtTime(p.tca)} ${p.max_el.toFixed(0)}° ${compass(p.tca_az)}`,
                `${t('Sets')} ${fmtTime(p.los)} ${compass(p.los_az)}`,
                down ? `↓ ${fmtMHz(down)}` : '',
              ]
                .filter(Boolean)
                .join('\n');
              if (navigator.share) navigator.share({text}).catch(() => {});
              else copy(text);
            },
          },
          t('Share'),
        ),
        h('a', {class: 'btn', href: `api/export?format=ics&${range}`, download: ''}, `${t('Calendar')} .ics`),
        h('a', {class: 'btn', href: `api/export?format=csv&${range}`, download: ''}, `${t('Table')} .csv`),
      ),
    );
    requestAnimationFrame(() => this.draw());
  }

  draw() {
    const d = this.detail;
    if (!d?.tx || !this.plot?.clientWidth) return;
    const app = this.app,
      {p, data} = d,
      sat = app.sat(p.id),
      now = app.view.now(),
      here = sat && look(sat, app.station, now);
    const points = [
      [data.track[0], t('Rises')],
      [data.track.reduce((a, b) => (b.el > a.el ? b : a)), t('Highest')],
      [data.track.at(-1), t('Sets')],
    ].map(([x, label]) => ({az: x.az, el: x.el, color: '#9aa6b8', label}));
    if (here?.el > 0 && now >= p.aos && now <= p.los) points.push({az: here.az, el: here.el, color: sat.color, big: true});
    polar(this.plot, {arcs: [{points: data.track, color: elColor(p.max_el)}], points, sun: data.sun});
    this.elChart.draw();
    this.dopplerChart.draw();
  }

  viewPass(pass, reveal = true) {
    if (!this.detail) this.render();
    // The assistant (or another window) points at a pass: show it.
    if (reveal && pass && !(this.detail && this.detail.p.id === pass.id && Math.abs(this.detail.p.tca - pass.tcaMs) < 60000) && this.app.tab === 'passes') {
      this.open({id: pass.id, tca: pass.tcaMs});
    }
  }
  timeMoved() {
    if (this.day == null && Math.abs(this.app.view.now() - this.from) > HOUR && !this.detail) this.load();
    else this.draw();
  }

  tick() {
    const now = this.app.view.now();
    for (const e of $('tab-passes').querySelectorAll('.cd, .cdbig')) e.textContent = this.countdown(+e.dataset.aos, +e.dataset.los, now);
    tickNext(this.nextBox, now);
    if (this.detail) {
      if (this.app.tab === 'passes') this.draw();
    } else if (this.day == null && Date.now() - this.loadedAt > 60000 && this.app.view.view.rate !== 0) this.load();
  }
}
