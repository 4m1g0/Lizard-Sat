import json
import time
from pathlib import Path

import numpy as np
import pytest

from websat import passes
from websat.elements import design, parse
from websat.orbit import Satellite, Station

DATA = Path(__file__).parent / "data"
REFERENCE = json.loads((DATA / "reference.json").read_text())
STATIONS = [Station(*s) for s in REFERENCE["stations"]]
NAMES = [s["tle"][0] for s in REFERENCE["satellites"]]
START, END = REFERENCE["start"], REFERENCE["end"]
MADRID = STATIONS[0]
HOUR = 3_600_000


def satellite(name):
    entry = REFERENCE["satellites"][NAMES.index(name)]
    return Satellite(parse("\n".join(entry["tle"])).elements[0])


def azimuth_gap(a, b, el):
    return abs((a - b + 180) % 360 - 180) * np.cos(np.radians(el))


@pytest.mark.parametrize("name", NAMES)
def test_reference(name):
    sat = satellite(name)
    for station, expected in zip(STATIONS, REFERENCE["satellites"][NAMES.index(name)]["passes"]):
        found = passes.predict(sat, station, START, END)
        if expected and expected[0].get("continuous"):
            assert len(found) == 1 and found[0].continuous and (found[0].aos, found[0].los) == (START, END)
            continue
        assert len(found) == len(expected)
        for p, q in zip(found, expected):
            assert not p.continuous
            assert p.aos == pytest.approx(q["aos"], abs=1000) and p.los == pytest.approx(q["los"], abs=1000)
            assert p.max_el == pytest.approx(q["max_el"], abs=0.05)
            assert azimuth_gap(p.aos_az, q["aos_az"], 0) < 0.03 and azimuth_gap(p.los_az, q["los_az"], 0) < 0.03
            assert azimuth_gap(p.tca_az, q["tca_az"], q["max_el"]) < 0.03


@pytest.mark.parametrize("name, mask", [("ISS-LIKE", 0), ("ISS-LIKE", 60), ("POLAR 1200", 45), ("MOLNIYA", 10), ("GTO", 0), ("GPS", 30)])
def test_nothing_is_missed(name, mask):
    """Against the elevation sampled every second, also for masks that leave only very short passes."""
    sat = satellite(name)
    t = np.arange(START, END, 1000.0)
    over = sat.look(MADRID, t).el >= mask
    rises, sets = t[1:][over[1:] & ~over[:-1]], t[1:][~over[1:] & over[:-1]]
    found = passes.predict(sat, MADRID, START, END, mask)
    np.testing.assert_allclose([p.aos for p in found if p.aos > START], rises, atol=1000)
    np.testing.assert_allclose([p.los for p in found if p.los < END], sets, atol=1000)
    for p in found:
        assert sat.look(MADRID, p.aos).el >= mask and sat.look(MADRID, p.aos - 20).el < mask
        assert p.aos <= p.tca <= p.los and p.max_el >= sat.look(MADRID, np.linspace(p.aos, p.los, 500)).el.max() - 1e-6


def test_very_short_pass():
    sat = satellite("ISS-LIKE")
    best = max(passes.predict(sat, MADRID, START, END), key=lambda p: p.max_el)
    short = passes.predict(sat, MADRID, START, END, mask=best.max_el - 0.01)
    assert len(short) == 1 and short[0].los - short[0].aos < 10_000 and short[0].tca == pytest.approx(best.tca, abs=100)


def test_pass_in_progress_is_whole_and_past_windows():
    sat = satellite("GPS")
    p = passes.predict(sat, MADRID, START, END)[1]
    for window in ((p.tca, p.tca + 1), (p.los - 1, p.los + HOUR), (p.aos - HOUR, p.aos + 1)):
        same = passes.predict(sat, MADRID, *window)
        assert len(same) == 1 and same[0].aos == pytest.approx(p.aos, abs=20) and same[0].los == pytest.approx(p.los, abs=20)
    assert passes.predict(sat, MADRID, START - 30 * 24 * HOUR, START - 28 * 24 * HOUR)
    assert passes.predict(sat, MADRID, END, START) == []


def test_min_max_el_continuous_and_decay():
    sat = satellite("ISS-LIKE")
    all_passes = passes.predict(sat, MADRID, START, END)
    high = passes.predict(sat, MADRID, START, END, min_max_el=30)
    assert high == [p for p in all_passes if p.max_el >= 30] and 0 < len(high) < len(all_passes)
    geo = passes.predict(satellite("GEOSTATIONARY"), MADRID, START, START + HOUR)
    assert len(geo) == 1 and geo[0].continuous
    low = Satellite(design("LOW", 1, START, 150, inclination=50, bstar=0.005))
    decaying = passes.predict(low, MADRID, START, START + 30 * 24 * HOUR)
    assert all(np.isfinite([p.aos, p.los, p.max_el, p.aos_az, p.los_az]).all() for p in decaying)
    assert not passes.predict(low, MADRID, START + 60 * 24 * HOUR, START + 62 * 24 * HOUR)


def test_fields_visibility_and_track():
    sat = satellite("ISS-LIKE")
    found = passes.predict(sat, MADRID, START, END)
    for p in found:
        t = np.arange(p.aos, p.los, 2000.0)
        sun = passes.body_look(MADRID, "sun", t).el
        assert p.visible == bool((sat.sunlit(t) & (sun < -6)).any())
        assert p.orbit == sat.orbit_number(p.tca) and p.age_days == abs(p.tca - sat.elements.epoch_ms) / 86_400_000
        assert p.key == f"{p.id}/{int(p.tca // 60000)}" and isinstance(p.aos, float)
    points = passes.track(sat, MADRID, found[0])
    assert [points[0]["t"], points[-1]["t"]] == [found[0].aos, found[0].los] and found[0].tca in [p["t"] for p in points]
    assert set(points[0]) == {"t", "az", "el", "range", "rate", "sunlit"}
    json.dumps(points, allow_nan=False)


def test_mutual_and_eclipses_and_conflicts():
    sat = satellite("POLAR 1200")
    both = passes.mutual(sat, MADRID, STATIONS[1], START, END)
    assert both
    for a, b in both:
        t = np.linspace(a + 20, b - 20, 20)
        assert (sat.look(MADRID, t).el > -0.01).all() and (sat.look(STATIONS[1], t).el > -0.01).all()
    dark = passes.eclipses(sat, START, START + 24 * HOUR)
    t = np.arange(START, START + 24 * HOUR, 1000.0)
    inside = np.zeros(len(t), bool)
    for a, b in dark:
        inside |= (t >= a) & (t <= b)
    assert np.count_nonzero(inside != ~sat.sunlit(t)) <= 2 * len(dark)
    every = passes.predict(sat, MADRID, START, END) + passes.predict(satellite("ISS-LIKE"), MADRID, START, END)
    pairs = passes.conflicts(every)
    expected = sum(a.aos < b.los and b.aos < a.los for i, a in enumerate(every) for b in every[i + 1:])
    assert len(pairs) == expected > 0


def test_speed():
    sats = [satellite("ISS-LIKE") for _ in range(100)]
    began = time.perf_counter()
    for sat in sats:
        passes.predict(sat, MADRID, START, START + 48 * HOUR)
    assert time.perf_counter() - began < 4
