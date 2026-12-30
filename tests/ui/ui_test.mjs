// Browser test of the page: starts web-sat, drives google-chrome headless at two sizes and leaves screenshots.
//   npm i --no-save playwright-core   (anywhere), then
//   NODE_PATH=<that>/node_modules node tests/ui/ui_test.mjs
// WEBSAT_TEST_FOLDER keeps the downloaded elements between runs; SHOTS is where the pictures go.
import {spawn} from 'node:child_process';
import {createRequire} from 'node:module';
import {mkdtempSync, mkdirSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {createServer} from 'node:net';
import {join, dirname} from 'node:path';
import {fileURLToPath} from 'node:url';

const {chromium} = createRequire(import.meta.url)('playwright-core');
const root = join(dirname(fileURLToPath(import.meta.url)), '../..');
const folder = process.env.WEBSAT_TEST_FOLDER || mkdtempSync(join(tmpdir(), 'websat-ui-'));
const shots = process.env.SHOTS || mkdtempSync(join(tmpdir(), 'websat-shots-'));
mkdirSync(shots, {recursive: true});
const port = await new Promise(ok => {
  const s = createServer().listen(0, '127.0.0.1', () => {
    const p = s.address().port;
    s.close(() => ok(p));
  });
});
const url = `http://127.0.0.1:${port}/`;

let server,
  log = '';
async function startServer() {
  server = spawn(join(root, '.venv/bin/python'), ['-m', 'websat', '--port', String(port), '--no-browser', '--folder', folder], {cwd: root});
  server.stderr.on('data', d => (log += d));
  for (let i = 0; i < 100; i++) {
    await sleep(200);
    if (
      await fetch(url + 'api/state').then(
        r => r.ok,
        () => false,
      )
    )
      return;
  }
  throw new Error('the server did not start\n' + log);
}
const stopServer = () =>
  new Promise(ok => {
    if (server.exitCode != null) return ok();
    server.once('exit', ok);
    server.kill();
  });
const sleep = ms => new Promise(r => setTimeout(r, ms));
const failures = [];
const check = (name, ok, extra = '') => {
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${name} ${extra}`);
  if (!ok) failures.push(name);
};
const api = (path, options) => fetch(url + 'api/' + path, options).then(r => r.json());
const post = (path, body, method = 'POST') => api(path, {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
const until = async (fn, ms = 10000) => {
  for (const t = Date.now(); Date.now() - t < ms; await sleep(200)) if (await fn()) return true;
  return false;
};

await startServer();
// The first start downloads the lists.
check('elements loaded', await until(async () => (await api('satellites')).length > 0, 60000));
await post('settings', {
  follow: 'source:stations',
  utc: false,
  favourites: [],
  groups: {},
  min_max_el: 5,
  station: 0,
  station_chosen: false,
  stations: [{name: 'Madrid', lat: 40.4168, lon: -3.7038, alt_m: 660}],
});

const browser = await chromium.launch({
  executablePath: process.env.CHROME || '/usr/bin/google-chrome',
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
});
const errors = [];
let offline = false; // while the server is down its refused connections are expected
async function open(width, height, locale) {
  const context = await browser.newContext({viewport: {width, height}, locale, acceptDownloads: true});
  const page = await context.newPage();
  page.setDefaultTimeout(90000); // software WebGL is slow
  page.on('console', m => {
    if (m.type() === 'error' && !offline) errors.push(`${width}: ${m.text()} ${m.location().url}`);
  });
  page.on('pageerror', e => errors.push(`${width}: ${e.message}`));
  await page.goto(url);
  await page.waitForSelector('.sat');
  await page.waitForFunction(() => window.websat.globe.api?.stats().satellites > 0, null, {timeout: 60000});
  return page;
}
const state = page => page.evaluate(() => window.websat.view.view);
const inspect = page => page.evaluate(() => window.websat.globe.api.inspect(window.websat.selected));
const shot = (page, name) => page.screenshot({path: join(shots, name + '.png')});
const toasts = page => page.locator('.toast:not(.ok)').allTextContents();

try {
  const page = await open(1440, 900, 'es-ES');
  check('spanish from the browser', (await page.getByRole('tab', {name: 'Pases'}).count()) === 1);

  // Choose a satellite: search, click.
  await page.keyboard.press('/');
  await page.keyboard.type('ISS');
  await page.locator('.sat', {hasText: 'ISS (ZARYA)'}).first().click();
  await page.keyboard.press('Escape');
  check('selected', (await state(page)).selected === 25544);
  check('selection reaches the globe', await until(async () => (await inspect(page)).selected === 25544));

  // Passes and detail.
  check('passes listed', await until(async () => (await page.locator('#tab-passes .pass').count()) > 3, 20000));
  check('timeline', (await page.evaluate(() => window.websat.timeline.bars.length)) > 0);
  await page.locator('#tab-passes .pass').filter({hasText: 'ISS (ZARYA)'}).first().click();
  await page.waitForSelector('#tab-passes canvas.chart');
  check(
    'detail: charts and table',
    (await page.locator('#tab-passes canvas.chart').count()) === 2 && (await page.locator('#tab-passes table').count()) === 2,
  );
  await page
    .locator('#tab-passes canvas.chart')
    .first()
    .hover({position: {x: 100, y: 50}});
  await page.getByRole('button', {name: /Simular en el globo/}).click();
  let v = await state(page);
  check(
    'simulation sets the view',
    !v.live && v.rate === 10 && v.pass?.id === v.selected && v.camera === 'follow',
    JSON.stringify([v.live, v.rate, v.camera]),
  );
  check(
    'server has it',
    await until(async () => {
      const s = (await api('state')).view;
      return s.rate === 10 && s.camera === 'follow';
    }),
  );
  check('globe follows', await until(async () => (await inspect(page)).camera === 'follow'));
  await sleep(6000);
  await shot(page, 'pass-detail-1440');

  // Time bar and keyboard.
  await page.locator('.brand').click();
  await page.locator('body').press('Space');
  check('space pauses', (await state(page)).rate === 0);
  const t0 = await page.evaluate(() => window.websat.view.now());
  await page.locator('#live').focus();
  await page.locator('body').press('ArrowRight');
  const t1 = await page.evaluate(() => window.websat.view.now());
  check('arrow steps 10 s', Math.abs(t1 - t0 - 10000) < 5, String(t1 - t0));
  await page.locator('#reverse').click();
  check('reverse', (await state(page)).rate < 0);
  await page.locator('#speed').selectOption('1000');
  check('speed keeps the direction', (await state(page)).rate === -1000);
  await page.locator('#play').click(); // paused, so that the slider can be compared
  await page.locator('#slider').fill('3600');
  const t2 = await page.evaluate(() => window.websat.view.now() - Date.now());
  check('slider', Math.abs(t2 - 3600e3) < 60e3, `${t2} ${JSON.stringify(await state(page))}`);
  await page.locator('#live').click();
  check('live again', (await state(page)).live);

  // Next and previous day.
  await page.getByRole('button', {name: /← Lista/}).click();
  await page.getByRole('button', {name: 'Día siguiente'}).click();
  check('next day', await until(async () => (await page.locator('#tab-passes .day').count()) === 1));
  await page.getByRole('button', {name: 'Día anterior'}).click();
  await page.getByRole('button', {name: 'Día anterior'}).click();
  check('past passes', await until(async () => /terminado/.test(await page.locator('#tab-passes').textContent())));
  await page.locator('#tab-passes .filters .btn.grow').click();

  // Export.
  const download = page.waitForEvent('download');
  await page.locator('#tab-passes .filters').getByRole('button', {name: '.ics'}).click();
  check('ics download', (await (await download).suggestedFilename()) === 'passes.ics');

  // Satellite and sky tabs.
  await page.getByRole('tab', {name: 'Satélite'}).click();
  await page.waitForSelector('#tab-satellites [data-live="el"]');
  check('live numbers', await until(async () => /°/.test(await page.locator('[data-live="el"]').textContent())));
  await page.locator('#tab-satellites summary', {hasText: 'TLE'}).click();
  check('tle', /^1 25544/m.test(await page.locator('#tab-satellites pre').textContent()));
  await page.locator('#tab-satellites summary', {hasText: 'Añadir una frecuencia'}).click();
  await page.locator('#tab-satellites input[name="description"]').fill('<b>mine</b>');
  await page.locator('#tab-satellites input[name="down"]').fill('436.7');
  await page.locator('#tab-satellites form button').click();
  check('own transmitter, as text', await until(async () => (await page.locator('#tab-satellites .card', {hasText: '<b>mine</b>'}).count()) === 1));
  await page.locator('#tab-satellites .card', {hasText: '<b>mine</b>'}).getByRole('button', {name: 'Borrar'}).click();
  check('transmitter removed', await until(async () => (await page.locator('#tab-satellites .card', {hasText: '<b>mine</b>'}).count()) === 0));
  await page.locator('#tab-satellites button[aria-pressed]').first().click();
  check('favourite', await until(async () => (await api('state')).settings.favourites.includes(25544)));
  await page.locator('#tab-satellites').evaluate(e => (e.scrollTop = 0));
  await shot(page, 'satellite-1440');
  await page.locator('#follow').selectOption('source:amateur');
  await page.getByRole('tab', {name: 'Cielo'}).click();
  check('sky list', await until(async () => (await page.locator('#tab-sky tbody tr').count()) > 0));
  await page.locator('#cams [data-cam="home"]').click();
  await page.locator('#layersBtn').click();
  await page.locator('#layers select').first().selectOption('all');
  await page.locator('.brand').click();
  await sleep(3000);
  await shot(page, 'sky-1440');

  // Sources: paste, planned orbit, file, follow one.
  await page.locator('#sourcesBtn').click();
  await page.waitForSelector('dialog .card');
  await page.locator('dialog summary', {hasText: 'Órbita planificada'}).click();
  await page.locator('dialog details', {hasText: 'Órbita planificada'}).locator('button.go').click();
  check('planned orbit', await until(async () => (await api('satellites?view=0')).some(s => s.id === 99100)));
  const tle = (await api('satellites/25544')).tle;
  await page
    .locator('dialog input[type=file][accept]')
    .setInputFiles({name: 'mine.tle', mimeType: 'text/plain', buffer: Buffer.from(tle.replace('ISS (ZARYA)', 'MY <i>ISS</i>'))});
  check('file source', await until(async () => (await api('state')).sources.some(s => s.name === 'mine' && s.count === 1)));
  check('file source listed', await until(async () => (await page.locator('dialog .card', {hasText: 'mine'}).count()) >= 1));
  await shot(page, 'sources-1440');
  await page.locator('dialog .card', {hasText: 'mine'}).getByRole('button', {name: 'Seguir solo esta'}).click();
  check('follow only this', await until(async () => (await api('state')).settings.follow === 'source:mine'));
  page.once('dialog', d => d.accept());
  await page.locator('dialog .card', {hasText: 'mine'}).getByRole('button', {name: 'Borrar'}).click();
  check('source deleted', await until(async () => !(await api('state')).sources.some(s => s.name === 'mine')));
  await page.keyboard.press('Escape');
  await post('settings', {follow: 'source:stations'});

  // Settings and assistant dialogs.
  await page.locator('#settingsBtn').click();
  await page.locator('dialog input[name="locator"]').fill('JN11bk');
  await page.locator('dialog input[name="locator"]').blur();
  check('locator fills coordinates', Math.abs(+(await page.locator('dialog input[name="lat"]').inputValue()) - 41.4375) < 0.01);
  await page.locator('dialog').getByRole('button', {name: 'Guardar estación'}).click();
  check('station saved', await until(async () => (await api('state')).settings.station_chosen));
  await shot(page, 'settings-1440');
  // A new station, by clicking on the globe; what was written in the form is kept.
  await page.locator('dialog').getByRole('button', {name: 'Nueva estación'}).click();
  await page.locator('dialog input[name="alt_m"]').fill('123');
  await page.locator('dialog').getByRole('button', {name: 'Elegir en el mapa'}).click();
  check('nothing to use before the click', await page.getByRole('button', {name: 'Usar este sitio'}).isDisabled());
  await page.locator('#cams [data-cam="station"]').click();
  await sleep(1500);
  const map = await page.locator('#globe').boundingBox();
  await page.mouse.click(map.x + map.width / 2, map.y + map.height / 2);
  check('the click gives a place', await until(async () => await page.getByRole('button', {name: 'Usar este sitio'}).isEnabled()));
  await shot(page, 'placing-1440');
  await page.getByRole('button', {name: 'Usar este sitio'}).click();
  const field = name => page.locator(`dialog input[name="${name}"]`).inputValue();
  // The camera is over the active station, JN11bk.
  check('the place is in the form', Math.abs(+(await field('lat')) - 41.4375) < 0.2 && Math.abs(+(await field('lon')) - 2.125) < 0.2, await field('lat'));
  check('the rest of the form is kept', (await field('alt_m')) === '123' && (await field('locator')).startsWith('JN'));
  await page.locator('dialog').getByRole('button', {name: 'Elegir en el mapa'}).click();
  await page.locator('#placing').waitFor();
  await page.keyboard.press('Escape');
  await page.locator('dialog').waitFor();
  await sleep(500); // the same key must not close it
  check('Escape goes back to the form', (await field('alt_m')) === '123');
  await page.locator('dialog').getByRole('button', {name: 'Guardar estación'}).click();
  check('station of the map saved', await until(async () => (await api('state')).settings.stations.length === 2));
  await page.locator('dialog').getByRole('button', {name: 'Borrar'}).last().click();
  check('and deleted', await until(async () => (await api('state')).settings.stations.length === 1));
  await page.keyboard.press('Escape');
  // The same from the first steps, which are still open.
  await page.locator('#welcome').getByRole('button', {name: 'Elegir en el mapa'}).click();
  check('the first steps leave the map free', await page.locator('#welcome').isHidden());
  await page.mouse.click(map.x + map.width / 2, map.y + map.height / 2);
  await page.getByRole('button', {name: 'Usar este sitio'}).click();
  check('place of the first steps saved', await until(async () => Math.abs((await api('state')).settings.stations[0].lat - 41.4375) < 0.2));
  await page.locator('#welcome').getByRole('button', {name: 'Saltar'}).click();
  await page.keyboard.press('Escape');
  await page.locator('#robot').click();
  check('mcp command', /claude mcp add web-sat -- .*websat.* mcp/.test(await page.locator('dialog pre').textContent()));
  await page.keyboard.press('Escape');

  // Another window: the view is shared.
  const other = await open(1024, 768, 'en-GB');
  await other.locator('#cams [data-cam="station"]').click();
  check('shared view', await until(async () => (await state(page)).camera === 'station'));
  check('notice of the change', await page.locator('#notice').isVisible());
  await other.locator('#modes [data-mode="2D"]').click();
  check('2D shared', await until(async () => (await inspect(page)).mode === '2D'));
  await other.locator('#modes [data-mode="3D"]').click();
  await other.getByRole('tab', {name: 'Passes'}).click();
  check('passes at 1024', await until(async () => (await other.locator('#tab-passes .pass').count()) > 0, 20000));
  const width = await other.evaluate(() => [document.documentElement.scrollWidth, document.querySelector('#center').clientWidth]);
  check('fits 1024', width[0] <= 1024 && width[1] > 380, JSON.stringify(width));
  await other.locator('#cams [data-cam="home"]').click();
  await sleep(4000);
  await shot(other, 'main-1024');
  await other.locator('#leftBtn').click();
  check('column collapses', await other.locator('#left').isHidden());
  await other.locator('#leftBtn').click();
  await other.close();

  // The note of the assistant and a screenshot, asked as an assistant would.
  const call = (name, args) =>
    fetch(url + 'mcp', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', Accept: 'application/json', 'MCP-Protocol-Version': '2025-06-18'},
      body: JSON.stringify({jsonrpc: '2.0', id: 1, method: 'tools/call', params: {name, arguments: args}}),
    })
      .then(r => r.text())
      .then(t => {
        try {
          return JSON.parse(t);
        } catch {
          return t;
        }
      });
  await page.bringToFront();
  await page.locator('.brand').click();
  const shown = await call('show', {note: 'A caption <img src=x> from the assistant'});
  check('note over the globe', await until(async () => await page.locator('#note').isVisible()), JSON.stringify(shown).slice(0, 200));
  const picture = await call('screenshot', {});
  const image = picture.result?.content.find(c => c.type === 'image');
  if (image) writeFileSync(join(shots, 'screenshot-tool.png'), Buffer.from(image.data, 'base64'));
  check('screenshot tool', !!image && image.data.length > 20000, JSON.stringify(picture).slice(0, 200));
  await shot(page, 'note-1440');
  await page.locator('#noteClose').click();
  check('note closed', await until(async () => (await api('state')).view.note === null));

  // Sky camera, timeline, groups, drag and drop, second station.
  await page.getByRole('tab', {name: 'Satélite'}).click();
  page.once('dialog', d => d.accept('<u>grupo</u>'));
  await page.locator('#tab-satellites select').selectOption('+');
  check(
    'group',
    await until(async () => Object.values((await api('state')).settings.groups).some(g => g.name === '<u>grupo</u>' && g.members.includes(25544))),
  );
  await page.locator('#cams [data-cam="sky"]').click();
  check('sky camera', await until(async () => (await inspect(page)).camera === 'sky'));
  await sleep(3000);
  await shot(page, 'from-station-1440');
  await page.locator('#cams [data-cam="home"]').click();
  await post('settings', {
    stations: [
      {name: 'Madrid', lat: 40.4168, lon: -3.7038, alt_m: 660},
      {name: 'Paris', lat: 48.85, lon: 2.35},
    ],
    second_station: 1,
  });
  await sleep(1500);
  const bar = await page.evaluate(() => {
    const b = window.websat.timeline.bars[0];
    return b && {x: b.x + b.w / 2, y: b.y + 8, id: b.p.id};
  });
  await page.locator('#tlCanvas').click({position: {x: bar.x, y: bar.y}});
  check(
    'timeline click opens the pass',
    await until(async () => (await page.locator('#tab-passes canvas.chart').count()) === 2 && (await state(page)).selected === bar.id),
  );
  check(
    'mutual window',
    /las dos estaciones/.test(await page.locator('#tab-passes').textContent()) ||
      (await api(`pass?id=${bar.id}&tca=${await page.evaluate(() => window.websat.passes.detail.p.tca)}`)).mutual.length === 0,
  );
  check('no null written', !/\bnull\b|undefined|NaN/.test(await page.locator('body').innerText()));
  const data = await page.evaluateHandle(text => {
    const d = new DataTransfer();
    d.items.add(new File([text], 'dropped.tle'));
    return d;
  }, tle);
  await page.dispatchEvent('body', 'drop', {dataTransfer: data});
  check('dropped file', await until(async () => (await api('state')).sources.some(x => x.name === 'dropped')));
  const id = (await api('state')).sources.find(x => x.name === 'dropped').id;
  await api(`sources/${id}`, {method: 'DELETE'});

  check('no error toasts', (await toasts(page)).length === 0, JSON.stringify(await toasts(page)));

  // Reconnection.
  offline = true;
  await stopServer();
  check('offline notice', await until(async () => await page.locator('#offline').isVisible()));
  await startServer();
  check('reconnects', await until(async () => await page.locator('#offline').isHidden(), 15000));
  await sleep(2000);
  offline = false;
  await page.locator('#cams [data-cam="free"]').click();
  await page.locator('#cams [data-cam="home"]').click();
  check('works after reconnecting', await until(async () => (await api('state')).view.camera === 'home'));
} catch (e) {
  check('run', false, e.stack);
  for (const [i, p] of browser
    .contexts()
    .flatMap(c => c.pages())
    .entries())
    await shot(p, 'failed-' + i).catch(() => {});
  console.log(errors.join('\n'));
} finally {
  await browser.close();
  await stopServer();
}
check('no console errors', errors.length === 0, '\n' + errors.join('\n'));
console.log(`screenshots in ${shots}; ${failures.length} failures`);
process.exit(failures.length ? 1 : 0);
