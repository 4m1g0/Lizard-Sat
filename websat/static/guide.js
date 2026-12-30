// What a beginner needs: the first questions, the card of the next pass, what the words mean and what to do when something is missing.
import {$, h, put, act, toast, dialog, fmtTime, fmtMHz} from './util.js';
import {t} from './i18n.js';
import {look, downlinkAt, fromLocator} from './orbit.js';
import {choosePlace} from './place.js';

const WORTH = 10;                              // degrees: below, houses and hills hide it
const STALE_DAYS = 10;
const DIRECTIONS = ['north', 'north-east', 'east', 'south-east', 'south', 'south-west', 'west', 'north-west'];
export const direction = az => t(DIRECTIONS[Math.round(az / 45) % 8]);
export const quality = el => t(el >= 70 ? 'Excellent pass' : el >= 30 ? 'Good pass' : el >= 10 ? 'Fair pass' : 'Low pass');

/** "23 min", "2 h 5 min", "3 days": enough to decide whether to get ready. */
export function soon(ms) {
  const m = Math.ceil(ms / 60000);
  return m < 60 ? `${m} min` : m < 1440 ? `${Math.floor(m / 60)} h ${m % 60} min` : t('{n} days', {n: Math.floor(m / 1440)});
}

const TERMS = [
  ['Elevation (°)', 'How high to look: 0° is the horizon, 90° straight above you. The higher, the closer and the better the signal.'],
  ['Azimuth (°)', 'Which way to face, like a compass: 0° north, 90° east, 180° south, 270° west.'],
  ['Rises and sets (AOS and LOS)', 'A pass starts when the satellite rises over your horizon and ends when it sets. Radio people call them AOS and LOS.'],
  ['Highest point (TCA)', 'The middle of the pass, the best moment. It tells how good the pass is.'],
  ['Orbit data (TLE, elements)', 'The numbers that describe each orbit. They are downloaded by themselves; after some days the times drift.'],
  ['Doppler', 'The satellite moves fast, so you hear it a bit higher in frequency while it approaches and lower as it leaves. Retune as it passes.'],
  ['Footprint', 'The circle of the Earth from which the satellite is seen at that moment. Inside it, you can hear it.'],
];
export function glossary() {
  if (document.querySelector('dialog')) return;
  dialog(t('What do the words mean?'), h('dl', {class: 'terms'}, TERMS.map(([term, text]) => [h('dt', {}, t(term)), h('dd', {}, t(text))])));
}
export const helpButton = () => h('button', {class: 'icon', title: t('What do the words mean?'), 'aria-label': t('What do the words mean?'), onclick: glossary}, 'ⓘ');

/** A sentence and the button that fixes it. */
export const problem = (text, label, fix) => h('div', {class: 'problem'}, h('span', {class: 'grow'}, text), h('button', {class: 'btn pri', onclick: fix}, label));

async function download(app, button) {
  button.disabled = true;
  for (const s of app.sources.filter(x => x.enabled && x.kind === 'url')) {
    const r = await act(`sources/${s.id}/update`, 'POST');
    if (r?.reason) toast(`${s.name}: ${r.reason}`);
  }
  button.disabled = false;
}

/** What is missing for the passes to be right. */
export function problems(app, passes, openSettings) {
  const out = [];
  if (app.settings.station_chosen === false)
    out.push(problem(t('These passes are for {name}, not for where you are.', {name: app.station.name}), t('Set my position'), openSettings));
  if (app.counts && !app.counts.satellites)
    out.push(problem(t('There is no orbit data yet. Connect to the internet and download it.'), t('Download now'), e => download(app, e.currentTarget)));
  else if (passes.some(p => p.age_days > STALE_DAYS))
    out.push(problem(t('Some orbit data is old: the times may be wrong.'), t('Download now'), e => download(app, e.currentTarget)));
  return out;
}

/** The pass to talk about first: the next one of a favourite, else of anything followed; one so low that it is hardly received only if there is no other. */
export function headline(passes, now, favourites) {
  const later = passes.filter(p => p.los > now && !p.continuous).sort((a, b) => a.aos - b.aos), mine = later.filter(p => favourites.includes(p.id));
  const list = mine.length ? mine : later;
  return list.find(p => p.max_el >= WORTH) || list[0] || null;
}

