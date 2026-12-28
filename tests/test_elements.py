import dataclasses
import json
import math
import time
from pathlib import Path

import numpy as np
import pytest
from sgp4.api import Satrec

from websat.elements import design, parse, to_omm, to_tle
from websat.orbit import Elements, Satellite

DATA = Path(__file__).parent / "data"
TLE = (DATA / "fossa.tle").read_text()
ONE, TWO = TLE.splitlines()[1:3]
EPOCH = 1798070400000.0


def fixture(kind):
    return parse((DATA / f"fossa.{kind}").read_text())


def test_formats_agree():
    tle = fixture("tle")
    assert tle.format == "tle" and len(tle.elements) == 9 and not tle.errors
    for kind in ("json", "csv", "xml"):
        parsed = fixture(kind)
        assert parsed.format == kind and not parsed.errors and len(parsed.elements) == 10
        assert parsed.elements == fixture("json").elements
        by_id = {e.id: e for e in parsed.elements}
        assert 101140 in by_id
        for e in tle.elements:                  # OMM has more digits than a TLE can hold
            other = by_id[e.id]
            assert (other.name, other.intl_des, other.rev_at_epoch) == (e.name, e.intl_des, e.rev_at_epoch)
            assert other.epoch_ms == pytest.approx(e.epoch_ms, abs=0.5)
            assert other.eccentricity == pytest.approx(e.eccentricity, abs=1e-6) and other.bstar == pytest.approx(e.bstar, rel=1e-4)


def test_tle_round_trip_is_exact():
    text = "\n".join(to_tle(e) for e in parse(TLE).elements)
    assert text == "\n".join(TLE.splitlines())


@pytest.mark.parametrize("zero", [" 00000-0", " 00000+0"])
def test_zero_exponents_and_negative_fields_round_trip(zero):
    body = ONE[:33] + "-.00000123 " + zero + " -11606-4" + ONE[61:68]
    line = body + str(sum(int(c) if c.isdigit() else c == "-" for c in body) % 10)
    e = parse(f"{line}\n{TWO}").elements[0]
    assert e.mean_motion_dot == -1.23e-6 and e.bstar == -1.1606e-5
    assert to_tle(e).split("\n")[1:] == [line, TWO]


def test_epoch_to_the_microsecond_and_sgp4_agrees():
    e = parse(TLE).elements[0]
    theirs = Satrec.twoline2rv(ONE, TWO)
    assert e.epoch_ms == pytest.approx((theirs.jdsatepoch - 2440587.5 + theirs.jdsatepochF) * 86_400_000, abs=0.01)
    r = theirs.sgp4(theirs.jdsatepoch, theirs.jdsatepochF + 1)[1]
    assert Satellite(e).teme(e.epoch_ms + 86_400_000)[0] == pytest.approx(r, abs=1e-4)
    assert to_omm(fixture("json").elements[0])["EPOCH"] == "2026-12-24T03:55:56.793792"


def test_omm_round_trip():
    elements = fixture("json").elements
    again = parse(json.dumps([to_omm(e) for e in elements]))
    assert again.elements == elements and not again.errors
    strings = {key: str(value) for key, value in to_omm(elements[0]).items()}
    assert parse(json.dumps(strings)).elements == elements[:1]


def test_tle_variants():
    name = TLE.splitlines()[0]
    for text in (f"{ONE}\n{TWO}", f"0 {name}\r\n{ONE}\r\n{TWO}\r\n", f"\ufeff# comment\n\n{name}\n\n{ONE[:68]}\n{TWO[:68]}\n"):
        parsed = parse(text)
        assert len(parsed.elements) == 1 and not parsed.errors, text
    assert parse(f"{ONE}\n{TWO}").elements[0].name == "62676"
    assert parse(f"0 {name}\n{ONE}\n{TWO}").elements[0].name == name.strip()


def test_alpha5():
    e = dataclasses.replace(parse(TLE).elements[0], id=339_999)
    text = to_tle(e)
    assert text.split("\n")[1][2:7] == "Z9999" and parse(text).elements[0].id == 339_999
    assert parse(to_tle(dataclasses.replace(e, id=100_000))).elements[0].id == 100_000
    assert to_tle(dataclasses.replace(e, id=340_000)) is None


def test_newest_epoch_wins():
    e = parse(TLE).elements[0]
    newer = dataclasses.replace(e, epoch_ms=e.epoch_ms + 86_400_000)
    for pair in ((e, newer), (newer, e)):
        assert parse("\n".join(map(to_tle, pair))).elements[0].epoch_ms == pytest.approx(newer.epoch_ms, abs=0.5)


def test_years():
    e = parse(TLE).elements[0]
    for epoch in (-378_000_000_000.0, 946_684_800_000.0):     # 1958, 2000
        assert parse(to_tle(dataclasses.replace(e, epoch_ms=epoch))).elements[0].epoch_ms == epoch


