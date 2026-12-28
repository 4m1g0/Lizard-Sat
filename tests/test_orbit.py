import json
from pathlib import Path

import numpy as np
import pytest

from websat import orbit
from websat.elements import design, parse
from websat.orbit import Satellite, Station

DATA = Path(__file__).parent / "data"
REFERENCE = json.loads((DATA / "reference.json").read_text())          # written by make_reference.py with skyfield
STATIONS = [Station(*s) for s in REFERENCE["stations"]]
NAMES = [s["tle"][0] for s in REFERENCE["satellites"]]
EPOCH = REFERENCE["start"]


def satellite(entry):
    return Satellite(parse("\n".join(entry["tle"])).elements[0])


def separation(az1, el1, az2, el2):
    az1, el1, az2, el2 = map(np.radians, (az1, el1, az2, el2))
    half = np.sin((el1 - el2) / 2) ** 2 + np.cos(el1) * np.cos(el2) * np.sin((az1 - az2) / 2) ** 2
    return np.degrees(2 * np.arcsin(np.sqrt(half)))


@pytest.mark.parametrize("entry", REFERENCE["satellites"], ids=NAMES)
def test_look_angles(entry):
    sat = satellite(entry)
    for station, looks in zip(STATIONS, entry["looks"]):
        t, az, el, distance, rate = np.array(looks).T
        seen = sat.look(station, t)
        assert separation(seen.az, seen.el, az, el).max() < 0.03
        assert np.abs(seen.range - distance).max() < 1
        assert np.abs(seen.rate - rate).max() < 0.01


@pytest.mark.parametrize("entry", REFERENCE["satellites"], ids=NAMES)
def test_sunlit(entry):
    t, lit = zip(*entry["sunlit"])
    assert np.mean(satellite(entry).sunlit(np.array(t)) != np.array(lit)) < 0.005


@pytest.mark.parametrize("ref", REFERENCE["bodies"], ids=lambda b: f"{b['station']}-{b['body']}")
def test_sun_and_moon(ref):
    station = next(s for s in STATIONS if s.name == ref["station"])
    t, az, el = np.array(ref["looks"]).T
    seen = orbit.body_look(station, ref["body"], t)
    assert separation(seen.az, seen.el, az, el).max() < {"sun": 0.02, "moon": 0.3}[ref["body"]]


def test_scalars_and_arrays():
    sat = satellite(REFERENCE["satellites"][0])
    one = sat.look(STATIONS[0], EPOCH)
    many = sat.look(STATIONS[0], np.array([[EPOCH, EPOCH + 1000]] * 3))
    assert isinstance(one.az, float) and many.az.shape == (3, 2) and many.el[0, 0] == one.el
    assert sat.teme(EPOCH)[0].shape == (3,) and sat.teme(np.array([EPOCH]))[1].shape == (1, 3)
    now = sat.now(STATIONS[0], EPOCH)
    json.dumps(now, allow_nan=False)
    assert now["look"]["el"] == pytest.approx(one.el) and now["sunlit"] == sat.sunlit(EPOCH)
    assert sat.now(None, EPOCH)["look"] is None


def test_rate_is_the_derivative_of_the_range():
    sat = satellite(REFERENCE["satellites"][2])
    t = EPOCH + np.arange(0, 6e6, 60_000)
    numeric = (sat.look(STATIONS[0], t + 500).range - sat.look(STATIONS[0], t - 500).range)
    assert np.abs(numeric - sat.look(STATIONS[0], t).rate).max() < 0.01


def test_decayed():
    sat = Satellite(design("LOW", 1, EPOCH, 130, inclination=50, bstar=0.01))
    assert sat.now(None, EPOCH + 30 * 86_400_000) is None
    assert np.isnan(sat.teme(EPOCH + 30 * 86_400_000)[0]).all()
    assert sat.sunlit(EPOCH + 30 * 86_400_000) is False


def test_orbit_number_changes_at_the_ascending_node():
    sat = satellite(REFERENCE["satellites"][0])
    t = EPOCH + np.arange(0, 3 * 86_400_000, 10_000.0)
    lat = sat.ground(t)[0]
    nodes = np.nonzero((lat[:-1] < 0) & (lat[1:] >= 0))[0]
    number = sat.orbit_number(t)
    changes = np.nonzero(np.diff(number))[0]
    assert len(nodes) == len(changes) and np.abs(t[nodes] - t[changes]).max() < 30_000
    assert set(np.diff(number)[changes]) == {1}


def test_frames():
    t = EPOCH + 12_345_678
    r, v = np.array([7000.0, 1000.0, 2000.0]), np.array([1.0, 7.0, 0.5])
    back = orbit.ecef_to_teme(*orbit.teme_to_ecef(r, v, t), t)
    np.testing.assert_allclose(back[0], r)
    np.testing.assert_allclose(back[1], v)
    assert orbit.geodetic(orbit.ecef(-33.5, 151.0, 1234.5)) == pytest.approx((-33.5, 151.0, 1234.5))
    assert orbit.geodetic(np.array([0.0, 0.0, 6357.0]))[0] == pytest.approx(90)
    station = STATIONS[0]
    seen = orbit.look_at(station, orbit.from_look(station, 123.0, 45.0, 800.0))
    assert (seen.az, seen.el, seen.range, seen.rate) == pytest.approx((123, 45, 800, 0))


def test_footprint_locator_compass():
    assert orbit.footprint_radius(400) == pytest.approx(2201, abs=2)
    assert orbit.footprint_radius(400, 90) == pytest.approx(0, abs=1e-6)
    assert orbit.to_locator(40.4168, -3.7038) == "IN80dk"
    lat, lon = orbit.from_locator("IN80dk")
    assert orbit.to_locator(lat, lon) == "IN80dk"
    assert orbit.from_locator("jj00") == (0.5, 1.0)
    for bad in ("", "IN8", "ZZ00", "IN80zz", "1234"):
        with pytest.raises(ValueError):
            orbit.from_locator(bad)
    assert [orbit.compass(a) for a in (0, 11.3, 90, 359, -90)] == ["N", "NNE", "E", "N", "W"]
