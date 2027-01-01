// The time bar: clock, live, play, pause, speed, steps, slider and date.
import {$, h, clamp, clock, fmtTime, fmtDate, toInput, fromInput, fmtSpan, toast} from './util.js';
import {t} from './i18n.js';

const SPEEDS = [1, 2, 5, 10, 30, 60, 120, 300, 600, 1000];
const HALF = 43200e3;

export class TimeBar {
  speed = 1; // the one used by play
  anchor = null; // centre of the slider; null: the present

  constructor(app) {
    this.app = app;
    const view = app.view;
    $('speed').replaceChildren(...SPEEDS.map(v => h('option', {value: v}, `×${v}`)));
    $('speed').onchange = e => {
      this.speed = +e.target.value;
      this.run(Math.sign(view.view.rate || 1) * this.speed);
    };
    $('live').onclick = () => {
      this.anchor = null;
      view.set({live: true, pass: null});
    };
    $('play').onclick = () => this.toggle();
    $('reverse').onclick = () => this.run(!view.view.live && view.view.rate < 0 ? this.speed : -this.speed);
    for (const b of document.querySelectorAll('[data-step]')) b.onclick = () => this.step(+b.dataset.step);
    for (const b of document.querySelectorAll('[data-orbit]'))
      b.onclick = () => {
        const perDay = +app.sat(app.selected)?.omm?.MEAN_MOTION;
        if (!perDay) return toast(t('Choose a satellite first'));
        this.step((+b.dataset.orbit * 86400) / perDay);
      };
    $('slider').oninput = e => {
      this.anchor ??= Date.now();
      this.go(this.anchor + e.target.value * 1000);
    };
    $('slider').onpointerdown = () => (this.dragging = true);
    addEventListener('pointerup', () => (this.dragging = false));
    $('when').onchange = e => {
      const ms = fromInput(e.target.value);
      if (ms != null) {
        this.anchor = ms;
        this.go(ms);
      }
    };
    $('clock').onclick = () => app.saveSettings({utc: !clock.utc}).then(ok => ok && app.passes.detail && app.passes.renderDetail());
    this.show();
  }

  go(ms) {
    const v = this.app.view.view;
    this.app.view.set({live: false, simMs: ms, rate: v.live ? 0 : v.rate});
  }
  run(rate) {
    this.app.view.set({live: false, simMs: this.app.view.now(), rate});
  }
  toggle() {
    const v = this.app.view.view;
    this.run(v.live || v.rate ? 0 : this.speed);
  }
  step(seconds) {
    this.go(this.app.view.now() + seconds * 1000);
  }

  show() {
    const view = this.app.view,
      v = view.view,
      now = view.now();
    if (!v.live && v.rate) this.speed = Math.abs(v.rate);
    $('clockTime').textContent = fmtTime(now);
    $('clockDate').textContent = `${fmtDate(now)} ${clock.utc ? 'UTC' : t('local')}`;
    $('live').setAttribute('aria-pressed', String(v.live));
    const paused = !v.live && v.rate === 0;
    $('play').textContent = paused ? '▶' : '⏸';
    $('play').setAttribute('aria-label', paused ? t('Play') : t('Pause'));
    $('reverse').setAttribute('aria-pressed', String(!v.live && v.rate < 0));
    if (document.activeElement !== $('speed')) {
      if (!SPEEDS.includes(this.speed) && ![...$('speed').options].some(o => +o.value === this.speed))
        $('speed').append(h('option', {value: this.speed}, `×${this.speed}`));
      $('speed').value = this.speed;
    }
    if (v.live) this.anchor = null;
    else if (this.anchor == null || Math.abs(now - this.anchor) > HALF) this.anchor = Math.abs(now - Date.now()) <= HALF ? Date.now() : now;
    const offset = now - (this.anchor ?? now);
    if (!this.dragging) $('slider').value = String(clamp(offset / 1000, -43200, 43200));
    const from = now - view.serverNow();
    $('offset').textContent = v.live || Math.abs(from) < 1000 ? '' : `${from > 0 ? '+' : '−'}${fmtSpan(from)}`;
    if (document.activeElement !== $('when')) $('when').value = toInput(now);
  }
}
