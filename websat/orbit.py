"""Orbits and frames. Times are Unix milliseconds (float or numpy array); km, km/s, degrees."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from sgp4.api import WGS72, Satrec

DAY_MS = 86_400_000.0
EARTH_A = 6378.137                              # WGS-84
_EARTH_F = 1 / 298.257223563
_EARTH_E2 = _EARTH_F * (2 - _EARTH_F)
_EARTH_RATE = (876600 * 3600 + 8640184.812866) / (36525 * 86400) * 2 * math.pi / 86400     # rad/s, the derivative of gmst
_AU = 149_597_870.7
_J2000_MS = 946_728_000_000.0
_UNIX_JD = 2440587.5
_SGP4_EPOCH_JD = 2433281.5                      # 1949-12-31, the origin of sgp4init
_POINTS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")


@dataclass(frozen=True)
class Elements:
    """Mean elements, as in a TLE or OMM. The dot and ddot are as written in the TLE (already divided by 2 and 6)."""
    name: str
    id: int                                     # NORAD number, up to 9 digits
    epoch_ms: float
    mean_motion: float                          # revolutions a day
    eccentricity: float
    inclination: float
    raan: float
    arg_perigee: float
    mean_anomaly: float
    bstar: float = 0.0
    mean_motion_dot: float = 0.0
    mean_motion_ddot: float = 0.0
    element_set: int = 0
    rev_at_epoch: int = 0
    intl_des: str = ""                          # 1998-067A


@dataclass(frozen=True)
class Station:
    name: str
    lat: float
    lon: float
    alt_m: float = 0.0


@dataclass
class Look:
    """Each field is a float, or an array if the time was an array. rate is positive when it goes away."""
    az: np.ndarray | float
    el: np.ndarray | float
    range: np.ndarray | float
    rate: np.ndarray | float


def _plain(x):
    return float(x) if np.ndim(x) == 0 else x


class Satellite:
    def __init__(self, elements: Elements) -> None:
        self.elements = e = elements
        per_minute = 2 * math.pi / 1440
        epoch = (_UNIX_JD - _SGP4_EPOCH_JD) + e.epoch_ms / DAY_MS
        self._satrec = Satrec()
        # The number is left out: the library refuses those over 339999 and does not need it.
        self._satrec.sgp4init(WGS72, "i", 0, epoch, e.bstar, e.mean_motion_dot * per_minute / 1440, e.mean_motion_ddot * per_minute / 1440**2,
                              e.eccentricity, math.radians(e.arg_perigee), math.radians(e.inclination), math.radians(e.mean_anomaly),
                              e.mean_motion * per_minute, math.radians(e.raan))

    @property
    def id(self) -> int:
        return self.elements.id

    @property
    def name(self) -> str:
        return self.elements.name

    def teme(self, t):
        """(r, v), arrays (..., 3); NaN where the orbit cannot be computed (decayed)."""
        t = np.asarray(t, float)
        days, rest = np.divmod(t.ravel(), DAY_MS)
        error, r, v = self._satrec.sgp4_array(_UNIX_JD + days, rest / DAY_MS)
        r[error != 0] = np.nan
        v[error != 0] = np.nan
        return r.reshape(t.shape + (3,)), v.reshape(t.shape + (3,))

    def ecef(self, t):
        return teme_to_ecef(*self.teme(t), t)

    def look(self, station: Station, t) -> Look:
        return look_at(station, *self.ecef(t))

    def ground(self, t):
        """(lat, lon, alt_km)"""
        return geodetic(self.ecef(t)[0])

    def sunlit(self, t):
        lit = shadow_depth(self.teme(t)[0], t) < 0
        return bool(lit) if np.ndim(lit) == 0 else lit

    def orbit_number(self, t):
        """Revolution number, counted at the ascending node from that of the elements."""
        e, rec = self.elements, self._satrec
        since = np.asarray(t, float) - e.epoch_ms
        u0 = math.radians(e.arg_perigee + e.mean_anomaly)
        revs = (u0 + (rec.mdot + rec.argpdot) * since / 60_000) / (2 * math.pi) + e.mean_motion_dot * (since / DAY_MS) ** 2
        number = e.rev_at_epoch + np.floor(revs) - math.floor(u0 / (2 * math.pi))
        return int(number) if number.ndim == 0 else number.astype(int)

    def now(self, station: Station | None, t: float) -> dict | None:
        """{t, lat, lon, alt, speed, sunlit, orbit, age_days, ecef:[r,v], teme:[r,v], look:{az,el,range,rate}|None}, plain floats. None if decayed."""
        r, v = self.teme(t)
        if not np.isfinite(r).all():
            return None
        er, ev = teme_to_ecef(r, v, t)
        lat, lon, alt = geodetic(er)
        look = None
        if station is not None:
            seen = look_at(station, er, ev)
            look = {"az": seen.az, "el": seen.el, "range": seen.range, "rate": seen.rate}
        return {"t": float(t), "lat": lat, "lon": lon, "alt": alt, "speed": float(np.linalg.norm(v)), "sunlit": bool(shadow_depth(r, t) < 0),
                "orbit": self.orbit_number(t), "age_days": abs(t - self.elements.epoch_ms) / DAY_MS,
                "ecef": [er.tolist(), ev.tolist()], "teme": [r.tolist(), v.tolist()], "look": look}


def _days_since_j2000(t):
    return (np.asarray(t, float) - _J2000_MS) / DAY_MS


def gmst(t):
    """Greenwich mean sidereal time (IAU 1982), degrees. UT1 is taken as UTC."""
    c = _days_since_j2000(t) / 36525
    seconds = 67310.54841 + (876600 * 3600 + 8640184.812866) * c + 0.093104 * c * c - 6.2e-6 * c**3
    return _plain(np.mod(seconds, 86400.0) / 240)


def _rotate_z(v, angle):
    """Coordinates of v in axes turned by angle (radians) around z."""
    c, s = np.cos(angle), np.sin(angle)
    x, y = v[..., 0], v[..., 1]
    return np.stack(np.broadcast_arrays(c * x + s * y, c * y - s * x, v[..., 2]), axis=-1)


def teme_to_ecef(r, v, t):
    angle = np.radians(gmst(t))
    r = _rotate_z(np.asarray(r, float), angle)
    v = _rotate_z(np.asarray(v, float), angle)
    v[..., 0] += _EARTH_RATE * r[..., 1]
    v[..., 1] -= _EARTH_RATE * r[..., 0]
    return r, v


def ecef_to_teme(r, v, t):
    angle = np.radians(gmst(t))
    r = np.asarray(r, float)
    v = np.array(v, float)
    v[..., 0] -= _EARTH_RATE * r[..., 1]
    v[..., 1] += _EARTH_RATE * r[..., 0]
    return _rotate_z(r, -angle), _rotate_z(v, -angle)


def geodetic(r):
    """ECEF km → (lat, lon, alt_km), WGS-84"""
    r = np.asarray(r, float)
    x, y, z = r[..., 0], r[..., 1], r[..., 2]
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1 - _EARTH_E2))
    for _ in range(6):
        s = np.sin(lat)
        lat = np.arctan2(z + _EARTH_E2 * EARTH_A / np.sqrt(1 - _EARTH_E2 * s * s) * s, p)
    s = np.sin(lat)
    alt = p * np.cos(lat) + z * s - EARTH_A * np.sqrt(1 - _EARTH_E2 * s * s)
    return _plain(np.degrees(lat)), _plain(np.degrees(np.arctan2(y, x))), _plain(alt)


def ecef(lat, lon, alt_km=0.0):
    lat, lon = np.radians(lat), np.radians(lon)
    n = EARTH_A / np.sqrt(1 - _EARTH_E2 * np.sin(lat) ** 2)
    p = (n + alt_km) * np.cos(lat)
    return np.stack(np.broadcast_arrays(p * np.cos(lon), p * np.sin(lon), (n * (1 - _EARTH_E2) + alt_km) * np.sin(lat)), axis=-1)


def look_at(station: Station, r, v=None) -> Look:
    """From ECEF."""
    d = np.asarray(r, float) - ecef(station.lat, station.lon, station.alt_m / 1000)
    lat, lon = math.radians(station.lat), math.radians(station.lon)
    dx, dy, dz = d[..., 0], d[..., 1], d[..., 2]
    outward = math.cos(lon) * dx + math.sin(lon) * dy
    east = math.cos(lon) * dy - math.sin(lon) * dx
    north = math.cos(lat) * dz - math.sin(lat) * outward
    up = math.cos(lat) * outward + math.sin(lat) * dz
    distance = np.linalg.norm(d, axis=-1)
    rate = np.zeros_like(distance) if v is None else np.sum(d * v, axis=-1) / distance
    return Look(_plain(np.mod(np.degrees(np.arctan2(east, north)), 360)), _plain(np.degrees(np.arctan2(up, np.hypot(east, north)))),
                _plain(distance), _plain(rate))


def from_look(station: Station, az, el, range_km):
    """ECEF position of what is seen there."""
    lat, lon = math.radians(station.lat), math.radians(station.lon)
    az, el = np.radians(az), np.radians(el)
    east, north, up = range_km * np.cos(el) * np.sin(az), range_km * np.cos(el) * np.cos(az), range_km * np.sin(el)
    outward = math.cos(lat) * up - math.sin(lat) * north
    d = np.stack(np.broadcast_arrays(math.cos(lon) * outward - math.sin(lon) * east, math.sin(lon) * outward + math.cos(lon) * east,
                                     math.sin(lat) * up + math.cos(lat) * north), axis=-1)
    return ecef(station.lat, station.lon, station.alt_m / 1000) + d


def _from_ecliptic(lon, lat, distance, days):
    """Equatorial coordinates from ecliptic ones of date (degrees)."""
    eps = np.radians(23.439291 - 3.56e-7 * days)
    lon, lat = np.radians(lon), np.radians(lat)
    x, y, z = np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)
    unit = np.stack(np.broadcast_arrays(x, np.cos(eps) * y - np.sin(eps) * z, np.sin(eps) * y + np.cos(eps) * z), axis=-1)
    return unit * np.asarray(distance)[..., None]


def sun(t):
    """TEME, km"""
    n = _days_since_j2000(t)
    g = np.radians(357.528 + 0.9856003 * n)
    lon = 280.460 + 0.9856474 * n + 1.915 * np.sin(g) + 0.020 * np.sin(2 * g)
    distance = (1.00014 - 0.01671 * np.cos(g) - 0.00014 * np.cos(2 * g)) * _AU
    return _from_ecliptic(lon, 0.0, distance, n)


def moon(t):
    """TEME, km. The main terms of the series in Meeus, "Astronomical Algorithms", chapter 47."""
    n = _days_since_j2000(t)
    c = n / 36525
    mean = 218.3164477 + 481267.88123421 * c
    d = np.radians(297.8501921 + 445267.1114034 * c)
    m = np.radians(357.5291092 + 35999.0502909 * c)
    a = np.radians(134.9633964 + 477198.8675055 * c)      # mean anomaly of the moon
    f = np.radians(93.2720950 + 483202.0175233 * c)
    sin, cos = np.sin, np.cos
    lon = (mean + 6.288774 * sin(a) + 1.274027 * sin(2 * d - a) + 0.658314 * sin(2 * d) + 0.213618 * sin(2 * a) - 0.185116 * sin(m)
           - 0.114332 * sin(2 * f) + 0.058793 * sin(2 * d - 2 * a) + 0.057066 * sin(2 * d - m - a) + 0.053322 * sin(2 * d + a)
           + 0.045758 * sin(2 * d - m) - 0.040923 * sin(m - a) - 0.034720 * sin(d) - 0.030383 * sin(m + a))
    lat = (5.128122 * sin(f) + 0.280602 * sin(a + f) + 0.277693 * sin(a - f) + 0.173237 * sin(2 * d - f) + 0.055413 * sin(2 * d - a + f)
           + 0.046271 * sin(2 * d - a - f) + 0.032573 * sin(2 * d + f) + 0.017198 * sin(2 * a + f))
    distance = (385000.56 - 20905.355 * cos(a) - 3699.111 * cos(2 * d - a) - 2955.968 * cos(2 * d) - 569.925 * cos(2 * a) + 48.888 * cos(m)
                - 204.586 * cos(2 * d - m) - 170.733 * cos(2 * d + a) - 152.138 * cos(2 * d - m - a) - 129.620 * cos(m - a)
                + 108.743 * cos(d) + 104.755 * cos(m + a))
    return _from_ecliptic(lon, lat, distance, n)


def body_look(station: Station, body: str, t) -> Look:
    """body: sun or moon"""
    position = {"sun": sun, "moon": moon}[body](t)
    return look_at(station, _rotate_z(position, np.radians(gmst(t))))


def shadow_depth(r, t):
    """Radians by which the centre of the sun is behind the limb of the Earth seen from TEME r: positive is shadow (over half of the penumbra)."""
    r = np.asarray(r, float)
    to_sun = sun(t) - r
    distance = np.linalg.norm(r, axis=-1)
    from_nadir = np.arccos(np.clip(-np.sum(r * to_sun, axis=-1) / (distance * np.linalg.norm(to_sun, axis=-1)), -1, 1))
    return np.arcsin(np.minimum(EARTH_A / distance, 1)) - from_nadir


def footprint_radius(alt_km, min_el=0.0):
    """Radius on the ground, km."""
    el = np.radians(min_el)
    angle = np.arccos(np.clip(EARTH_A * np.cos(el) / (EARTH_A + np.asarray(alt_km, float)), -1, 1)) - el
    return _plain(EARTH_A * np.maximum(angle, 0))


def to_locator(lat, lon) -> str:
    # In units of the subsquare: 5' of longitude, 2.5' of latitude.
    x = min(max(int(math.floor((lon + 180) % 360 * 12)), 0), 4319)
    y = min(max(int(math.floor((lat + 90) * 24)), 0), 4319)
    return f"{chr(65 + x // 240)}{chr(65 + y // 240)}{x // 24 % 10}{y // 24 % 10}{chr(97 + x % 24)}{chr(97 + y % 24)}"


def from_locator(text: str) -> tuple[float, float]:
    """Centre of the square; ValueError if not valid."""
    s = text.strip().upper()
    if len(s) not in (4, 6, 8):
        raise ValueError(f"not a locator: {text!r}")
    lat, lon, height, width = -90.0, -180.0, 180.0, 360.0
    for pair, (first, count) in enumerate((("A", 18), ("0", 10), ("A", 24), ("0", 10))[:len(s) // 2]):
        x, y = ord(s[2 * pair]) - ord(first), ord(s[2 * pair + 1]) - ord(first)
        if not (0 <= x < count and 0 <= y < count):
            raise ValueError(f"not a locator: {text!r}")
        width /= count
        height /= count
        lon += x * width
        lat += y * height
    return lat + height / 2, lon + width / 2


def compass(az) -> str:
    return _POINTS[int(az % 360 / 22.5 + 0.5) % 16]
