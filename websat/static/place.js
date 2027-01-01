// Choosing a place by clicking on the globe.
import {$, h, phone} from './util.js';
import {t} from './i18n.js';
import {locator} from './orbit.js';

/** Asks for a click on the globe; `start` is {lat, lon} or null. `done` receives the place, or null if it was cancelled. */
export function choosePlace(app, start, done) {
  app.placing?.cancel();
  if (phone()) app.closeSheets();
  let place = start;
  const where = h('b', {});
  const use = h('button', {class: 'btn pri', onclick: () => end(place)}, t('Use this place'));
  const box = h(
    'div',
    {id: 'placing', class: 'placing', role: 'region', 'aria-label': t('Choose on the map')},
    h('div', {}, t('Click on the map where the station is. Zoom in to be more exact; the “Streets” map has more detail.')),
    h('div', {class: 'row'}, where, h('span', {class: 'grow'}), h('button', {class: 'btn', onclick: () => end(null)}, t('Cancel')), use),
  );
  const show = () => {
    where.textContent = place ? `${place.lat.toFixed(4)}°, ${place.lon.toFixed(4)}° · ${locator(place.lat, place.lon)}` : '';
    use.disabled = !place;
  };
  const end = result => {
    app.placing = null;
    app.globe.call('setPlacing', null);
    box.remove();
    done(result);
  };
  app.placing = {
    cancel: () => end(null),
    at: (lat, lon) => {
      place = {lat, lon};
      show();
    },
  };
  show();
  $('center').append(box);
  app.globe.call('setPlacing', start ?? {});
}
