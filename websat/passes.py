"""Passes over a station."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

import numpy as np

from .orbit import DAY_MS, Satellite, Station, body_look, look_at, shadow_depth, teme_to_ecef

_LIMIT_MS = 2 * DAY_MS                          # how far outside the window the ends of a pass are looked for


@dataclass
class Pass:
    id: int
    name: str
    aos: float
    tca: float
    los: float
    max_el: float
    aos_az: float
    tca_az: float
    los_az: float
    orbit: int
    age_days: float                             # |TCA - epoch|
    visible: bool                               # to the naked eye at some moment: sunlit, and the sun under -6 degrees at the station
    continuous: bool = False                    # never sets in the window

    @property
    def key(self) -> str: return f"{self.id}/{int(self.tca // 60000)}"


def _step(sat: Satellite) -> float:
    """Coarse step: a fraction of the period, shorter for eccentric orbits, which move much faster at perigee."""
    e = sat.elements
    perigee = (1 - e.eccentricity) ** 1.5 / math.sqrt(1 + e.eccentricity)
    return min(max(DAY_MS / e.mean_motion / 80 * perigee, 15_000), 600_000)


def _grid(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """(len(a), 9): evenly spaced times from each a to its b."""
    return a[:, None] + (b - a)[:, None] * np.linspace(0, 1, 9)


def _extrema(f: Callable, a: np.ndarray, b: np.ndarray, sign: np.ndarray) -> np.ndarray:
    """Times of the maximum (sign 1) or minimum (-1) of f inside each interval, all at once."""
    rows = np.arange(len(a))
    while True:
        x = _grid(a, b)
        best = np.argmax(f(x) * sign[:, None], axis=1)
        if np.max(b - a) <= 40:                 # the spacing is then 5 ms
            return x[rows, best]
        a, b = x[rows, np.maximum(best - 1, 0)], x[rows, np.minimum(best + 1, 8)]


def _crossings(f: Callable, level: float, below: np.ndarray, above: np.ndarray) -> np.ndarray:
    """Where f reaches level between times under it and times over it (either order); the side that is over."""
    rows = np.arange(len(below))
    while np.max(np.abs(above - below)) > 8:
        x = _grid(below, above)
        inside = f(x[:, 1:-1]) >= level
        first = np.where(inside.any(axis=1), inside.argmax(axis=1) + 1, 8)
        below, above = x[rows, first - 1], x[rows, first]
    return above


def _with_extrema(f: Callable, level: float, t: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The samples plus the maxima, and the minima that could go under level: between two points f is then monotonic where it matters."""
    a, b, c = y[:-2], y[1:-1], y[2:]
    peak = (b > a) & (b >= c)
    at = np.nonzero(peak | ((b < a) & (b <= c) & (b >= level)))[0]
    if not len(at):
        return t, y
    x = _extrema(f, t[at], t[at + 2], np.where(peak[at], 1.0, -1.0))
    t, keep = np.unique(np.concatenate((t, x)), return_index=True)
    return t, np.concatenate((y, f(x)))[keep]


def _runs(f: Callable, level: float, t: np.ndarray, y: np.ndarray):
    """(first, last) indices of each stretch of samples at or over level, and the times where it begins and ends (NaN: beyond the samples)."""
    over = np.concatenate(([False], y >= level, [False]))
    change = np.diff(over.astype(np.int8))
    first, last = np.nonzero(change == 1)[0], np.nonzero(change == -1)[0] - 1
    begin, end = np.full(len(first), np.nan), np.full(len(first), np.nan)
    rising, setting = first > 0, last < len(t) - 1
    if rising.any():
        begin[rising] = _crossings(f, level, t[first[rising] - 1], t[first[rising]])
    if setting.any():
        end[setting] = _crossings(f, level, t[last[setting] + 1], t[last[setting]])
    return first, last, begin, end


