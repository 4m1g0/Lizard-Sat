// The dialog of the sources of elements: their age and errors, and every way of adding satellites.
import {h, api, act, toast, dialog, age, fmtDateTime, fromInput, toInput, DAY} from './util.js';
import {t} from './i18n.js';

let open = null; // {dialog, list, editing}

const HOUR = 3600e3;

const isCelestrak = url => {
  try {
    return /(^|\.)celestrak\.(org|com)\.?$/.test(new URL(url).hostname);
  } catch {
    return false;
  }
};

/** When the server downloads it by itself next (the rules of store.py), or null if it does not. */
function nextUpdate(s) {
  if (s.kind !== 'url' || !s.enabled || !s.update_hours) return null;
  const hours = Math.max(s.update_hours, isCelestrak(s.url) ? 2 : 1);
  return Math.max(s.fetched ? s.fetched + hours * HOUR : 0, s.error ? s.tried + HOUR / 6 : 0);
}

/** One download for each address, and none of Celestrak that was tried less than 2 hours ago: it blocks who repeats. */
async function updateAll(app, button) {
  const seen = new Set(),
    due = [];
  let skipped = 0;
  for (const s of app.sources.filter(x => x.kind === 'url' && x.enabled)) {
    if (seen.has(s.url) || (isCelestrak(s.url) && Date.now() - Math.max(s.fetched, s.tried) < 2 * HOUR)) skipped++;
    else due.push(s);
    seen.add(s.url);
  }
  button.disabled = true;
  button.textContent = t('Updating…');
  let done = 0;
  const failed = [];
  for (const s of due) {
    const r = await act(`sources/${s.id}/update`, 'POST');
    if (r && !r.reason) done++;
    else if (r) failed.push(`${s.name}: ${r.reason}`);
  }
  toast(`${t('{n} updated, {m} not yet due', {n: done, m: skipped})}${failed.length ? ` · ${failed.join(' · ')}` : ''}`, !failed.length);
  button.disabled = false;
  button.textContent = t('Update all');
}

export async function uploadFile(app, file, replace) {
  const form = new FormData();
  form.append('file', file);
  if (replace) form.append('replace', replace);
  const r = await act('sources/file', 'POST', form);
  if (r)
    toast(
      `${r.source.name}: ${t('{n} satellites', {n: r.count})}${r.errors.length ? ` · ${r.errors.length} ${t('errors')}: ${r.errors[0]}` : ''}`,
      !r.errors.length,
    );
  return r;
}

export function refreshSources(app) {
  if (open) render(app);
}

export function sourcesDialog(app) {
  if (open) return;
  const list = h('div');
  const all = h('button', {class: 'btn sq', onclick: e => updateAll(app, e.currentTarget)}, t('Update all'));
  const d = dialog(t('Sources of elements'), h('div', {class: 'row'}, all), list, adding(app));
  open = {dialog: d, list, editing: null};
  d.addEventListener('close', () => (open = null));
  app.view.set({panel: 'sources'});
  d.addEventListener('close', () => app.view.set({panel: app.tab}));
  render(app);
}

function render(app) {
  open.list.replaceChildren(...app.sources.map(s => card(app, s)));
}

