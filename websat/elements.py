"""Reading and writing of elements: TLE and OMM (JSON, CSV, XML)."""
from __future__ import annotations

import csv
import io
import json
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date

from .orbit import Elements

_DAY_US = 86_400_000_000
_TLE_UNIT_US = 864                              # the 8th decimal of a day in a TLE epoch
_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()
_ALPHA5 = "ABCDEFGHJKLMNPQRSTUVWXYZ"            # A is 10; no I and no O
_EPOCH = re.compile(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d(?:\.\d+)?)(?:Z|\+00:00)?")
_INTL_DES = re.compile(r"(\d{4})-(\d{3}[A-Z]{0,3})")
_TLE_INTL_DES = re.compile(r"(\d\d)(\d{3}[A-Z]{0,3})")
_COMMENTS = ("#", "//", ";")
# WGS-72, as SGP4
_MU = 398600.8
_EARTH_RADIUS = 6378.135
_J2 = 0.001082616
_SUN_RATE = math.radians(360 / 365.2422) / 86400      # rad/s of the mean sun


@dataclass
class Parsed:
    elements: list[Elements] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    format: str = ""                            # tle, json, csv, xml or ""


class _Found:
    def __init__(self) -> None:
        self.by_id: dict[int, Elements] = {}
        self.errors: list[str] = []

    def add(self, e: Elements) -> None:
        old = self.by_id.get(e.id)
        if old is None or e.epoch_ms > old.epoch_ms:
            self.by_id[e.id] = e

    def add_omm(self, fields: dict, where: str) -> None:
        try:
            self.add(_from_omm(fields))
        except (ValueError, OverflowError, RecursionError) as error:
            name = str(fields.get("OBJECT_NAME") or "").strip()
            self.errors.append(f"{where}{f' ({name})' if name else ''}: {error}")


def parse(text: str) -> Parsed:
    """Detects the format. Never raises."""
    clean = text.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    found = _Found()
    start = clean[:1000].lower()
    first = next((s for line in io.StringIO(clean) if (s := line.strip()) and not s.startswith(_COMMENTS)), "")
    web_page = "<!doctype html" in start or "<html" in start
    if web_page:
        kind = ""
    elif clean.startswith("<"):
        kind = "xml"
        _parse_xml(clean, found)
    elif clean.startswith(("[", "{")):
        kind = "json"
        _parse_json(clean, found)
    elif "," in first and ("NORAD_CAT_ID" in first or "MEAN_MOTION" in first):
        kind = "csv"
        _parse_csv(clean, found)
    else:
        _parse_tle(clean, found)
        kind = "tle" if found.by_id or found.errors else ""
    if not found.by_id and not found.errors:
        quote = " ".join(clean[:120].split()) + ("..." if len(clean) > 120 else "")
        if not clean:
            found.errors.append("The text is empty")
        elif web_page:
            found.errors.append(f"This is a web page, not a list of satellites: {quote}")
        else:
            found.errors.append(f"No satellites found: {quote}")
    return Parsed(list(found.by_id.values()), found.errors, kind)


def _checked(e: Elements) -> Elements:
    if not e.mean_motion > 0:
        raise ValueError(f"mean motion {e.mean_motion} is not positive")
    if not 0 <= e.eccentricity < 1:
        raise ValueError(f"eccentricity {e.eccentricity} is not an orbit around the Earth")
    return e


# ---- TLE

def _is_tle_line(line: str, number: str) -> bool:
    # Longer than any name line, so that names such as "1 WORLDVIEW" are not taken for elements.
    return len(line) > 50 and line[0] == number and line[1] == " "


def _parse_tle(text: str, found: _Found) -> None:
    name = ""
    first: tuple[int, str] | None = None

    def drop_first() -> None:
        nonlocal name, first
        if first is not None:
            found.errors.append(f"Line {first[0]}: TLE line 1 without line 2")
            name, first = "", None

    for number, raw in enumerate(text.split("\n"), 1):
        line = raw.strip()
        if not line or line.startswith(_COMMENTS):
            continue
        if _is_tle_line(line, "1"):
            drop_first()
            first = number, line
        elif _is_tle_line(line, "2"):
            if first is None:
                found.errors.append(f"Line {number}: TLE line 2 without line 1")
            else:
                try:
                    found.add(_from_tle(name, first[1], line, first[0], number))
                except (ValueError, OverflowError) as error:
                    found.errors.append(f"{error}{f' ({name})' if name else ''}")
            name, first = "", None
        else:
            drop_first()
            name = line.removeprefix("0 ").strip()
    drop_first()


def _checksum(line: str) -> int:
    body = line[:68]
    return (sum(body.count(d) * int(d) for d in "123456789") + body.count("-")) % 10