/** What a beginner can most likely hear: the user's own, then the amateur and weather bands, voice (FM) first, 2 m before 70 cm. */
export function toListen(transmitters) {
  const rank = x => {
    const common = (x.downlink >= 137e6 && x.downlink <= 148e6) || (x.downlink >= 430e6 && x.downlink <= 440e6);
    return (x.manual ? -10 : 0) + (common ? 0 : 4) + (/^fm$/i.test(x.mode) ? 0 : 2) + (x.downlink < 200e6 ? 0 : 1);
  };
  return transmitters.filter(x => x.alive && x.downlink).sort((a, b) => rank(a) - rank(b))[0] || null;
}

const whenText = (p, now) => (now < p.aos ? t('in {t}', {t: soon(p.aos - now)}) : t('now! {t} left', {t: soon(p.los - now)}));
export function tickNext(root, now) {
  for (const e of root.querySelectorAll('[data-next]')) e.textContent = whenText({aos: +e.dataset.aos, los: +e.dataset.los}, now);
}

/** The answer to "when can I see or receive it, and what do I do then?". */
export function nextCard(app, p, transmitter, open) {
  const now = app.view.now(),
    sat = app.sat(p.id);
  let listen = t('No known frequency to listen to.');
  if (transmitter && sat) {
    const [a, b] = [p.aos, p.los].map(ms => fmtMHz(downlinkAt(transmitter.downlink, look(sat, app.station, ms)?.rate || 0)));
    listen = t('Listen at {f} {mode}. Tune about {a} when it rises and {b} when it sets: its speed shifts the frequency (Doppler).', {
      f: fmtMHz(transmitter.downlink),
      mode: transmitter.mode,
      a,
      b,
    });
  }
  const range = `ids=${p.id}&from=${Math.round(p.aos)}&hours=${Math.max(0.01, (p.los - p.aos) / 3600e3).toFixed(3)}&min_el=0`;
  const age =
    p.age_days < 1
      ? t('Orbit data from today: fine.')
      : p.age_days < 2
        ? t('Orbit data from yesterday: fine.')
        : t(p.age_days < STALE_DAYS ? 'Orbit data {n} days old: still usable.' : 'Orbit data {n} days old: the times may be wrong.', {n: Math.floor(p.age_days)});
  const times = {a: fmtTime(p.aos, false), from: direction(p.aos_az), b: fmtTime(p.los, false), to: direction(p.los_az)};
  return h(
    'div',
    {class: 'next card'},
    h('div', {class: 'row'}, h('span', {class: 'muted small grow'}, t('NEXT PASS OVER YOU')), helpButton()),
    h('div', {class: 'nexttitle'}, `${p.name} · `, h('span', {'data-next': true, 'data-aos': p.aos, 'data-los': p.los}, whenText(p, now))),
    h('b', {}, `${quality(p.max_el)} (${t('max {n}°', {n: p.max_el.toFixed(0)})})`),
    h('div', {}, t('{a} rises in the {from} · {b} sets in the {to}', times)),
    p.visible ? h('div', {}, t('You may see it with the naked eye, if the sky is clear.')) : null,
    h('div', {}, listen),
    h('div', {class: p.age_days < STALE_DAYS ? 'muted small' : 'warn small'}, age),
    h(
      'details',
      {},
      h('summary', {class: 'btn'}, t('How to point')),
      h(
        'p',
        {},
        t('At {a} face {from}, low over the horizon. Follow it up to {max}° towards the {mid}, then down until it sets in the {to} at {b}.', {
          ...times,
          max: p.max_el.toFixed(0),
          mid: direction(p.tca_az),
        }),
      ),
      h('button', {class: 'btn', onclick: () => (app.select(p.id), app.openTab('sky'))}, t('Open the sky map')),
    ),
    h(
      'div',
      {class: 'row'},
      h('a', {class: 'btn pri', href: `api/export?format=ics&${range}`, download: '', title: t('Calendar file with an alarm 5 minutes before')}, t('Add an alarm')),
      h('button', {class: 'btn', onclick: () => app.simulate(p)}, t('Show on the globe')),
      h('button', {class: 'btn', onclick: () => open(p)}, t('Details')),
    ),
  );
}