def _sample(f: Callable, level: float, start: float, end: float, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Samples of f over the window, extended until both ends are under level (or too far)."""
    t = np.arange(start - 2 * step, end + 3 * step, step, dtype=float)
    y = f(t)
    while y[0] >= level and start - t[0] < _LIMIT_MS:
        more = t[0] - step * np.arange(100, 0, -1)
        t, y = np.concatenate((more, t)), np.concatenate((f(more), y))
    while y[-1] >= level and t[-1] - end < _LIMIT_MS:
        more = t[-1] + step * np.arange(1, 101)
        t, y = np.concatenate((t, more)), np.concatenate((y, f(more)))
    return t, y


def _elevation(sat: Satellite, station: Station) -> Callable:
    def elevation(t):
        el = np.asarray(sat.look(station, t).el)
        return np.where(np.isfinite(el), el, -90.0)       # a decayed satellite is simply not there
    return elevation


def predict(sat: Satellite, station: Station, start: float, end: float, mask: float = 0.0, min_max_el: float = 0.0) -> list[Pass]:
    """Passes with some part in the window, whole even if they began before it. Any window, also past."""
    if not end >= start:
        return []
    f = _elevation(sat, station)
    t, y = _with_extrema(f, mask, *_sample(f, mask, start, end, _step(sat)))
    found = []                                  # aos, tca, los, max_el, continuous
    for i, j, aos, los in zip(*_runs(f, mask, t, y)):
        rose, set_ = not np.isnan(aos), not np.isnan(los)
        a, b = float(aos) if rose else start, float(los) if set_ else end
        if a > end or b < start or a > b:
            continue
        times, values = t[i:j + 1], y[i:j + 1]
        if not (rose and set_):                 # cut at the window: the highest point has to be inside it
            inside = (times >= a) & (times <= b)
            times = np.concatenate((times[inside], (a, b)))
            values = np.concatenate((values[inside], f(np.array((a, b)))))
        top = int(np.argmax(values))
        if values[top] >= max(min_max_el, mask):
            found.append((a, float(times[top]), b, float(values[top]), not rose and not set_))
    if not found:
        return []

    instants = np.array([p[:3] for p in found])
    az = sat.look(station, instants).az
    az = np.where(np.isfinite(az), az, az[:, 1:2])        # an end can fall where the model gives no state
    tca = instants[:, 1]
    orbit = sat.orbit_number(tca)
    return [Pass(sat.id, sat.name, a, mid, b, high, float(az[k, 0]), float(az[k, 1]), float(az[k, 2]), int(orbit[k]),
                 abs(mid - sat.elements.epoch_ms) / DAY_MS, visible, continuous)
            for k, ((a, mid, b, high, continuous), visible) in enumerate(zip(found, _visible(sat, station, instants[:, 0], instants[:, 2])))]


def _visible(sat: Satellite, station: Station, aos: np.ndarray, los: np.ndarray) -> list[bool]:
    samples = [np.append(np.arange(a, b, min(max((b - a) / 100, 10_000), 600_000)), b) for a, b in zip(aos, los)]
    t = np.concatenate(samples)
    seen = np.asarray(body_look(station, "sun", t).el) < -6
    if seen.any():                              # the satellite is only needed while the sky is dark
        seen[seen] = shadow_depth(sat.teme(t[seen])[0], t[seen]) < 0
    return [bool(part.any()) for part in np.split(seen, np.cumsum([len(s) for s in samples])[:-1])]


def track(sat: Satellite, station: Station, p: Pass, step_ms: float = 10_000) -> list[dict]:
    """[{t, az, el, range, rate, sunlit}] with AOS, TCA and LOS included"""
    if not step_ms > 0:
        raise ValueError("the step must be positive")
    t = np.unique(np.concatenate((np.arange(p.aos, p.los, step_ms), (p.tca, p.los))))
    r, v = sat.teme(t)
    look = look_at(station, *teme_to_ecef(r, v, t))
    lit = shadow_depth(r, t) < 0
    columns = (t, look.az, look.el, look.range, look.rate, lit)
    return [dict(zip(("t", "az", "el", "range", "rate", "sunlit"), row)) for row in zip(*(c.tolist() for c in columns)) if math.isfinite(row[2])]


def mutual(sat: Satellite, a: Station, b: Station, start: float, end: float, mask: float = 0.0) -> list[tuple[float, float]]:
    first = predict(sat, a, start, end, mask)
    second = predict(sat, b, start, end, mask)
    both = ((max(p.aos, q.aos, start), min(p.los, q.los, end)) for p in first for q in second)
    return sorted((x, y) for x, y in both if x < y)


def eclipses(sat: Satellite, start: float, end: float) -> list[tuple[float, float]]:
    """Intervals in shadow."""
    if not end > start:
        return []

    def depth(t):
        d = shadow_depth(sat.teme(t)[0], t)
        return np.where(np.isfinite(d), d, -1.0)

    step = _step(sat)
    t = np.arange(start - 2 * step, end + 3 * step, step, dtype=float)
    t, y = _with_extrema(depth, 0.0, t, depth(t))
    result = []
    for _, _, begin, finish in zip(*_runs(depth, 0.0, t, y)):
        a = start if np.isnan(begin) else max(float(begin), start)
        b = end if np.isnan(finish) else min(float(finish), end)
        if a < b:
            result.append((a, b))
    return result


def conflicts(passes: list[Pass]) -> list[tuple[Pass, Pass]]:
    """Pairs that overlap: one antenna cannot follow both."""
    ordered = sorted(passes, key=lambda p: p.aos)
    result = []
    for i, p in enumerate(ordered):
        for q in ordered[i + 1:]:
            if q.aos >= p.los:
                break
            result.append((p, q))
    return result
