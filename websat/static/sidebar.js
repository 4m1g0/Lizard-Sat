// The list of satellites on the left: what is followed, search, elevation now, favourites.
import {$, h, put, phone, touch, api, dialog, toast} from './util.js';
import {t} from './i18n.js';
import {look} from './orbit.js';

const ROW = touch() ? 40 : 28,
  MANY = 2000,
  SHOWN = 300; // rows of the dialog that adds several to a group

const SORTS = [
  ['name', 'Name'],
  ['el', 'Elevation now'],
  ['next', 'Next pass'],
  ['height', 'Height'],
  ['age', 'Age of the elements'],
];

export class SatList {
  items = [];
  extra = []; // found in the whole catalogue, not followed
  els = new Map(); // id → elevation now
  order = 'name';
  onlyFav = false;
  onlyUp = false;
  nextAos = new Map(); // id → start of the next pass (or of the one going on)
  nextAt = 0;

  constructor(app) {
    this.app = app;
    $('follow').onchange = e => app.saveSettings({follow: e.target.value});
    $('search').oninput = () => this.refresh(true);
    $('search').onkeydown = e => {
      if (e.key === 'Enter' && this.items.length) this.open(this.items[0]);
    };
    this.controls();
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

  /** The order, the filters and the tools of the groups; the page only has the place of the order. */
  controls() {
    const change = () => {
      this.computeAll();
      this.refresh(true);
    };
    const sort = h(
      'select',
      {
        id: 'sort',
        'aria-label': t('Sort by'),
        title: t('Sort by'),
        onchange: e => {
          this.order = e.target.value;
          this.nextAt = 0;
          change();
        },
      },
      SORTS.map(([value, label]) => h('option', {value}, `↕ ${t(label)}`)),
    );
    $('sort').replaceWith(sort);
    const toggle = (key, label) =>
      h(
        'button',
        {
          class: 'btn sq',
          'aria-pressed': 'false',
          onclick: e => {
            this[key] = !this[key];
            e.currentTarget.setAttribute('aria-pressed', String(this[key]));
            change();
          },
        },
        t(label),
      );
    this.tools = h('span', {class: 'grouptools'});
    $('count').before(h('div', {class: 'row listtools'}, toggle('onlyFav', '★ Favourites'), toggle('onlyUp', '▲ Over the horizon'), this.tools));
  }

  groupTools() {
    const s = this.app.settings,
      id = s.follow.startsWith('group:') ? s.follow.slice(6) : null,
      g = id && s.groups[id];
    const button = (label, onclick, cls = '') => h('button', {class: `btn sq ${cls}`, onclick}, t(label));
    put(
      this.tools,
      button('Add to group…', () => this.addSeveral()),
      g ? button('Rename group', () => this.renameGroup(id)) : null,
      g ? button('Delete group', () => this.deleteGroup(id), 'bad') : null,
    );
  }

  renameGroup(id) {
    const groups = structuredClone(this.app.settings.groups);
    const name = prompt(t('Name of the group'), groups[id].name)?.trim();
    if (!name) return;
    groups[id].name = name;
    this.app.saveSettings({groups});
  }

  deleteGroup(id) {
    const groups = structuredClone(this.app.settings.groups);
    if (!confirm(t('Delete {name}?', {name: groups[id].name}))) return;
    delete groups[id];
    this.app.saveSettings({groups, follow: 'all'});
  }

  addSeveral() {
    const chosen = new Set(),
      all = [...this.items],
      groups = Object.entries(this.app.settings.groups),
      rows = h('div', {class: 'picklist'}),
      info = h('div', {class: 'muted small'});
    let shown = [];
    const count = () =>
      (info.textContent = `${t('{n} chosen', {n: chosen.size})} · ${t('{n} satellites', {n: shown.length})}`);
    const draw = (q = '') => {
      q = q.trim().toLowerCase();
      shown = all.filter(x => !q || x.name.toLowerCase().includes(q) || String(x.id).startsWith(q));
      put(
        rows,
        shown.slice(0, SHOWN).map(x =>
          h(
            'label',
            {class: 'row'},
            h('input', {
              type: 'checkbox',
              checked: chosen.has(x.id),
              onchange: e => {
                if (e.target.checked) chosen.add(x.id);
                else chosen.delete(x.id);
                count();
              },
            }),
            h('span', {class: 'grow'}, x.name),
          ),
        ),
      );
      count();
    };
    const target = h(
      'select',
      {'aria-label': t('Groups')},
      groups.map(([id, g]) => h('option', {value: id}, g.name)),
      h('option', {value: '+'}, t('New group…')),
    );
    const add = () => {
      if (!chosen.size) return toast(t('Choose some satellites'));
      const next = structuredClone(this.app.settings.groups);
      let id = target.value;
      if (id === '+') {
        const name = prompt(t('Name of the group'))?.trim();
        if (!name) return;
        id = `g${Date.now().toString(36)}`;
        next[id] = {name, members: []};
      }
      if (!next[id]) return;
      next[id].members = [...new Set([...next[id].members, ...chosen])];
      this.app.saveSettings({groups: next});
      d.close();
    };
    const d = dialog(
      t('Add to group…'),
      h('input', {type: 'search', 'aria-label': t('Search satellites'), placeholder: t('Search satellites'), oninput: e => draw(e.target.value)}),
      info,
      rows,
      h('div', {class: 'row'}, target, h('button', {class: 'btn pri', onclick: add}, t('Add'))),
    );
    draw();
  }

  async loadNext() {
    if (Date.now() - this.nextAt < 60000) return;
    this.nextAt = Date.now();
    const now = Math.round(this.app.view.now());
    const r = await api(`passes?from=${now}&hours=48`).catch(e => {
      toast(e.message);
      return null;
    });
    if (!r) return;
    this.nextAos = new Map();
    for (const p of r.passes) if (p.los > now && !(this.nextAos.get(p.id) <= p.aos)) this.nextAos.set(p.id, p.aos);
    this.refresh();
  }

  compare() {
    const name = (a, b) => a.name.localeCompare(b.name),
      by = key => (a, b) => key(a) - key(b) || name(a, b);
    return {
      name,
      el: by(s => -(this.els.get(s.id) ?? -999)),
      next: by(s => this.nextAos.get(s.id) ?? 1e15),
      height: by(s => +s.omm?.MEAN_MOTION || 99), // fewer turns a day: higher
      age: by(s => -(s.epochMs || 0)),
    }[this.order];
  }

  options() {
    this.nextAt = 0;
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
    this.groupTools();
  }

  async refresh(searching) {
    const q = $('search').value.trim().toLowerCase();
    const match = s => !q || s.name.toLowerCase().includes(q) || String(s.id).startsWith(q);
    const fav = new Set(this.app.settings?.favourites),
      now = this.app.view.now(),
      station = this.app.station;
    const keep = s => (!this.onlyFav || fav.has(s.id)) && (!this.onlyUp || (this.els.get(s.id) ?? look(s, station, now)?.el) > 0);
    if (this.order === 'next') this.loadNext();
    let items = [...this.app.sats.values()].filter(s => match(s) && keep(s));
    this.extra = [];
    if (q.length >= 2 && items.length < 20) {
      const all = await this.app.loadCatalog().catch(() => new Map());
      if ($('search').value.trim().toLowerCase() !== q) return;
      this.extra = [...all.values()].filter(s => !this.app.sats.has(s.id) && match(s) && keep(s)).slice(0, 100);
    }
    items.sort(this.compare());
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
    if (phone()) this.app.column('left', false);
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
    if (this.order === 'next') this.loadNext();
    if ((this.order === 'el' || this.onlyUp) && (this.ticks = (this.ticks || 0) + 1) % (this.app.sats.size > MANY ? 10 : 3) === 0) {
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
