// The sky tab: everything that is over the horizon at the time of the page.
import {$, h, touch} from './util.js';
import {t} from './i18n.js';
import {look, sunLook, compass} from './orbit.js';
import {polar} from './charts.js';

const LABELS = 25;

export class Sky {
  dots = [];

  constructor(app) {
    this.app = app;
    this.canvas = h('canvas', {class: 'polar', role: 'img', 'aria-label': t('Satellites over the horizon')});
    this.rows = h('tbody');
    this.info = h('div', {class: 'muted small'});
    $('tab-sky').append(
      h(
        'div',
        {class: 'pad'},
        this.canvas,
        this.info,
        h(
          'table',
          {},
          h(
            'thead',
            {},
            h(
              'tr',
              {},
              [t('Satellite'), 'Az', 'El', t('Range')].map(x => h('th', {}, x)),
            ),
          ),
          this.rows,
        ),
      ),
    );
    this.canvas.onclick = e => {
      const near = this.dots.map(d => [Math.hypot(d.x - e.offsetX, d.y - e.offsetY), d.id]).sort((a, b) => a[0] - b[0])[0];
      if (near && near[0] < (touch() ? 28 : 15)) app.select(near[1]);
    };
    new ResizeObserver(() => this.draw()).observe(this.canvas);
  }
  shown() {
    this.draw();
  }

  draw() {
    const app = this.app,
      station = app.station,
      now = app.view.now();
    if (app.tab !== 'sky' || !this.canvas.clientWidth || !station) return;
    const up = [];
    for (const s of app.sats.values()) {
      const l = look(s, station, now);
      if (l && l.el > 0) up.push({s, ...l});
    }
    up.sort((a, b) => b.el - a.el);
    const sun = sunLook(station, now);
    const points = up.map((p, i) => ({
      az: p.az,
      el: p.el,
      color: p.s.color,
      big: p.s.id === app.selected,
      label: i < LABELS || p.s.id === app.selected ? p.s.name : '',
    }));
    const at = polar(this.canvas, {points, sun});
    this.dots = up.map(p => {
      const [x, y] = at(p.az, p.el);
      return {x, y, id: p.s.id};
    });
    this.info.textContent = `${t('{n} over the horizon', {n: up.length})} · ☀ ${t('sun')} ${sun.el.toFixed(0)}°`;
    this.rows.replaceChildren(
      ...up
        .slice(0, 200)
        .map(p =>
          h(
            'tr',
            {onclick: () => app.select(p.s.id), style: {cursor: 'pointer', '--c': p.s.color}},
            h(
              'td',
              {},
              h('span', {class: 'dot', style: {display: 'inline-block', 'margin-right': '6px'}}),
              h('button', {class: 'icon', style: {padding: '0'}}, p.s.name),
            ),
            h('td', {}, `${p.az.toFixed(0)}° ${compass(p.az)}`),
            h('td', {}, `${p.el.toFixed(0)}° ${p.rate < 0 ? '↑' : '↓'}`),
            h('td', {}, `${p.range.toFixed(0)} km`),
          ),
        ),
    );
  }
}
