// The list of satellites on the left: what is followed, search, elevation now, favourites.
import {$, h, put} from './util.js';
import {t} from './i18n.js';
import {look} from './orbit.js';

const ROW = 28,
  MANY = 2000;

export class SatList {
  items = [];
  extra = []; // found in the whole catalogue, not followed
  els = new Map(); // id → elevation now
  byElevation = false;

  constructor(app) {
    this.app = app;
    $('follow').onchange = e => app.saveSettings({follow: e.target.value});
    $('search').oninput = () => this.refresh(true);
    $('search').onkeydown = e => {
      if (e.key === 'Enter' && this.items.length) this.open(this.items[0]);
    };
    $('sort').onclick = () => {
      this.byElevation = !this.byElevation;
      $('sort').setAttribute('aria-pressed', String(this.byElevation));
      this.computeAll();
      this.refresh(true);
    };
    $('list').onscroll = () => this.paint();
    new ResizeObserver(() => this.paint()).observe($('list'));
    $('list').onkeydown = e => {
      const d = {ArrowUp: -1, ArrowDown: 1}[e.key];
      if (!d || !this.items.length) return;
      e.preventDefault();
      e.stopPropagation();
      const i = Math.max(0, Math.min(this.items.length - 1, this.items.findIndex(s => s.id === this.app.selected) + d));
      this.open(this.items[i]);
      $('list').scrollTop = Math.max(Math.min($('list').scrollTop, i * ROW), (i + 1) * ROW - $('list').clientHeight);
    };
    this.options();
  }

  options() {
    const s = this.app.settings;
    if (!s) return;
    const opt = (v, n) => h('option', {value: v, selected: s.follow === v}, n);
    const groups = Object.entries(s.groups);
    put(
      $('follow'),
      opt('favourites', `★ ${t('Favourites')} (${s.favourites.length})`),
      opt('all', t('All satellites')),
      h(
        'optgroup',
        {label: t('Sources')},
        this.app.sources.filter(x => x.enabled).map(x => opt(`source:${x.id}`, `${x.name} (${x.count})`)),
      ),
      groups.length
        ? h(
            'optgroup',
            {label: t('Groups')},
            groups.map(([id, g]) => opt(`group:${id}`, `${g.name} (${g.members.length})`)),
          )
        : null,
    );
    $('follow').value = s.follow;
  }

  async refresh(searching) {
    const q = $('search').value.trim().toLowerCase();
    const match = s => !q || s.name.toLowerCase().includes(q) || String(s.id).startsWith(q);
    let items = [...this.app.sats.values()].filter(match);
    this.extra = [];
    if (q.length >= 2 && items.length < 20) {
      const all = await this.app.loadCatalog().catch(() => new Map());
      if ($('search').value.trim().toLowerCase() !== q) return;
      this.extra = [...all.values()].filter(s => !this.app.sats.has(s.id) && match(s)).slice(0, 100);
    }
    items.sort(this.byElevation ? (a, b) => (this.els.get(b.id) ?? -999) - (this.els.get(a.id) ?? -999) : (a, b) => a.name.localeCompare(b.name));
    this.items = items.concat(this.extra);
    $('count').textContent =
      t('{n} satellites', {n: items.length}) +
      (this.extra.length ? ` · ${t('{n} more in the catalogue (not followed)', {n: this.extra.length})}` : '');
    if (searching === true) $('list').scrollTop = 0;
    this.paint();
  }

  computeAll() {
    const now = this.app.view.now(),
      station = this.app.station;
    for (const s of this.app.sats.values()) this.els.set(s.id, look(s, station, now)?.el);
  }

  open(s) {
    if (!this.app.sats.has(s.id)) {
      this.app.sats.set(s.id, s);
      this.app.globeSent.sats = null;
    }
    this.app.select(s.id);
    this.app.syncGlobe();
  }

  /** Only the rows that are seen exist: a source can have thousands of satellites. */
  paint() {
    const list = $('list'),
      rows = $('rows'),
      fav = new Set(this.app.settings?.favourites);
    const from = Math.max(0, Math.floor(list.scrollTop / ROW) - 3),
      to = Math.min(this.items.length, from + Math.ceil((list.clientHeight || 600) / ROW) + 8);
    rows.style.height = `${this.items.length * ROW}px`;
    const now = this.app.view.now(),
      station = this.app.station;
    rows.replaceChildren(
      ...this.items.slice(from, to).map((s, k) => {
        const el = look(s, station, now)?.el,
          followed = this.app.sats.has(s.id),
          star = fav.has(s.id);
        return h(
          'div',
          {
            class: 'sat' + (s.id === this.app.selected ? ' sel' : ''),
            role: 'option',
            'aria-selected': String(s.id === this.app.selected),
            style: {top: `${(from + k) * ROW}px`, '--c': s.color},
            title: `${s.name} · NORAD ${s.id}${followed ? '' : ` · ${t('not followed')}`}`,
            onclick: () => this.open(s),
            ondblclick: () => this.app.flyTo(s.id),
          },
          h('span', {class: 'dot'}),
          h('span', {class: 'nm' + (followed ? '' : ' muted')}, s.name),
          h('span', {class: 'el' + (el > 0 ? ' up' : ''), 'data-id': s.id}, this.elText(el)),
          h(
            'button',
            {
              class: 'star',
              'aria-pressed': String(star),
              'aria-label': `${t('Favourite')}: ${s.name}`,
              title: t('Favourite'),
              onclick: e => {
                e.stopPropagation();
                this.favourite(s.id);
              },
            },
            star ? '★' : '☆',
          ),
        );
      }),
    );
  }
  elText(el) {
    return el == null ? '—' : `${el > 0 ? '▲ ' : ''}${el.toFixed(0)}°`;
  }

  favourite(id) {
    const f = this.app.settings.favourites;
    this.app.saveSettings({favourites: f.includes(id) ? f.filter(x => x !== id) : [...f, id]});
  }

  mark() {
    this.paint();
  }

  tick() {
    const now = this.app.view.now(),
      station = this.app.station;
    if (this.byElevation && (this.ticks = (this.ticks || 0) + 1) % (this.app.sats.size > MANY ? 10 : 3) === 0) {
      this.computeAll();
      this.refresh();
      return;
    }
    for (const e of $('rows').querySelectorAll('.el')) {
      const s = this.app.sat(+e.dataset.id),
        el = s && look(s, station, now)?.el;
      e.textContent = this.elText(el);
      e.classList.toggle('up', el > 0);
    }
  }
}
