// Polar plot of the sky and line charts, on canvas.
import {clamp} from './util.js';

const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/** Canvas sized to its box at the resolution of the screen; returns its 2D context in CSS pixels. */
export function prepare(canvas) {
  const k = window.devicePixelRatio || 1,
    w = canvas.clientWidth,
    h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * k) || canvas.height !== Math.round(h * k)) {
    canvas.width = Math.round(w * k);
    canvas.height = Math.round(h * k);
  }
  const g = canvas.getContext('2d');
  g.setTransform(k, 0, 0, k, 0, 0);
  g.clearRect(0, 0, w, h);
  g.font = '11px system-ui, sans-serif';
  return {g, w, h};
}

/** Zenith in the centre, north up, east to the right. Returns where (az, el) falls. */
export function polar(canvas, {arcs = [], points = [], sun} = {}) {
  const {g, w, h} = prepare(canvas),
    cx = w / 2,
    cy = h / 2,
    r = Math.min(w, h) / 2 - 16;
  const at = (az, el) => {
    const d = (r * (90 - clamp(el, 0, 90))) / 90,
      a = (az * Math.PI) / 180;
    return [cx + d * Math.sin(a), cy - d * Math.cos(a)];
  };
  g.strokeStyle = css('--line');
  g.fillStyle = css('--mute');
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  for (const el of [0, 30, 60]) {
    g.beginPath();
    g.arc(cx, cy, (r * (90 - el)) / 90, 0, 2 * Math.PI);
    g.stroke();
  }
  for (let az = 0; az < 180; az += 45) {
    g.beginPath();
    g.moveTo(...at(az, 0));
    g.lineTo(...at(az + 180, 0));
    g.stroke();
  }
  ['N', 'E', 'S', 'W'].forEach((s, i) => g.fillText(s, cx + (r + 9) * Math.sin((i * Math.PI) / 2), cy - (r + 9) * Math.cos((i * Math.PI) / 2)));
  for (const el of [30, 60]) g.fillText(`${el}°`, cx + 12, cy - (r * (90 - el)) / 90 + 7);
  for (const arc of arcs) {
    g.strokeStyle = arc.color;
    g.lineWidth = arc.width || 2.5;
    g.setLineDash(arc.dash || []);
    g.beginPath();
    arc.points.forEach((p, i) => g[i ? 'lineTo' : 'moveTo'](...at(p.az, p.el)));
    g.stroke();
    g.setLineDash([]);
    g.lineWidth = 1;
  }
  g.textAlign = 'left';
  if (sun && sun.el > 0) {
    const [x, y] = at(sun.az, sun.el);
    g.fillStyle = '#ffd54a';
    g.beginPath();
    g.arc(x, y, 6, 0, 2 * Math.PI);
    g.fill();
    g.fillText('☀', x + 8, y);
  }
  for (const p of points) {
    const [x, y] = at(p.az, p.el);
    g.fillStyle = p.color;
    g.strokeStyle = '#fff';
    g.beginPath();
    g.arc(x, y, p.big ? 6 : 4, 0, 2 * Math.PI);
    g.fill();
    if (p.big) g.stroke();
    if (p.label) {
      g.fillStyle = css('--text');
      g.fillText(p.label, x + 8, y - 6);
    }
  }
  return at;
}

/** points [{t, v}]; readout on hover; `marker` draws the present. */
export function lineChart({points, color, unit, format, time, marker, more}) {
  const canvas = document.createElement('canvas');
  canvas.className = 'chart';
  canvas.setAttribute('role', 'img');
  const values = points.map(p => p.v),
    lo = Math.min(0, ...values),
    hi = Math.max(...values, lo + 1),
    t0 = points[0].t,
    t1 = points.at(-1).t;
  canvas.setAttribute('aria-label', `${unit}: ${format(Math.min(...values))} … ${format(Math.max(...values))}`);
  let hover = null;
  const draw = () => {
    if (!canvas.clientWidth) return;
    const {g, w, h} = prepare(canvas),
      L = 4,
      R = 4,
      T = 14,
      B = 14;
    const x = t => L + ((w - L - R) * (t - t0)) / (t1 - t0 || 1),
      y = v => T + ((h - T - B) * (hi - v)) / (hi - lo);
    g.strokeStyle = css('--line');
    g.fillStyle = css('--mute');
    g.beginPath();
    g.moveTo(L, y(0));
    g.lineTo(w - R, y(0));
    g.stroke();
    g.textBaseline = 'top';
    g.textAlign = 'left';
    g.fillText(`${format(hi)} ${unit}`, L, 0);
    g.fillText(time(t0), L, h - B + 2);
    g.textAlign = 'right';
    g.fillText(time(t1), w - R, h - B + 2);
    if (lo < 0) g.fillText(`${format(lo)} ${unit}`, w - R, 0);
    g.strokeStyle = color;
    g.lineWidth = 2;
    g.beginPath();
    points.forEach((p, i) => g[i ? 'lineTo' : 'moveTo'](x(p.t), y(p.v)));
    g.stroke();
    g.lineWidth = 1;
    const now = marker?.();
    if (now >= t0 && now <= t1) {
      g.strokeStyle = css('--accent');
      g.beginPath();
      g.moveTo(x(now), T);
      g.lineTo(x(now), h - B);
      g.stroke();
    }
    if (hover != null) {
      const at = t0 + (t1 - t0) * clamp((hover - L) / (w - L - R), 0, 1);
      const p = points.reduce((a, b) => (Math.abs(b.t - at) < Math.abs(a.t - at) ? b : a));
      g.strokeStyle = css('--mute');
      g.beginPath();
      g.moveTo(x(p.t), T);
      g.lineTo(x(p.t), h - B);
      g.stroke();
      g.fillStyle = color;
      g.beginPath();
      g.arc(x(p.t), y(p.v), 4, 0, 2 * Math.PI);
      g.fill();
      const text = `${time(p.t)}  ${format(p.v)} ${unit}${more ? more(p) : ''}`,
        tw = g.measureText(text).width + 10,
        tx = clamp(x(p.t) - tw / 2, L, w - R - tw);
      g.fillStyle = '#000e';
      g.fillRect(tx, h - B - 18, tw, 16);
      g.fillStyle = '#fff';
      g.textAlign = 'left';
      g.fillText(text, tx + 5, h - B - 16);
    }
  };
  const read = e => {
    hover = e.offsetX;
    draw();
  };
  canvas.addEventListener('pointermove', read);
  canvas.addEventListener('pointerdown', read); // a finger has no hover
  canvas.addEventListener('pointerleave', e => {
    if (e.pointerType === 'touch') return; // what was tapped stays
    hover = null;
    draw();
  });
  new ResizeObserver(draw).observe(canvas);
  canvas.draw = draw;
  return canvas;
}
