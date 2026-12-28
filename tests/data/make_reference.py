"""Writes reference.json with skyfield, independent of websat. Run it outside the project environment:
    python make_reference.py path/to/de421.bsp fossa.tle > reference.json
UT1 is taken as UTC, as in websat, by fixing delta T at TT - UTC.
"""
import json
import math
import sys

import numpy as np
from skyfield.api import EarthSatellite, load, load_file, wgs84

START = 1798070400000                           # 2026-12-24T00:00:00Z
END = START + 3 * 86_400_000
STATIONS = [("Madrid", 40.4168, -3.7038, 660.0), ("Svalbard", 78.2300, 15.3900, 450.0), ("Sydney", -33.8688, 151.2093, 30.0)]
STEP = 10.0                                     # s
PAD = 86_400.0                                  # s searched on each side of the window

ts = load.timescale(delta_t=69.184)


def checksum(line):
    return str(sum(int(c) if c.isdigit() else c == "-" for c in line) % 10)


def tle(name, number, inclination, raan, eccentricity, argp, anomaly, motion, bstar=" 00000+0"):
    one = f"1 {number:05d}U 26001A   26358.00000000  .00000000  00000+0 {bstar} 0  999"
    two = f"2 {number:05d} {inclination:8.4f} {raan:8.4f} {int(round(eccentricity * 1e7)):07d} {argp:8.4f} {anomaly:8.4f} {motion:11.8f}    1"
    return [name, one + checksum(one), two + checksum(two)]


def satellites(path):
    lines = [line.rstrip() for line in open(path).read().splitlines() if line.strip()]
    real = {lines[i].strip(): [lines[i].strip(), lines[i + 1], lines[i + 2]] for i in range(0, len(lines), 3)}
    return [
        real["FOSSASAT-2E19 (TAT-E)"], real["FOSSASAT-2E21"],
        tle("ISS-LIKE", 90001, 51.6400, 120.0, 0.0005, 30.0, 40.0, 15.50000000, " 30000-3"),
        tle("LOW INCLINATION", 90002, 30.0000, 200.0, 0.0010, 10.0, 0.0, 14.90000000),
        tle("MOLNIYA", 90003, 63.4000, 250.0, 0.7200, 270.0, 10.0, 2.00610000),
        tle("GPS", 90004, 55.0000, 80.0, 0.0100, 45.0, 100.0, 2.00560000),
        tle("GEOSTATIONARY", 90005, 0.0500, 0.0, 0.0002, 0.0, 62.5, 1.00273000),
        tle("GTO", 90006, 27.0000, 10.0, 0.7300, 180.0, 0.0, 2.27000000),
        tle("POLAR 1200", 90007, 87.9000, 300.0, 0.0002, 90.0, 270.0, 13.15000000),
    ]


def time_at(seconds):
    return ts.utc(2026, 12, 24, 0, 0, seconds)


def ms(seconds):
    return START + round(float(seconds) * 1000)


def passes(sat, topo, grid):
    difference = sat - topo

    def elevation(seconds):
        return difference.at(time_at(seconds)).altaz()[0].degrees

    seconds = np.concatenate([part for part, _ in grid])
    el = np.concatenate([difference.at(t).altaz()[0].degrees for _, t in grid])
    over = el >= 0
    if over.all():
        return [{"continuous": True}]
    change = np.diff(np.concatenate(([0], over.astype(int), [0])))
    first, last = np.nonzero(change == 1)[0], np.nonzero(change == -1)[0] - 1
    inside = (first > 0) & (last < len(seconds) - 1)
    first, last = first[inside], last[inside]
    if not len(first):
        return []

    def crossing(below, above):
        for _ in range(14):
            middle = (below + above) / 2
            up = elevation(middle) >= 0
            below, above = np.where(up, below, middle), np.where(up, middle, above)
        return above

    aos = crossing(seconds[first - 1], seconds[first])
    los = crossing(seconds[last + 1], seconds[last])
    top = np.array([seconds[i + np.argmax(el[i:j + 1])] for i, j in zip(first, last)])
    a, b = top - STEP, top + STEP
    for _ in range(30):
        low, high = a + (b - a) / 3, b - (b - a) / 3
        rising = elevation(low) < elevation(high)
        a, b = np.where(rising, low, a), np.where(rising, b, high)
    top = (a + b) / 2
    maximum = elevation(top)
    azimuth = [difference.at(time_at(x)).altaz()[1].degrees for x in (aos, top, los)]
    window = (END - START) / 1000
    return [{"aos": ms(aos[k]), "tca": ms(top[k]), "los": ms(los[k]), "max_el": float(maximum[k]),
             "aos_az": float(azimuth[0][k]), "tca_az": float(azimuth[1][k]), "los_az": float(azimuth[2][k])}
            for k in range(len(aos)) if los[k] >= 0 and aos[k] <= window]


def main(ephemeris, fossa):
    eph = load_file(ephemeris)
    earth = eph["earth"]
    total = (END - START) / 1000
    seconds = np.arange(-PAD, total + PAD, STEP)
    grid = [(part, time_at(part)) for part in np.array_split(seconds, 12)]
    instants = np.linspace(137.0, total - 211.0, 25)
    shades = np.arange(0.0, 86_400.0, 120.0)
    out = {"start": START, "end": END, "stations": STATIONS, "satellites": [], "bodies": []}
    topos = [wgs84.latlon(lat, lon, elevation_m=alt) for _, lat, lon, alt in STATIONS]
    for name, one, two in satellites(fossa):
        sat = EarthSatellite(one, two, name, ts)
        entry = {"tle": [name, one, two], "passes": [], "looks": [],
                 "sunlit": [[ms(s), bool(v)] for s, v in zip(shades, sat.at(time_at(shades)).is_sunlit(eph))]}
        for topo in topos:
            entry["passes"].append(passes(sat, topo, grid))
            position = (sat - topo).at(time_at(instants))
            el, az, distance, _, _, rate = position.frame_latlon_and_rates(topo)
            entry["looks"].append([[ms(s), float(z), float(e), float(d), float(r)]
                                   for s, z, e, d, r in zip(instants, az.degrees, el.degrees, distance.km, rate.km_per_s)])
        out["satellites"].append(entry)
        print(name, [len(p) for p in entry["passes"]], file=sys.stderr)
    days = np.linspace(0.0, 400 * 86_400.0, 60)
    for (name, *_), topo in zip(STATIONS, topos):
        for body in ("sun", "moon"):
            el, az, _ = (earth + topo).at(time_at(days)).observe(eph[body]).apparent().altaz()
            out["bodies"].append({"station": name, "body": body,
                                  "looks": [[ms(s), float(z), float(e)] for s, z, e in zip(days, az.degrees, el.degrees)]})
    assert math.isclose(time_at(0.0).ut1_calendar()[5], 0, abs_tol=0.01)
    json.dump(out, sys.stdout, separators=(",", ":"))


if __name__ == "__main__":
    main(*sys.argv[1:3])