@pytest.mark.parametrize("text, expected", [
    ("", "empty"), ("<!DOCTYPE html><html><body>Error</body></html>", "web page"), ("No GP data found", "No GP data found"),
    ('{"error": "rate limited"}', "rate limited"), ("[1, 2]", "not an OMM object"), ("[" * 100_000, "Bad JSON"), ("<a><b></a>", "Bad XML"),
    ('<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>', "DOCTYPE"), (f"{ONE}", "without line 2"),
    (f"{TWO}", "without line 1"), (f"{ONE[:-1]}0\n{TWO}", "checksum"), (f"{ONE}\n{TWO[:40]}{TWO[41:]}", "Line 2"),
    ("NORAD_CAT_ID,MEAN_MOTION\n1,abc", "no EPOCH"), ('[{"NORAD_CAT_ID": 1e99, "MEAN_MOTION": 1}]', "NORAD_CAT_ID"),
])
def test_errors(text, expected):
    parsed = parse(text)
    assert not parsed.elements and expected in parsed.errors[0]


def test_bad_entries_do_not_spoil_the_rest():
    good = to_omm(fixture("json").elements[0])
    parsed = parse(json.dumps([good | {"MEAN_MOTION": "nan"}, good | {"EPOCH": "2026-13-01T00:00:00"}, good | {"ECCENTRICITY": 1.5}, good]))
    assert len(parsed.elements) == 1 and len(parsed.errors) == 3 and good["OBJECT_NAME"] in parsed.errors[0]


def test_never_raises():
    samples = [(DATA / f"fossa.{kind}").read_text() for kind in ("tle", "json", "csv", "xml")]
    for text in samples + ["\x00\x01", "NORAD_CAT_ID,\"" + "a" * 200_000, "<?xml version='1.0' encoding='nope'?><a/>"]:
        for cut in range(0, len(text), max(len(text) // 60, 1)):
            parse(text[:cut])
            parse(text[cut:])
            parse(text[:cut] + "9" + text[cut + 3:])


def test_fifteen_thousand():
    base = parse(TLE).elements[0]
    many = [dataclasses.replace(base, id=i) for i in range(1, 15_001)]
    for text in ("\n".join(map(to_tle, many)), json.dumps([to_omm(e) for e in many])):
        began = time.perf_counter()
        assert len(parse(text).elements) == 15_000
        assert time.perf_counter() - began < 3


@pytest.mark.parametrize("height", [350, 550, 800, 1200])
def test_design_sun_synchronous(height):
    e = design("PLAN", 99999, EPOCH, height, ltan_hours=10.5)
    sat = Satellite(e)
    assert math.degrees(sat._satrec.nodedot) * 1440 == pytest.approx(360 / 365.2422, rel=0.005)
    assert (sat._satrec.a - 1) * 6378.135 == pytest.approx(height, abs=0.01)     # the axis that SGP4 recovers
    assert e.raan == pytest.approx((272.6 - 22.5) % 360, abs=1)            # mean sun near the December solstice
    lat, lon, _ = sat.ground(EPOCH + 86_400_000 * 0.5)
    assert abs(lat) <= 90 and parse(to_tle(e)).elements[0].inclination == pytest.approx(e.inclination, abs=1e-4)


def test_design_local_time_of_the_node():
    sat = Satellite(design("PLAN", 1, EPOCH, 550, ltan_hours=22.5))
    t = EPOCH + np.arange(0, 7e6, 1000.0)
    lat, lon, _ = sat.ground(t)
    node = np.nonzero((lat[:-1] < 0) & (lat[1:] >= 0))[0][0]
    local = (t[node] % 86_400_000 / 3_600_000 + lon[node] / 15) % 24
    assert local == pytest.approx(22.5, abs=0.05)                          # mean local time: UT plus longitude


def test_design_eccentric_and_refused():
    e = design("GTO", 1, EPOCH, 250, 35_786, inclination=27, raan=10, arg_perigee=180)
    assert isinstance(e, Elements) and e.eccentricity == pytest.approx(0.728, abs=0.001) and e.mean_motion == pytest.approx(2.27, abs=0.03)
    for arguments in ({"perigee_km": -1}, {"perigee_km": 500, "apogee_km": 400}, {"perigee_km": 36_000}):
        with pytest.raises(ValueError):
            design("BAD", 1, EPOCH, **arguments)


def test_a_design_has_the_heights_asked_for():
    from websat.elements import design, heights
    for perigee, apogee in ((525, None), (400, 39000), (35786, None)):
        e = design("X", 90000, 1.79e12, perigee, apogee, 63.4)
        assert heights(e) == pytest.approx((perigee, apogee or perigee), abs=0.01)
