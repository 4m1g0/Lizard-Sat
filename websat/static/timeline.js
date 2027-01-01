// The collapsible timeline of the passes of the next hours: a row for each satellite, coloured by maximum elevation.
import {$, api, fmtTime, fmtSpan, HOUR, phone, touch} from './util.js';
import {t} from './i18n.js';
import {prepare} from './charts.js';
import {elColor} from './passes.js';

const ROW = touch() ? 28 : 17,
  NAMES = 120,
  AXIS = 14,
  MAX_ROWS = 40;

export class Timeline {
  passes = [];
  bars = [];
  seq = 0;

  constructor(app) {
    this.app = app;
    this.canvas = $('tlCanvas');
    $('tlSpan').value = localStorage.wsSpan || '6';
    $('tlSpan').onchange = e => {
      localStorage.wsSpan = e.target.value;
      this.load();
    };
    const show = open => {
      $('tlBody').hidden = !open;
      $('tlToggle').textContent = open ? '▾' : '▸';
      $('tlToggle').setAttribute('aria-expanded', String(open));
      localStorage.wsTimeline = open ? '1' : '0';
    };
    show(phone() ? localStorage.wsTimeline === '1' : localStorage.wsTimeline !== '0');
    $('tlToggle').onclick = () => {
      show($('tlBody').hidden);
      this.load();
    };
    this.canvas.onclick = e => {
      const b = this.at(e);
      if (b) this.app.passes.open(b.p).then(() => this.app.select(b.p.id));
    };
    this.canvas.onpointermove = e => {
      const b = this.at(e),
        tip = $('tlTip');
      tip.hidden = !b;
      if (!b) return;
      tip.textContent = `${b.p.name}\n${fmtTime(b.p.aos)} – ${fmtTime(b.p.los)} (${fmtSpan(b.p.los - b.p.aos)})\nmax ${b.p.max_el.toFixed(0)}°`;
      tip.style.left = `${Math.max(4, Math.min(e.clientX + 12, innerWidth - 220))}px`;
      tip.style.top = `${e.clientY - 60}px`;
    };
    this.canvas.onpointerleave = () => ($('tlTip').hidden = true);
    new ResizeObserver(() => this.draw()).observe($('tlBody'));
  }
  at(e) {
    return this.bars.find(b => e.offsetX >= b.x - 2 && e.offsetX <= b.x + b.w + 2 && e.offsetY >= b.y && e.offsetY < b.y + ROW);
  }

  get hours() {
    return +$('tlSpan').value;
  }

  async load() {
    if (!this.app.settings || $('tlBody').hidden) return;
    const n = ++this.seq,
      from = Math.floor((this.app.view.now() - HOUR) / 60000) * 60000;
    const r = await api(`passes?from=${from}&hours=${this.hours + 2}`).catch(() => null);
    if (n !== this.seq || !r) return;
    this.from = from;
    this.passes = r.passes;
    this.draw();
  }

  tick() {
    const now = this.app.view.now();
    if (this.from != null && (now < this.from || now > this.from + 2.5 * HOUR)) {
      this.from = null;
      this.load();
    } else this.draw();
  }

  draw() {
    if ($('tlBody').hidden) return;
    const now = this.app.view.now(),
      start = now - HOUR / 2,
      span = this.hours * HOUR;
    const inView = this.passes.filter(p => p.los >= start && p.aos <= start + span);
    const rows = [...new Set(inView.map(p => p.id))],
      shown = rows.slice(0, MAX_ROWS);
    this.canvas.style.height = `${Math.max(90, shown.length * ROW + AXIS)}px`;
    const {g, w, h} = prepare(this.canvas);
    const x = ms => NAMES + ((w - NAMES) * (ms - start)) / span;
    g.textBaseline = 'middle';
    const step = this.hours <= 6 ? HOUR : this.hours <= 12 ? 2 * HOUR : 4 * HOUR;
    for (let ms = Math.ceil(start / step) * step; ms < start + span; ms += step) {
      g.fillStyle = '#2f3a49';
      g.fillRect(x(ms), AXIS, 1, h);
      g.fillStyle = '#9aa6b8';
      g.textAlign = 'center';
      g.fillText(fmtTime(ms, false), x(ms), 7);
    }
    this.bars = [];
    shown.forEach((id, i) => {
      const y = AXIS + i * ROW,
        mine = inView.filter(p => p.id === id);
      g.textAlign = 'left';
      g.fillStyle = id === this.app.selected ? '#4cc2ff' : '#e6ebf2';
      let name = mine[0].name;
      while (name.length > 3 && g.measureText(name).width > NAMES - 12) name = name.slice(0, -2) + '…';
      g.fillText(name, 8, y + ROW / 2);
      for (const p of mine) {
        const a = Math.max(NAMES, x(p.aos)),
          b = Math.min(w, x(p.los));
        if (b <= a) continue;
        const bw = Math.max(3, b - a);
        g.fillStyle = elColor(p.max_el);
        g.fillRect(a, y + 3, bw, ROW - 6);
        if (bw > 26) {
          g.fillStyle = '#000';
          g.textAlign = 'center';
          g.fillText(`${p.max_el.toFixed(0)}°`, a + bw / 2, y + ROW / 2);
        }
        this.bars.push({x: a, w: bw, y, p});
      }
    });
    g.fillStyle = '#ff7b7b';
    g.fillRect(x(now), 0, 1.5, h);
    $('tlInfo').textContent = !shown.length
      ? t('No passes in these hours')
      : rows.length > shown.length
        ? t('{n} satellites more not shown', {n: rows.length - shown.length})
        : '';
    this.canvas.setAttribute('aria-label', t('{n} passes in the next {h} hours', {n: inView.length, h: this.hours}));
  }
}