function card(app, s) {
  const a = age(s.newest_epoch),
    old = age(s.oldest_epoch);
  const remote = s.kind === 'url';
  const patch = body => act(`sources/${s.id}`, 'PATCH', body);
  if (open.editing === s.id) return editForm(app, s);
  const next = nextUpdate(s);
  return h(
    'div',
    {class: 'card'},
    h(
      'div',
      {class: 'row'},
      h(
        'label',
        {class: 'row grow'},
        h('input', {type: 'checkbox', checked: s.enabled, onchange: e => patch({enabled: e.target.checked})}),
        h('b', {}, s.name),
        h('span', {class: 'tag'}, t(s.kind === 'url' ? 'address' : s.kind === 'file' ? 'file' : 'by hand')),
        h('span', {class: 'muted'}, t('{n} satellites', {n: s.count})),
        s.updating ? h('span', {class: 'warn'}, t('Updating…')) : null,
      ),
      s.count
        ? h(
            'span',
            {class: a.cls, title: t('Age of the newest and of the oldest elements')},
            `${a.text} · ${a.word}`,
            h('span', {class: 'muted'}, ` (${t('oldest')} ${old.text})`),
          )
        : null,
    ),
    remote ? h('div', {class: 'muted small', style: {'overflow-wrap': 'anywhere'}}, s.url) : null,
    remote
      ? h(
          'div',
          {class: 'muted small'},
          (s.fetched ? `${t('Updated')} ${fmtDateTime(s.fetched)}` : t('Never downloaded')) +
            ` · ${s.update_hours ? t('every {n} h', {n: s.update_hours}) : t('only by hand')}` +
            (next == null ? '' : ` · ${t('next: {when}', {when: next > Date.now() ? fmtDateTime(next) : t('soon')})}`),
        )
      : null,
    s.error ? h('div', {class: 'bad small'}, `⚠ ${s.error}`) : null,
    h(
      'div',
      {class: 'row'},
      remote
        ? h(
            'button',
            {
              class: 'btn sq',
              onclick: async e => {
                const b = e.currentTarget;
                b.disabled = true;
                b.textContent = t('Updating…');
                const r = await act(`sources/${s.id}/update`, 'POST');
                if (r) toast(r.reason || `${s.name}: ${t('updated')}`, !r.reason);
                b.disabled = false;
                b.textContent = t('Update now');
              },
            },
            t('Update now'),
          )
        : null,
      h(
        'button',
        {
          class: 'btn sq',
          disabled: !s.enabled,
          'aria-pressed': String(app.settings.follow === `source:${s.id}`),
          onclick: () => app.saveSettings({follow: `source:${s.id}`}).then(() => render(app)),
        },
        t('Follow only this'),
      ),
      s.kind === 'file'
        ? h(
            'label',
            {class: 'btn sq'},
            t('Replace file'),
            h('input', {type: 'file', hidden: true, onchange: e => e.target.files[0] && uploadFile(app, e.target.files[0], s.id)}),
          )
        : null,
      s.kind !== 'manual'
        ? h(
            'button',
            {
              class: 'btn sq',
              onclick: () => {
                open.editing = s.id;
                render(app);
              },
            },
            t('Edit'),
          )
        : null,
      s.kind !== 'manual'
        ? h(
            'button',
            {class: 'btn sq bad', onclick: () => confirm(t('Delete {name}?', {name: s.name})) && act(`sources/${s.id}`, 'DELETE')},
            t('Delete'),
          )
        : null,
    ),
  );
}

const field = (label, props) => [h('label', {}, t(label)), h('input', {step: 'any', ...props})];
const values = form => Object.fromEntries(new FormData(form));
const submit = fn => async e => {
  e.preventDefault();
  const form = e.target,
    button = form.querySelector('button.go');
  button.disabled = true;
  try {
    if ((await fn(values(form), form)) !== false) form.reset();
  } finally {
    button.disabled = false;
  }
};
const go = label => h('div', {class: 'row'}, h('button', {class: 'btn pri go'}, t(label)));

function editForm(app, s) {
  const done = () => {
    open.editing = null;
    if (open) render(app);
  };
  return h(
    'form',
    {
      class: 'card form',
      onsubmit: async e => {
        e.preventDefault();
        const v = values(e.target),
          body = {name: v.name};
        if (s.kind === 'url') {
          Object.assign(body, {url: v.url, update_hours: +v.update_hours, user: v.user});
          if (v.password) body.password = v.password;
        }
        if (await act(`sources/${s.id}`, 'PATCH', body)) done();
      },
    },
    field('Name', {name: 'name', value: s.name, required: true}),
    s.kind === 'url'
      ? [
          field('Address', {name: 'url', type: 'url', value: s.url, required: true}),
          field('Update every (hours, 0: by hand)', {name: 'update_hours', type: 'number', min: 0, value: s.update_hours, step: 1}),
          field('User', {name: 'user', value: s.user, autocomplete: 'off'}),
          field('Password', {name: 'password', type: 'password', autocomplete: 'new-password', placeholder: s.has_password ? t('(unchanged)') : ''}),
        ]
      : null,
    h('div', {class: 'row'}, h('button', {class: 'btn pri'}, t('Save')), h('button', {class: 'btn', type: 'button', onclick: done}, t('Cancel'))),
  );
}

function section(title, ...kids) {
  return h('details', {}, h('summary', {}, t(title)), kids);
}

