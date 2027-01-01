// The dialogs of the stations and preferences, of the assistants and of the keyboard.
import {h, api, act, toast, copy, dialog, fmtTime, keepAwake} from './util.js';
import {t, language, setLanguage} from './i18n.js';
import {locator, fromLocator} from './orbit.js';
import {choosePlace} from './place.js';

/** `draft`: a form of a station that was being filled in, {edit, values}. */
export function settingsDialog(app, draft = null) {
  if (!draft) app.placing?.cancel(); // it comes back here with its form
  if (document.querySelector('dialog')) return;
  const body = h('div');
  const d = dialog(t('Settings'), body);
  app.view.set({panel: 'settings'});
  d.addEventListener('close', () => app.view.set({panel: app.tab}));
  let edit = draft?.edit ?? app.settings.station;
  const save = async patch => {
    if (await app.saveSettings(patch)) render();
  };

  function stationForm() {
    const s = app.settings,
      st = draft?.values ?? (edit < s.stations.length ? s.stations[edit] : {name: '', lat: '', lon: '', alt_m: 0});
    draft = null;
    const input = (name, label, props) => [h('label', {}, t(label)), h('input', {name, step: 'any', value: st[name] ?? '', ...props})];
    const form = h(
      'form',
      {
        class: 'form card',
        onsubmit: e => {
          e.preventDefault();
          const v = Object.fromEntries(new FormData(e.target)),
            stations = [...s.stations];
          stations[edit] = {name: v.name, lat: +v.lat, lon: +v.lon, alt_m: +v.alt_m};
          save({stations, station_chosen: true});
        },
      },
      input('name', 'Name', {required: true}),
      input('lat', 'Latitude (°, north +)', {type: 'number', min: -90, max: 90, required: true}),
      input('lon', 'Longitude (°, east +)', {type: 'number', min: -180, max: 180, required: true}),
      input('alt_m', 'Altitude (m)', {type: 'number', required: true}),
      h('label', {}, t('Locator')),
      h('input', {name: 'locator', placeholder: 'IN80dk', value: st.lat !== '' && st.lon !== '' ? locator(+st.lat, +st.lon) : ''}),
      h(
        'div',
        {class: 'row'},
        h('button', {class: 'btn pri'}, t('Save station')),
        h(
          'button',
          {
            class: 'btn',
            type: 'button',
            onclick: () =>
              navigator.geolocation.getCurrentPosition(
                p => {
                  fill(p.coords.latitude, p.coords.longitude);
                  if (p.coords.altitude != null) form.elements.alt_m.value = p.coords.altitude.toFixed(0);
                  if (!form.elements.name.value) form.elements.name.value = t('My station');
                },
                e => toast(`${t('The browser did not give the position')}: ${e.message}`),
              ),
          },
          `⌖ ${t('Use my position')}`,
        ),
        h('button', {class: 'btn', type: 'button', onclick: onMap}, `🗺 ${t('Choose on the map')}`),
      ),
    );
    const fill = (lat, lon) => {
      form.elements.lat.value = lat.toFixed(4);
      form.elements.lon.value = lon.toFixed(4);
      form.elements.locator.value = locator(lat, lon);
    };
    function onMap() {
      const values = Object.fromEntries(new FormData(form)),
        {lat, lon} = values,
        valid = lat !== '' && lon !== '' && Math.abs(lat) <= 90 && Math.abs(lon) <= 180;
      const index = edit;
      const back = p => {
        if (p) Object.assign(values, {lat: p.lat.toFixed(4), lon: p.lon.toFixed(4), name: values.name || t('My station')});
        settingsDialog(app, {edit: index, values});
      };
      // The dialog leaves the page a moment after close(), and there can only be one.
      d.addEventListener('close', () => choosePlace(app, valid ? {lat: +lat, lon: +lon} : null, back));
      d.close();
    }
    form.elements.locator.onchange = e => {
      const p = fromLocator(e.target.value);
      if (p) fill(p.lat, p.lon);
      else toast(t('That is not a locator'));
    };
    for (const name of ['lat', 'lon'])
      form.elements[name].onchange = () => {
        const {lat, lon, locator: l} = form.elements;
        if (lat.value !== '' && lon.value !== '') l.value = locator(+lat.value, +lon.value);
      };
    return form;
  }

  function render() {
    const s = app.settings;
    const number = (key, label, props) => [
      h('label', {}, t(label)),
      h('input', {type: 'number', value: s[key], ...props, onchange: e => save({[key]: +e.target.value})}),
    ];
    body.replaceChildren(
      h('h3', {}, t('Stations')),
      h(
        'table',
        {},
        s.stations.map((st, i) =>
          h(
            'tr',
            {},
            h(
              'td',
              {},
              h(
                'label',
                {class: 'row'},
                h('input', {
                  type: 'radio',
                  name: 'active',
                  checked: i === s.station,
                  'aria-label': `${t('Active')}: ${st.name}`,
                  onchange: () => save({station: i, station_chosen: true}),
                }),
                st.name,
              ),
            ),
            h('td', {}, `${st.lat.toFixed(3)}°, ${st.lon.toFixed(3)}°`),
            h('td', {}, locator(st.lat, st.lon)),
            h(
              'td',
              {},
              h(
                'button',
                {
                  class: 'btn sq',
                  onclick: () => {
                    edit = i;
                    render();
                  },
                },
                t('Edit'),
              ),
              ' ',
              h(
                'button',
                {
                  class: 'btn sq bad',
                  disabled: s.stations.length < 2,
                  onclick: () => {
                    const shift = k => (k == null ? null : k === i ? null : k > i ? k - 1 : k);
                    edit = 0;
                    save({stations: s.stations.filter((_, k) => k !== i), station: shift(s.station) ?? 0, second_station: shift(s.second_station)});
                  },
                },
                t('Delete'),
              ),
            ),
          ),
        ),
      ),
      h(
        'button',
        {
          class: 'btn sq',
          onclick: () => {
            edit = app.settings.stations.length;
            render();
          },
        },
        `＋ ${t('New station')}`,
      ),
      stationForm(),
      h(
        'div',
        {class: 'form'},
        h('label', {}, t('Second station (mutual windows)')),
        h(
          'select',
          {onchange: e => save({second_station: e.target.value === '' ? null : +e.target.value})},
          h('option', {value: ''}, t('None')),
          s.stations.map((st, i) => h('option', {value: i, selected: i === s.second_station}, st.name)),
        ),
        number('mask', 'Horizon mask (°)', {min: 0, max: 90}),
        number('min_max_el', 'Minimum elevation of a pass (°)', {min: 0, max: 90}),
        number('pass_hours', 'Hours of predictions', {min: 1, max: 720}),
        h('label', {}, t('Times in UTC')),
        h('input', {type: 'checkbox', checked: s.utc, onchange: e => save({utc: e.target.checked})}),
        navigator.wakeLock ? [h('label', {}, t('Keep the screen on')), h('input', {type: 'checkbox', checked: localStorage.wsAwake === '1', onchange: e => keepAwake(e.target.checked)})] : [],
        h('label', {}, t('Language')),
        h(
          'select',
          {onchange: e => setLanguage(e.target.value)},
          [
            ['', t('As the browser')],
            ['en', 'English'],
            ['es', 'Español'],
          ].map(([v, n]) => h('option', {value: v, selected: language() === v}, n)),
        ),
      ),
    );
  }
  render();
}

