// The dialog of the sources of elements: their age and errors, and every way of adding satellites.
import {h, api, act, toast, dialog, age, fmtDateTime, fromInput, toInput, DAY} from './util.js';
import {t} from './i18n.js';

let open = null; // {dialog, list, editing}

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
  const d = dialog(t('Sources of elements'), list, adding(app));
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
            ` · ${s.update_hours ? t('every {n} h', {n: s.update_hours}) : t('only by hand')}`,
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
          design: {name: v.name, id: +v.id, perigee_km: +v.height, inclination: v.inclination, ltan_hours: v.ltan},
        })))},
        field('Name', {name: 'name', required: true, value: t('Planned satellite')}),
        field('Number', {name: 'id', type: 'number', min: 1, value: 99100}),
        field('Height (km)', {name: 'height', type: 'number', min: 160, max: 40000, value: 550, required: true}),
        field('Inclination (°, empty: sun-synchronous)', {name: 'inclination', type: 'number', min: 0, max: 180}),
        field('Local time of ascending node (h)', {name: 'ltan', type: 'number', min: 0, max: 24, value: 10.5}),
        go('Add'),
      ),
    ),
  );
}