function adding(app) {
  const preset = h('select', {'aria-label': t('Preset')});
  api('presets')
    .then(list => preset.replaceChildren(...list.map(p => h('option', {value: p.url, 'data-name': p.name}, p.name))))
    .catch(e => toast(e.message));
  const addUrl = body => act('sources', 'POST', body);
  return h(
    'div',
    {},
    h('h3', {}, t('Add')),
    section(
      'From the presets of Celestrak',
      h(
        'div',
        {class: 'row'},
        preset,
        h('button', {class: 'btn pri', onclick: () => addUrl({name: preset.selectedOptions[0].dataset.name, url: preset.value})}, t('Add')),
      ),
    ),
    section(
      'From an address',
      h(
        'form',
        {class: 'form', onsubmit: submit(async v => !!(await addUrl({...v, update_hours: +v.update_hours})))},
        field('Name', {name: 'name', required: true, placeholder: 'FOSSA'}),
        field('Address', {name: 'url', type: 'url', required: true, placeholder: 'https://…'}),
        field('Update every (hours, 0: by hand)', {name: 'update_hours', type: 'number', min: 0, value: 12, step: 1}),
        field('User (optional)', {name: 'user', autocomplete: 'off'}),
        field('Password (optional)', {name: 'password', type: 'password', autocomplete: 'new-password'}),
        go('Add'),
      ),
    ),
    section(
      'By NORAD number',
      h(
        'form',
        {
          class: 'form',
          onsubmit: submit(async v => {
            const n = Number(v.norad),
              url = `https://celestrak.org/NORAD/elements/gp.php?CATNR=${n}&FORMAT=json`,
              key = `wsNorad${n}`;
            // Also after its source was deleted: the same address is not asked for twice in 2 hours
            if (app.sources.some(s => s.url === url) || Date.now() - (+localStorage[key] || 0) < 2 * HOUR) {
              toast(t('That number was already asked for: update its source, or wait 2 hours'));
              return false;
            }
            const r = await addUrl({name: `NORAD ${n}`, url, update_hours: v.keep ? 12 : 0});
            if (r) localStorage[key] = Date.now();
            return !!r;
          }),
        },
        field('NORAD number', {name: 'norad', type: 'number', min: 1, max: 999999999, step: 1, required: true}),
        h('label', {class: 'row wide'}, h('input', {type: 'checkbox', name: 'keep'}), t('Keep it updated (every 12 h)')),
        go('Add'),
      ),
    ),
    section(
      'From a file',
      h('p', {class: 'muted'}, t('TLE, or OMM in JSON, CSV or XML. You can also drop the file on the page.')),
      h('input', {
        type: 'file',
        'aria-label': t('File'),
        accept: '.tle,.txt,.3le,.json,.csv,.xml',
        onchange: async e => {
          if (e.target.files[0]) await uploadFile(app, e.target.files[0]);
          e.target.value = '';
        },
      }),
    ),
    section(
      'Paste text',
      h(
        'form',
        {
          onsubmit: submit(async v => {
            const r = await act('manual', 'POST', {text: v.text});
            if (r) toast(`${t('Added')}: ${r.added.map(x => x.name).join(', ')}${r.errors.length ? ` · ${r.errors[0]}` : ''}`, !r.errors.length);
            return !!r;
          }),
        },
        h('textarea', {name: 'text', required: true, 'aria-label': t('TLE or OMM text'), spellcheck: 'false'}),
        go('Add'),
      ),
    ),
    section(
      'Orbital elements by hand',
      h(
        'form',
        {
          class: 'form',
          onsubmit: submit(async v => {
            const e = {name: v.name, id: +v.id, epoch_ms: fromInput(v.epoch)};
            for (const k of ['mean_motion', 'eccentricity', 'inclination', 'raan', 'arg_perigee', 'mean_anomaly', 'bstar']) e[k] = +v[k];
            return !!(await act('manual', 'POST', {elements: e}));
          }),
        },
        field('Name', {name: 'name', required: true}),
        field('Number', {name: 'id', type: 'number', required: true, min: 1, value: 99001}),
        field('Epoch', {name: 'epoch', type: 'datetime-local', step: 1, required: true, value: toInput(Date.now())}),
        [
          ['mean_motion', 'Mean motion (rev/day)', 15.2],
          ['eccentricity', 'Eccentricity', 0.0005],
          ['inclination', 'Inclination (°)', 97.5],
          ['raan', 'RAAN (°)', 0],
          ['arg_perigee', 'Argument of perigee (°)', 0],
          ['mean_anomaly', 'Mean anomaly (°)', 0],
          ['bstar', 'B*', 0],
        ].map(([name, label, value]) => field(label, {name, type: 'number', required: true, value})),
        go('Add'),
      ),
    ),
    section(
      'Planned orbit',
      h(
        'form',
        {class: 'form', onsubmit: submit(async v => !!(await act('manual', 'POST', {
          design: {
            name: v.name,
            id: +v.id,
            perigee_km: +v.height,
            apogee_km: v.apogee,
            inclination: v.inclination,
            raan: v.raan,
            ltan_hours: v.raan === '' ? v.ltan : '',
            arg_perigee: v.argp,
          },
        })))},
        field('Name', {name: 'name', required: true, value: t('Planned satellite')}),
        field('Number', {name: 'id', type: 'number', min: 1, value: 99100}),
        field('Height (km)', {name: 'height', type: 'number', min: 160, max: 40000, value: 550, required: true}),
        field('Apogee (km, empty: circular)', {name: 'apogee', type: 'number', min: 160, max: 400000}),
        field('Inclination (°, empty: sun-synchronous)', {name: 'inclination', type: 'number', min: 0, max: 180}),
        field('Local time of ascending node (h)', {name: 'ltan', type: 'number', min: 0, max: 24, value: 10.5}),
        field('RAAN (°, instead of the local time)', {name: 'raan', type: 'number', min: 0, max: 360}),
        field('Argument of perigee (°)', {name: 'argp', type: 'number', min: 0, max: 360, value: 0}),
        go('Add'),
      ),
    ),
  );
}