const quote = a => (/^[\w@%+=:,./-]+$/.test(a) ? a : `'${a.replaceAll("'", "'\\''")}'`);

export async function robotDialog() {
  const m = await act('mcp');
  if (!m || document.querySelector('dialog')) return;
  const command = `claude mcp add websat -- ${m.command.map(quote).join(' ')}`;
  dialog(
    `🤖 ${t('AI assistants (MCP)')}`,
    h(
      'label',
      {class: 'row'},
      h('input', {
        type: 'checkbox',
        checked: m.enabled,
        onchange: async e => {
          if (!(await act('mcp', 'POST', {enabled: e.target.checked}))) e.target.checked = !e.target.checked;
        },
      }),
      t('Let assistants use Lizard Sat (MCP server on)'),
    ),
    h('p', {}, t('Register it in Claude Code with:')),
    h('pre', {}, command),
    h('button', {class: 'btn sq', onclick: () => copy(command)}, t('Copy')),
    h(
      'p',
      {class: 'muted'},
      `${t('Or over HTTP')}: ${m.url}${m.needs_token ? ` · ${t('with the access token in the header Authorization: Bearer')}` : ''}`,
    ),
    h('h3', {}, t('Last activity')),
    m.calls.length
      ? h(
          'table',
          {},
          m.calls
            .slice(-15)
            .reverse()
            .map(c =>
              h(
                'tr',
                {},
                h('td', {}, fmtTime(c.t * 1000)),
                h('td', {}, c.tool),
                h('td', {class: c.ok === false ? 'bad' : 'ok'}, c.ok == null ? '…' : c.ok ? 'ok' : t('failed')),
              ),
            ),
        )
      : h('div', {class: 'muted'}, t('No calls yet.')),
  );
}

export function helpDialog() {
  if (document.querySelector('dialog')) return;
  dialog(
    t('Keyboard'),
    h(
      'dl',
      {class: 'kv'},
      [
        ['Space', 'Play or pause'],
        ['← →', 'Step 10 seconds (with Shift, 1 minute)'],
        ['/', 'Search'],
        ['↑ ↓', 'Previous or next satellite of the list'],
        ['Esc', 'Close or go back'],
      ].map(([k, v]) => [h('dt', {}, k), h('dd', {}, t(v))]),
    ),
  );
}