def _check_line(line: str, number: int, blanks: tuple[int, ...], dots: tuple[int, ...]) -> None:
    if len(line) < 68:
        raise ValueError(f"Line {number}: TLE line too short ({len(line)} characters)")
    if len(line) > 68 and line[68] != " " and line[68] != str(_checksum(line)):
        raise ValueError(f"Line {number}: wrong checksum {line[68]}, expected {_checksum(line)}")
    if any(line[i] != " " for i in blanks) or any(line[i] != "." for i in dots):
        raise ValueError(f"Line {number}: TLE columns out of place")


def _catalog_number(text: str, line: int) -> int:
    s = text.strip()
    letter = _ALPHA5.find(s[0]) if len(s) == 5 else -1
    digits = s[1:] if letter >= 0 else s
    if not (digits.isascii() and digits.isdigit()):
        raise ValueError(f"Line {line}: bad catalogue number '{s}'")
    return (letter + 10) * 10_000 + int(digits) if letter >= 0 else int(digits)


def _number(text: str, line: int) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise ValueError(f"Line {line}: bad number '{text.strip()}'")
    return value


def _implied(text: str, line: int) -> float:
    """A field with implied decimal point: " 43986-4" is 0.43986e-4."""
    if not text.strip():
        return 0.0
    mantissa, exponent = text[1:6].strip(), text[6:].strip()
    if not (mantissa.isdigit() and exponent.lstrip("+-").isdigit()):
        raise ValueError(f"Line {line}: bad number '{text}'")
    value = float(f"0.{mantissa}e{int(exponent)}")
    # Some writers put "00000-0" for zero and others "00000+0": the sign of the zero remembers which.
    if value == 0:
        return -0.0 if exponent.startswith("-") else 0.0
    return -value if text[0] == "-" else value


def _from_tle(name: str, one: str, two: str, n1: int, n2: int) -> Elements:
    _check_line(one, n1, (1, 8, 17, 32, 43, 52, 61, 63), (23,))
    _check_line(two, n2, (1, 7, 16, 25, 33, 42, 51), (11, 20, 37, 46, 54))
    sat = _catalog_number(one[2:7], n1)
    if _catalog_number(two[2:7], n2) != sat:
        raise ValueError(f"Line {n2}: lines 1 and 2 are of different satellites")
    yy, day, fraction = one[18:20].strip(), one[20:23].strip(), one[24:32].strip()
    if not (yy.isdigit() and day.isdigit() and 1 <= int(day) <= 366 and fraction.isdigit()):
        raise ValueError(f"Line {n1}: bad epoch")
    year = int(yy) + (2000 if int(yy) < 57 else 1900)
    days = date(year, 1, 1).toordinal() - _EPOCH_ORDINAL + int(day) - 1
    us = days * _DAY_US + int(fraction.ljust(8, "0")) * _TLE_UNIT_US

    des = one[9:17].strip()
    if match := _TLE_INTL_DES.fullmatch(des):
        des = f"{int(match[1]) + (2000 if int(match[1]) < 57 else 1900)}-{match[2]}"

    return _checked(Elements(
        name=name or str(sat), id=sat, epoch_ms=us / 1000, intl_des=des,
        inclination=_number(two[8:16], n2), raan=_number(two[17:25], n2), eccentricity=_number("0." + two[26:33].replace(" ", "0"), n2),
        arg_perigee=_number(two[34:42], n2), mean_anomaly=_number(two[43:51], n2), mean_motion=_number(two[52:63], n2),
        bstar=_implied(one[53:61], n1), mean_motion_dot=_number(one[33:43], n1), mean_motion_ddot=_implied(one[44:52], n1),
        element_set=int(_number(one[64:68].strip() or "0", n1)), rev_at_epoch=int(_number(two[63:68].strip() or "0", n2))))


def _exponential(value: float) -> str:
    if value == 0:
        return " 00000-0" if math.copysign(1, value) < 0 else " 00000+0"
    digits, power = f"{abs(value):.4e}".split("e")
    mantissa, exponent = int(digits.replace(".", "")), int(power) + 1
    if exponent > 9:
        mantissa, exponent = 99999, 9
    elif exponent < -9:
        mantissa, exponent = round(abs(value) * 1e14), -9
        if mantissa == 0:
            return " 00000+0"
    return f"{'-' if value < 0 else ' '}{mantissa:05d}{'-' if exponent < 0 else '+'}{abs(exponent)}"


