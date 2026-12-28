import csv
import io
import re
from pathlib import Path

import pytest

from websat import export, radio
from websat.orbit import Station
from websat.passes import Pass

DATA = Path(__file__).parent / "data"
STATION = Station("Home; 1, \\x", 40.0, -3.7)
PASS = Pass(25544, "=ISS, \"Zarya\" " + "ñ" * 80, 1798070400123.0, 1798070700000.0, 1798071000000.0, 47.6, 210.0, 300.0, 35.0, 100, 0.5, True)


def test_doppler_and_path():
    assert radio.downlink(437e6, 7.0) == pytest.approx(437e6 - 10_204, abs=1)
    assert radio.downlink(radio.uplink(145e6, -5.0), -5.0) == pytest.approx(145e6)
    assert radio.uplink(145e6, 5.0) > 145e6
    assert radio.path_loss(437e6, 1000) == pytest.approx(145.26, abs=0.01)
    assert radio.delay_ms(299.792458) == 1


def test_satnogs():
    found = radio.parse_satnogs((DATA / "satnogs-25544.json").read_text())
    assert len(found) > 10 and {t.sat for t in found} == {25544}
    aprs = next(t for t in found if t.description == "Mode V APRS")
    assert (aprs.downlink, aprs.uplink, aprs.mode, aprs.baud, aprs.alive, aprs.manual) == (145825000, 145825000, "AFSK", 1200, True, False)
    bad = '[1, {}, {"uuid": "a", "downlink_low": 1}, {"uuid": "b", "norad_cat_id": 1}, {"uuid": "c", "norad_cat_id": 1, "uplink_low": 5}]'
    assert [t.uid for t in radio.parse_satnogs(bad)] == ["c"]
    assert radio.parse_satnogs("<html>") == radio.parse_satnogs('{"detail": "x"}') == []


def test_ics():
    text = export.ics([PASS], STATION)
    assert text.startswith("BEGIN:VCALENDAR\r\n") and text.endswith("END:VCALENDAR\r\n") and "\n" not in text.replace("\r\n", "")
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    unfolded = text.replace("\r\n ", "")
    assert "DTSTART:20261224T000000Z\r\nDTEND:20261224T001000Z" in unfolded
    assert "SUMMARY:=ISS\\, \"Zarya\" " in unfolded and "LOCATION:Home\\; 1\\, \\\\x" in unfolded
    assert "TRIGGER:-PT5M" in unfolded and "VALARM" not in export.ics([PASS], STATION, alarm_minutes=0)
    uid = re.search("UID:.*", unfolded)[0]
    assert uid in export.ics([PASS], STATION).replace("\r\n ", "")


def test_csv():
    rows = list(csv.DictReader(io.StringIO(export.csv([PASS], STATION))))
    assert rows[0]["satellite"].startswith("'=ISS, \"Zarya\"") and rows[0]["station"] == STATION.name
    assert rows[0]["aos_utc"] == "2026-12-24T00:00:00Z" and rows[0]["duration_s"] == "599" and rows[0]["visible"] == "true"


def test_track_csv():
    points = [{"t": 1798070400000.0, "az": 10.0, "el": 0.0, "range": 2000.0, "rate": -6.0, "sunlit": True}]
    rows = list(csv.DictReader(io.StringIO(export.track_csv(points, 437e6, 145e6))))
    assert int(rows[0]["rx_hz"]) > 437e6 and int(rows[0]["tx_hz"]) < 145e6
    assert "rx_hz" not in export.track_csv(points)
