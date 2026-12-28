// The same maths as the globe (satellite.js), for the numbers that change every second.
import * as sat from './globe/lib/satellite/satellite.js';
import {clamp} from './util.js';

export const C = 299792.458; // km/s
const RE = 6378.137;
const RAD = Math.PI / 180,
  DEG = 180 / Math.PI,
  AU = 149597870.7;
const cache = new Map();
const julian = ms => ms / 86400000 + 2440587.5;

function satrec(s) {
  let c = cache.get(s.id);
  if (!c || c.omm !== s.omm) {
    let rec = null;
    try {
      rec = sat.json2satrec(s.omm);
    } catch {
      /* bad elements: no numbers for it */
    }
    cache.set(s.id, (c = {omm: s.omm, rec}));
  }
  return c.rec;
}

const observer = st => ({latitude: st.lat * RAD, longitude: st.lon * RAD, height: (st.alt_m || 0) / 1000});

function state(s, ms) {
  const rec = satrec(s);
  if (!rec) return null;
  const r = sat.sgp4(rec, (julian(ms) - rec.jdsatepoch) * 1440);
  return r && Number.isFinite(r.position?.x) ? r : null;
}

/** {az, el, range, rate} from a station, or null. */
export function look(s, station, ms) {
  const st = state(s, ms);
  if (!st || !station) return null;
  const g = sat.gstime(julian(ms)),
    pos = sat.eciToEcf(st.position, g),
    obs = observer(station);
  const a = sat.ecfToLookAngles(obs, pos),
    v = sat.eciToEcfVelocity(st.position, st.velocity, g),
    o = sat.geodeticToEcf(obs);
  const rate = ((pos.x - o.x) * v.x + (pos.y - o.y) * v.y + (pos.z - o.z) * v.z) / a.rangeSat;
  return {az: (a.azimuth * DEG + 360) % 360, el: a.elevation * DEG, range: a.rangeSat, rate};
}

/** {lat, lon, alt, speed, sunlit} of the subpoint. */
export function ground(s, ms) {
  const st = state(s, ms);
  if (!st) return null;
  const g = sat.eciToGeodetic(st.position, sat.gstime(julian(ms))),
    v = st.velocity;
  const sun = sat.sunPos(julian(ms)).rsun;
  return {
    lat: g.latitude * DEG,
    lon: ((g.longitude * DEG + 540) % 360) - 180,
    alt: g.height,
    speed: Math.hypot(v.x, v.y, v.z),
    sunlit: sat.shadowFraction(sun, st.position) < 0.5,
  };
}

export const footprintKm = alt => 2 * RE * Math.acos(RE / (RE + Math.max(alt, 0)));

export function sunLook(station, ms) {
  const r = sat.sunPos(julian(ms)).rsun;
  const a = sat.ecfToLookAngles(observer(station), sat.eciToEcf({x: r.x * AU, y: r.y * AU, z: r.z * AU}, sat.gstime(julian(ms))));
  return {az: (a.azimuth * DEG + 360) % 360, el: a.elevation * DEG};
}
/** Right ascension of the mean sun, degrees: for the local time of a planned orbit. */
export const meanSunRa = ms => (280.46 + 0.9856474 * (julian(ms) - 2451545) + 360000) % 360;

export const downlinkAt = (hz, rate) => hz * (1 - rate / C);
export const uplinkAt = (hz, rate) => hz / (1 - rate / C);

export const compass = az => ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'][Math.round(az / 45) % 8];

export function locator(lat, lon) {
  let x = clamp(lon + 180, 0, 359.99999),
    y = clamp(lat + 90, 0, 179.99999);
  const A = 'ABCDEFGHIJKLMNOPQRSTUVWX';
  const out = A[Math.floor(x / 20)] + A[Math.floor(y / 10)] + Math.floor((x % 20) / 2) + Math.floor(y % 10);
  x %= 2;
  y %= 1;
  return out + (A[Math.floor(x * 12)] + A[Math.floor(y * 24)]).toLowerCase();
}

/** Centre of a locator square of 4, 6 or 8 characters, or null. */
export function fromLocator(text) {
  const m = /^([a-r]{2})(\d\d)([a-x]{2})?(\d\d)?$/i.exec(text.trim());
  if (!m || (m[4] && !m[3])) return null;
  const up = m[1].toUpperCase().charCodeAt.bind(m[1].toUpperCase());
  let lon = (up(0) - 65) * 20 - 180 + +m[2][0] * 2,
    lat = (up(1) - 65) * 10 - 90 + +m[2][1],
    w = 2,
    hh = 1;
  if (m[3]) {
    const p = m[3].toLowerCase();
    w /= 24;
    hh /= 24;
    lon += (p.charCodeAt(0) - 97) * w;
    lat += (p.charCodeAt(1) - 97) * hh;
  }
  if (m[4]) {
    w /= 10;
    hh /= 10;
    lon += +m[4][0] * w;
    lat += +m[4][1] * hh;
  }
  return {lat: lat + hh / 2, lon: lon + w / 2};
}
