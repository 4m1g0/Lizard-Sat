// Small helpers shared by the whole page.
import {t, lang} from './i18n.js';

export const $ = id => document.getElementById(id);
/** A phone, upright or lying: the side columns are sheets over the globe there (the same query as in app.css). */
export const phone = () => matchMedia('(max-width: 900px), (max-height: 500px) and (pointer: coarse)').matches;
export const touch = () => matchMedia('(pointer: coarse)').matches;
export const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
export const HOUR = 3600e3,
  DAY = 86400e3;

// h('div', {class: 'x', onclick: f}, 'text', node...)  Text is always text: names that come from outside are never read as HTML.
export function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'style') for (const [a, b] of Object.entries(v)) e.style.setProperty(a, b);
    else if (k === 'value') {
      e.setAttribute(k, v);
      e.value = v;
    } // the attribute is what a reset goes back to
    else if (k === 'checked' || k === 'selected' || k === 'disabled') e[k] = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  e.append(...kids.flat(Infinity).filter(x => x != null && x !== false));
  return e;
}

/** Like replaceChildren, but nothing is written for null or false. */
export const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter(x => x != null && x !== false));

export async function api(path, method = 'GET', body) {
  const json = body !== undefined && !(body instanceof FormData);
  const r = await fetch('api/' + path, {method, headers: json ? {'Content-Type': 'application/json'} : {}, body: json ? JSON.stringify(body) : body});
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.error || `${t('Error')} ${r.status}`);
  return d;
}
/** Like api, but the error is shown and the answer is null. */
export const act = (path, method, body) =>
  api(path, method, body).catch(e => {
    toast(e.message);
    return null;
  });

export function toast(text, ok) {
  const e = h(
    'div',
    {class: 'toast' + (ok ? ' ok' : ''), role: ok ? 'status' : 'alert'},
    h('span', {class: 'grow'}, text),
    h('button', {class: 'icon', onclick: () => e.remove(), 'aria-label': t('Close')}, '✕'),
  );
  $('toasts').append(e);
  setTimeout(() => e.remove(), ok ? 3500 : 9000);
}

export function dialog(title, ...kids) {
  const d = h(
    'dialog',
    {'aria-label': title},
    h(
      'div',
      {class: 'dhead'},
      h('h2', {}, title),
      h('button', {class: 'icon', 'aria-label': t('Close'), title: t('Close'), onclick: () => d.close()}, '✕'),
    ),
    h('div', {class: 'dbody'}, kids),
  );
  d.addEventListener('close', () => d.remove());
  document.body.append(d);
  d.showModal();
  return d;
}

/** Keeps the screen on while the page is seen, if this browser of this device was asked to. */
let lock = null;
export async function keepAwake(on = localStorage.wsAwake === '1') {
  localStorage.wsAwake = on ? '1' : '0';
  if (!on) {
    lock?.release();
    lock = null;
  } else if (!document.hidden && (!lock || lock.released)) lock = await navigator.wakeLock?.request('screen').catch(() => null);
}

export function copy(text) {
  navigator.clipboard.writeText(text).then(
    () => toast(t('Copied'), true),
    () => toast(t('The browser did not allow copying')),
  );
}

// ---- times. All times are Unix milliseconds; `utc` chooses what is written.
export const clock = {utc: false};
const pad = n => String(n).padStart(2, '0');
const parts = ms => {
  const d = new Date(ms),
    u = clock.utc ? 'getUTC' : 'get';
  return {y: d[u + 'FullYear'](), mo: d[u + 'Month']() + 1, d: d[u + 'Date'](), h: d[u + 'Hours'](), m: d[u + 'Minutes'](), s: d[u + 'Seconds']()};
};
export const fmtTime = (ms, secs = true) => {
  const p = parts(ms);
  return `${pad(p.h)}:${pad(p.m)}${secs ? ':' + pad(p.s) : ''}`;
};
export const fmtDate = ms => {
  const p = parts(ms);
  return `${p.y}-${pad(p.mo)}-${pad(p.d)}`;
};
export const fmtDateTime = ms => `${fmtDate(ms)} ${fmtTime(ms)}`;
export const fmtDay = ms =>
  new Date(ms).toLocaleDateString(lang(), {weekday: 'long', day: 'numeric', month: 'long', timeZone: clock.utc ? 'UTC' : undefined});
export const zone = () => (clock.utc ? 'UTC' : t('local'));
export const dayStart = ms => {
  const d = new Date(ms);
  return clock.utc ? d.setUTCHours(0, 0, 0, 0) : d.setHours(0, 0, 0, 0);
};
export const shiftDays = (ms, n) => {
  const d = new Date(ms);
  clock.utc ? d.setUTCDate(d.getUTCDate() + n) : d.setDate(d.getDate() + n);
  return d.getTime();
};
/** Value for <input type=datetime-local> in the chosen zone, and back. */
export const toInput = ms => `${fmtDate(ms)}T${fmtTime(ms)}`;
export const fromInput = v => {
  const ms = Date.parse(clock.utc ? v + 'Z' : v);
  return Number.isFinite(ms) ? ms : null;
};

export function fmtSpan(ms) {
  const s = Math.round(Math.abs(ms) / 1000);
  if (s >= 2 * 86400) return `${Math.round(s / 86400)} d`;
  if (s >= 3600) return `${Math.floor(s / 3600)} h ${pad(Math.floor(s / 60) % 60)} m`;
  return s >= 60 ? `${Math.floor(s / 60)}:${pad(s % 60)}` : `${s} s`;
}

/** How old the elements are, with a class that says whether to trust them. */
export function age(epochMs, now = Date.now()) {
  if (!epochMs) return {text: '—', cls: 'muted', word: ''};
  const days = (now - epochMs) / DAY,
    a = Math.abs(days);
  const text = a < 1 ? `${(a * 24).toFixed(0)} h` : `${a.toFixed(a < 10 ? 1 : 0)} d`;
  const [cls, word] = a < 3 ? ['ok', t('fresh')] : a < 14 ? ['warn', t('ageing')] : ['bad', t('old')];
  return {text: days < -0.04 ? `${t('in')} ${text}` : text, cls, word};
}

export const fmtNum = v => (v == null || !Number.isFinite(v) ? '—' : v.toFixed(0)); // no thousands separator: it would read as decimals
export const fmtMHz = hz => (hz == null || !Number.isFinite(hz) ? '—' : `${(hz / 1e6).toFixed(4)} MHz`);
export const fmtShift = hz => `${hz >= 0 ? '+' : '−'}${(Math.abs(hz) / 1000).toFixed(2)} kHz`;
export const pick = (o, ...names) => names.map(n => o?.[n]).find(v => v != null);