const GROUPS = [
  ['stations', 'Space stations: the ISS and the Chinese station. Easy to see and to hear.'],
  ['amateur', 'Amateur radio: satellites that ham radio operators talk through.'],
  ['weather', 'Weather: satellites that photograph the clouds.'],
  ['fossa', 'FOSSA: small LoRa satellites, received by TinyGS stations.'],
];

/** Two questions over the globe, only for who has not set up anything yet. It blocks nothing. */
export function welcome(app) {
  const s = app.settings;
  if (localStorage.wsWelcomed || s.station_chosen || s.favourites.length || Object.keys(s.groups).length || s.follow !== 'source:stations') return;
  const box = h('div', {id: 'welcome', class: 'welcome', role: 'region', 'aria-label': t('First steps')});
  $('center').append(box);
  const done = () => {
    localStorage.wsWelcomed = '1';
    box.remove();
  };
  const place = async (lat, lon, alt) => {
    const stations = [{name: t('My place'), lat, lon, alt_m: alt}, ...app.settings.stations.slice(1)];
    if (await app.saveSettings({stations, station: 0, station_chosen: true})) second();
  };
  const step = (n, title, ...kids) =>
    put(box, h('div', {class: 'muted small'}, t('Step {n} of 2', {n})), h('h2', {}, t(title)), kids, h('button', {class: 'btn', onclick: done}, t('Skip')));

  function first() {
    const lat = h('input', {type: 'number', step: 'any', min: -90, max: 90, 'aria-label': t('Latitude (°, north +)'), placeholder: '40.42'}),
      lon = h('input', {type: 'number', step: 'any', min: -180, max: 180, 'aria-label': t('Longitude (°, east +)'), placeholder: '-3.70'}),
      loc = h('input', {'aria-label': t('Locator'), placeholder: 'IN80dk'});
    const typed = h(
      'form',
      {
        class: 'form',
        hidden: true,
        onsubmit: e => {
          e.preventDefault();
          const p = loc.value ? fromLocator(loc.value) : lat.value !== '' && lon.value !== '' ? {lat: +lat.value, lon: +lon.value} : null;
          if (!p || Math.abs(p.lat) > 90 || Math.abs(p.lon) > 180) return toast(t('Write latitude and longitude, or a locator'));
          place(p.lat, p.lon, 0);
        },
      },
      h('label', {}, t('Latitude (°, north +)')),
      lat,
      h('label', {}, t('Longitude (°, east +)')),
      lon,
      h('label', {}, t('or Locator')),
      loc,
      h('button', {class: 'btn pri wide'}, t('Save')),
    );
    step(
      1,
      'Where are you?',
      h('p', {}, t('When a satellite passes depends on the place. It is only kept on this computer.')),
      h(
        'button',
        {
          class: 'btn pri',
          onclick: () =>
            navigator.geolocation.getCurrentPosition(
              p => place(p.coords.latitude, p.coords.longitude, p.coords.altitude ?? 0),
              e => {
                typed.hidden = false;
                toast(`${t('The browser did not give the position')}: ${e.message}`);
              },
              {timeout: 20000},
            ),
        },
        `⌖ ${t('Use my position')}`,
      ),
      h(
        'button',
        {
          class: 'btn',
          onclick: () => {
            box.hidden = true;
            choosePlace(app, null, p => {
              box.hidden = false;
              if (p) place(p.lat, p.lon, 0);
            });
          },
        },
        `🗺 ${t('Choose on the map')}`,
      ),
      h('button', {class: 'btn', onclick: () => (typed.hidden = false)}, t('Type it')),
      typed,
    );
  }
  function second() {
    const choose = async source => {
      if (!source.enabled && !(await act(`sources/${source.id}`, 'PATCH', {enabled: true}))) return;
      if (await app.saveSettings({follow: `source:${source.id}`})) done();
    };
    step(
      2,
      'What do you want to follow?',
      GROUPS.map(([id, text]) => {
        const source = app.sources.find(x => x.id === id);
        return source ? h('button', {class: 'group', onclick: () => choose(source)}, t(text)) : null;
      }),
      h('div', {class: 'muted small'}, t('You can change it later in the list on the left.')),
    );
  }
  first();
}