def to_tle(e: Elements) -> str | None:
    """Three lines; None when the number does not fit even as Alpha-5."""
    if not 0 <= e.id <= 339_999:
        return None
    number = f"{e.id:05d}" if e.id < 100_000 else f"{_ALPHA5[e.id // 10_000 - 10]}{e.id % 10_000:04d}"
    units = (round(e.epoch_ms * 1000) + _TLE_UNIT_US // 2) // _TLE_UNIT_US
    days, fraction = divmod(units, _DAY_US // _TLE_UNIT_US)
    day = date.fromordinal(_EPOCH_ORDINAL + days)
    match = _INTL_DES.fullmatch(e.intl_des)
    intl = match[1][2:] + match[2] if match else e.intl_des[:8]
    ndot = min(round(abs(e.mean_motion_dot) * 1e8), 99_999_999)
    one = (f"1 {number}U {intl:<8} {day.year % 100:02d}{day.timetuple().tm_yday:03d}.{fraction:08d} "
           f"{'-' if e.mean_motion_dot < 0 else ' '}.{ndot:08d} {_exponential(e.mean_motion_ddot)} {_exponential(e.bstar)} 0 "
           f"{e.element_set % 10_000:4d}")
    eccentricity = min(max(round(e.eccentricity * 1e7), 0), 9_999_999)
    two = (f"2 {number} {e.inclination:8.4f} {e.raan:8.4f} {eccentricity:07d} {e.arg_perigee:8.4f} {e.mean_anomaly:8.4f} "
           f"{e.mean_motion:11.8f}{e.rev_at_epoch % 100_000:5d}")
    name = "".join(c if c.isprintable() else " " for c in e.name)[:24]
    return f"{name:<24}\n{one}{_checksum(one)}\n{two}{_checksum(two)}"


# ---- OMM

def to_omm(e: Elements) -> dict:
    """With the names of Celestrak, for satellite.js json2satrec."""
    days, us = divmod(round(e.epoch_ms * 1000), _DAY_US)
    seconds, us = divmod(us, 1_000_000)
    day = date.fromordinal(_EPOCH_ORDINAL + days)
    return {
        "OBJECT_NAME": e.name, "OBJECT_ID": e.intl_des,
        "EPOCH": f"{day.isoformat()}T{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}.{us:06d}",
        "MEAN_MOTION": e.mean_motion, "ECCENTRICITY": e.eccentricity, "INCLINATION": e.inclination, "RA_OF_ASC_NODE": e.raan,
        "ARG_OF_PERICENTER": e.arg_perigee, "MEAN_ANOMALY": e.mean_anomaly, "EPHEMERIS_TYPE": 0, "CLASSIFICATION_TYPE": "U",
        "NORAD_CAT_ID": e.id, "ELEMENT_SET_NO": e.element_set, "REV_AT_EPOCH": e.rev_at_epoch, "BSTAR": e.bstar + 0.0,
        "MEAN_MOTION_DOT": e.mean_motion_dot + 0.0, "MEAN_MOTION_DDOT": e.mean_motion_ddot + 0.0,
    }


def _epoch_ms(s: str) -> float:
    match = _EPOCH.fullmatch(s)
    if match:
        year, month, day, hour, minute = (int(g) for g in match.groups()[:5])
        second = float(match[6])
        if hour < 24 and minute < 60 and second < 61:
            try:
                days = date(year, month, day).toordinal() - _EPOCH_ORDINAL
                return (days * _DAY_US + (hour * 3600 + minute * 60) * 1_000_000 + round(second * 1e6)) / 1000
            except ValueError:
                pass
    raise ValueError(f"bad EPOCH '{s}'")


def _from_omm(fields: dict) -> Elements:
    def text(key: str) -> str:
        value = fields.get(key)
        return "" if value is None else str(value).strip()

    def required(key: str) -> float:
        s = text(key)
        if not s:
            raise ValueError(f"no {key}")
        try:
            value = float(s)
        except ValueError:
            value = math.nan
        if not math.isfinite(value):
            raise ValueError(f"bad {key} '{s[:40]}'")
        return value

    def optional(key: str) -> float:
        return required(key) if text(key) else 0.0

    number = text("NORAD_CAT_ID")
    if not (number.isascii() and number.isdigit() and len(number) <= 9):
        raise ValueError("no valid NORAD_CAT_ID")
    sat = int(number)
    if not text("EPOCH"):
        raise ValueError("no EPOCH")
    return _checked(Elements(
        name=text("OBJECT_NAME") or str(sat), id=sat, intl_des=text("OBJECT_ID"), epoch_ms=_epoch_ms(text("EPOCH")),
        mean_motion=required("MEAN_MOTION"), eccentricity=required("ECCENTRICITY"), inclination=required("INCLINATION"),
        raan=required("RA_OF_ASC_NODE"), arg_perigee=required("ARG_OF_PERICENTER"), mean_anomaly=required("MEAN_ANOMALY"),
        bstar=optional("BSTAR"), mean_motion_dot=optional("MEAN_MOTION_DOT"), mean_motion_ddot=optional("MEAN_MOTION_DDOT"),
        element_set=int(optional("ELEMENT_SET_NO")), rev_at_epoch=int(optional("REV_AT_EPOCH"))))


def _parse_json(text: str, found: _Found) -> None:
    try:
        root = json.loads(text)
    except (ValueError, RecursionError) as error:
        found.errors.append(f"Bad JSON: {str(error)[:200]}")
        return
    for i, entry in enumerate(root if isinstance(root, list) else [root], 1):
        if isinstance(entry, dict) and ("NORAD_CAT_ID" in entry or "MEAN_MOTION" in entry):
            found.add_omm(entry, f"Entry {i}")
        elif isinstance(root, list):            # a lone object without elements is an error message of a server, which gets quoted
            found.errors.append(f"Entry {i}: not an OMM object")


def _parse_csv(text: str, found: _Found) -> None:
    reader = csv.reader(io.StringIO(text))
    header: list[str] | None = None
    try:
        for row in reader:
            row = [cell.strip() for cell in row]
            if not any(row) or row[0].startswith(_COMMENTS):
                continue
            if header is None:
                header = row
            elif len(row) != len(header):
                found.errors.append(f"Line {reader.line_num}: {len(row)} fields instead of {len(header)}")
            else:
                found.add_omm(dict(zip(header, row)), f"Line {reader.line_num}")
    except csv.Error as error:
        found.errors.append(f"Line {reader.line_num}: {error}")


def _parse_xml(text: str, found: _Found) -> None:
    # Entities can only be declared in a DOCTYPE, which no OMM has.
    if "<!DOCTYPE" in text:
        found.errors.append("XML with a DOCTYPE is not accepted")
        return
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, LookupError) as error:
        found.errors.append(f"Bad XML: {str(error)[:200]}")
        return
    segments = (node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "segment")
    for i, segment in enumerate(segments, 1):
        fields = {node.tag.rsplit("}", 1)[-1]: node.text.strip() for node in segment.iter() if node.text and node.text.strip()}
        found.add_omm(fields, f"Entry {i}")


# ---- planned orbits

def _kozai(n: float, e: float, inclination: float) -> float:
    """The mean motion of a TLE (Kozai) from the Brouwer one that SGP4 recovers from it, both in rad/s."""
    xke = math.sqrt(_MU / _EARTH_RADIUS**3)
    omeosq = 1 - e * e
    d1 = 0.75 * _J2 * (3 * math.cos(inclination) ** 2 - 1) / (math.sqrt(omeosq) * omeosq)
    kozai = n
    for _ in range(10):
        ak = (xke / kozai) ** (2 / 3)
        delta = d1 / ak**2
        adel = ak * (1 - delta * delta - delta * (1 / 3 + 134 * delta * delta / 81))
        kozai = n * (1 + d1 / adel**2)
    return kozai


def heights(e: Elements) -> tuple[float, float]:
    """Perigee and apogee over the equatorial radius, km, from the mean motion that SGP4 really uses: up to 3 km from the direct calculation in LEO."""
    given = e.mean_motion * 2 * math.pi / 86400
    n = given
    for _ in range(5):
        n *= given / _kozai(n, e.eccentricity, math.radians(e.inclination))
    a = (_MU / n**2) ** (1 / 3)
    return a * (1 - e.eccentricity) - _EARTH_RADIUS, a * (1 + e.eccentricity) - _EARTH_RADIUS


def design(name: str, id: int, epoch_ms: float, perigee_km: float, apogee_km: float | None = None, inclination: float | None = None,
           raan: float | None = None, ltan_hours: float | None = None, arg_perigee: float = 0.0, mean_anomaly: float = 0.0,
           bstar: float = 0.0) -> Elements:
    """Elements of a planned orbit. Without inclination: sun-synchronous for that height.
    ltan_hours gives the RAAN by the local time of the ascending node."""
    apogee_km = perigee_km if apogee_km is None else apogee_km
    if not 0 < perigee_km <= apogee_km < math.inf:
        raise ValueError("heights must be positive, the perigee not above the apogee")
    a = _EARTH_RADIUS + (perigee_km + apogee_km) / 2
    e = (apogee_km - perigee_km) / (2 * a)
    n = math.sqrt(_MU / a**3)
    if inclination is None:
        cos_i = -_SUN_RATE / (1.5 * _J2 * (_EARTH_RADIUS / (a * (1 - e * e))) ** 2 * n)
        if cos_i < -1:
            raise ValueError("no sun-synchronous orbit at that height")
        inclination = math.degrees(math.acos(cos_i))
    if ltan_hours is not None:
        mean_sun = 280.460 + 0.9856474 * (epoch_ms - 946_728_000_000) / 86_400_000
        raan = (mean_sun + (ltan_hours - 12) * 15) % 360
    mean_motion = _kozai(n, e, math.radians(inclination)) * 86400 / (2 * math.pi)
    return Elements(name, id, epoch_ms, mean_motion, e, inclination, raan or 0.0, arg_perigee, mean_anomaly, bstar)
