// The shared view: the server has it, every page and the assistant change it. Changes of this page are applied at once.
const TIME = ['live', 'simMs', 'atMs', 'rate'];
const HOLD = 800; // ms that a change of this page wins over echoes of older ones

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export class Shared {
  view = {
    live: true,
    simMs: 0,
    atMs: 0,
    rate: 1,
    selected: null,
    pass: null,
    camera: 'free',
    panel: 'globe',
    note: null,
    seq: 0,
    options: {imagery: 'offline', lighting: true, labels: 'selected', orbits: 'selected', tracks: 1, footprints: 'selected', mode: '3D'},
  };
  delta = 0; // server clock minus this one
  pending = {};
  remote = null;

  constructor(handlers) {
    this.on = handlers;
  }

  serverNow() {
    return Date.now() + this.delta;
  }
  now() {
    const v = this.view;
    return v.live ? this.serverNow() : v.simMs + (this.serverNow() - v.atMs) * v.rate;
  }

  connect() {
    const ws = (this.ws = new WebSocket(new URL('ws', location.href).href.replace(/^http/, 'ws')));
    ws.onopen = () => this.on.online(true);
    ws.onmessage = e => this.message(JSON.parse(e.data));
    ws.onclose = () => {
      this.on.online(false);
      setTimeout(() => this.connect(), 1000);
    };
  }
  send(msg) {
    if (this.ws?.readyState === 1) this.ws.send(JSON.stringify(msg));
  }

  message(m) {
    if (m.type === 'view') this.receive(m.view, m.serverNow, m.by);
    else if (m.type === 'screenshot') this.on.screenshot(m.id);
    else this.on.reload(m.type);
  }

  receive(view, serverNow, by) {
    if (serverNow) this.delta = serverNow - Date.now();
    this.remote = view;
    const before = this.view,
      next = {...view, options: {...view.options}},
      t = Date.now();
    let held = false;
    for (const [key, p] of Object.entries(this.pending)) {
      const got = key.startsWith('options.')
        ? view.options[key.slice(8)]
        : key === 'time'
          ? view.live === p.value.live && view.rate === p.value.rate && (view.live || Math.abs(view.simMs - p.value.simMs) < 1)
          : view[key];
      if (t > p.until || (key === 'time' ? got : same(got, p.value))) {
        delete this.pending[key];
        continue;
      }
      held = true;
      if (key === 'time') for (const k of TIME) next[k] = before[k];
      else if (key.startsWith('options.')) next.options[key.slice(8)] = p.value;
      else next[key] = p.value;
    }
    this.view = next;
    clearTimeout(this.retry);
    if (held) this.retry = setTimeout(() => this.receive(this.remote), HOLD);
    this.on.view(before, next, {mine: held || t - (this.sentAt || 0) < HOLD, by, first: !this.seen});
    this.seen = true;
  }

  /** Changes some fields, here at once and in the server. */
  set(patch) {
    const before = this.view,
      next = {...before, ...patch, options: {...before.options, ...patch.options}};
    const until = Date.now() + HOLD;
    if (TIME.some(k => k in patch)) {
      const rate = patch.rate ?? (patch.live ? 1 : before.rate),
        live = patch.live ?? false;
      next.live = live;
      next.rate = live ? 1 : rate;
      next.atMs = this.serverNow();
      next.simMs = patch.simMs ?? this.now();
      patch = live ? {...patch, live, rate: 1} : {...patch, live, rate, simMs: next.simMs};
      delete patch.atMs;
      this.pending.time = {value: {live: next.live, rate: next.rate, simMs: next.simMs}, until};
    }
    for (const [k, v] of Object.entries(patch.options || {})) this.pending['options.' + k] = {value: v, until};
    for (const k of Object.keys(patch)) if (k !== 'options' && !TIME.includes(k)) this.pending[k] = {value: patch[k], until};
    this.view = next;
    this.sentAt = Date.now();
    this.send({type: 'set', ...patch});
    this.on.view(before, next, {mine: true});
  }
}
