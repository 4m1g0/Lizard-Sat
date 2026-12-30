// The globe page in its iframe: what it has to show, what it says, and pictures of it.
import {$, fmtDate, fmtTime} from './util.js';

export class Globe {
  queue = [];
  api = null;

  constructor(on) {
    this.on = on;
    const f = (this.frame = $('globe'));
    const attach = () => {
      const win = f.contentWindow;
      if (!win?.globe || this.api === win.globe) return;
      win.host = {postMessage: s => this.message(JSON.parse(s))};
      this.api = win.globe;
      for (const [fn, args] of this.queue.splice(0)) this.api[fn](...args);
      on.ready();
    };
    f.addEventListener('load', attach);
    f.src = 'static/globe/index.html';
  }
  call(fn, ...args) {
    if (this.api) this.api[fn](...args);
    else this.queue.push([fn, args]);
  }

  message(m) {
    if (m.type === 'pick') this.on.pick(m.id);
    else if (m.type === 'place') this.on.place(m.lat, m.lon);
    else if (m.type === 'camera') this.on.camera(m.kind);
    else if (m.type === 'error') this.on.error(m.message);
  }

  /** PNG (data URL) of what the globe shows, with `lines` written over it. The canvas of the globe has to be read in the same task in which it
   *  was rendered: a frame callback asked now runs after the one the globe already asked, before the browser shows the frame. */
  capture(lines, note) {
    return new Promise((resolve, reject) => {
      const win = this.frame.contentWindow,
        canvas = win?.document.querySelector('canvas');
      if (!canvas) return reject(new Error('the globe is not there'));
      const timer = setTimeout(() => reject(new Error('the page is in the background and draws nothing')), 8000);
      const grab = () => {
        clearTimeout(timer);
        try {
          const k = Math.min(1, 1600 / canvas.width),
            out = document.createElement('canvas');
          out.width = Math.round(canvas.width * k);
          out.height = Math.round(canvas.height * k);
          const g = out.getContext('2d');
          g.drawImage(canvas, 0, 0, out.width, out.height);
          this.overlay(g, out.width, out.height, lines, note, win.document.getElementById('credits')?.textContent);
          resolve(out.toDataURL('image/png'));
        } catch (e) {
          reject(e);
        }
      };
      win.requestAnimationFrame(grab);
    });
  }
  overlay(g, w, h, lines, note, credits) {
    const size = Math.max(13, Math.round(w / 80)),
      pad = size / 2,
      row = size * 1.4;
    g.font = `${size}px system-ui, sans-serif`;
    g.textBaseline = 'top';
    const box = (x, y, texts, color) => {
      const width = Math.max(...texts.map(s => g.measureText(s).width));
      g.fillStyle = '#000b';
      g.fillRect(x - pad, y - pad, width + 2 * pad, texts.length * row + pad);
      g.fillStyle = color;
      texts.forEach((s, i) => g.fillText(s, x, y + i * row));
    };
    box(2 * pad, 2 * pad, lines, '#fff');
    if (note) {
      const words = note.split(/\s+/),
        wrapped = [''];
      for (const word of words) {
        const last = wrapped.at(-1),
          add = last ? `${last} ${word}` : word;
        if (last && g.measureText(add).width > w * 0.8) wrapped.push(word);
        else wrapped[wrapped.length - 1] = add;
      }
      box(2 * pad, h - wrapped.length * row - 4 * pad, wrapped, '#ffd27a');
    }
    if (credits) {
      g.font = `${Math.round(size * 0.65)}px sans-serif`;
      g.textAlign = 'right';
      g.fillStyle = '#ddd';
      g.fillText(credits, w - pad, h - size);
      g.textAlign = 'left';
    }
  }
}

export const stamp = ms => `${fmtDate(ms)} ${fmtTime(ms)}`;
