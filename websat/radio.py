"""Frequencies."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

import numpy as np

_C = 299_792.458                                # km/s


@dataclass
class Transmitter:
    uid: str
    sat: int
    description: str
    downlink: int | None = None
    downlink_high: int | None = None            # transponders
    uplink: int | None = None
    uplink_high: int | None = None
    mode: str = ""
    uplink_mode: str = ""
    baud: float | None = None
    inverting: bool = False
    alive: bool = True
    manual: bool = False


def downlink(hz, rate):
    """What the receiver must tune."""
    return hz * (1 - rate / _C)


def uplink(hz, rate):
    """What the station must send so that the satellite receives hz."""
    return hz / (1 - rate / _C)


def path_loss(hz, range_km):
    """dB"""
    loss = 20 * np.log10(4 * math.pi * np.asarray(range_km, float) * hz / _C)
    return float(loss) if loss.ndim == 0 else loss


def delay_ms(range_km):
    return range_km / _C * 1000


def _positive(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 < number < math.inf else None


def _transmitter(entry) -> Transmitter | None:
    if not isinstance(entry, dict):
        return None

    def hz(key: str) -> int | None:
        value = _positive(entry.get(key))
        return None if value is None else int(value)

    sat = _positive(entry.get("norad_cat_id"))
    down, up = hz("downlink_low"), hz("uplink_low")
    if not entry.get("uuid") or sat is None or (down is None and up is None):
        return None
    return Transmitter(
        uid=str(entry["uuid"]), sat=int(sat), description=str(entry.get("description") or ""), downlink=down,
        downlink_high=hz("downlink_high"), uplink=up, uplink_high=hz("uplink_high"), mode=str(entry.get("mode") or ""),
        uplink_mode=str(entry.get("uplink_mode") or ""), baud=_positive(entry.get("baud")), inverting=entry.get("invert") is True,
        alive=entry.get("alive") is not False and entry.get("status") in (None, "active"))


def parse_satnogs(text: str) -> list[Transmitter]:
    """Answer of the transmitters API of SatNOGS DB. Entries without satellite or frequencies are skipped."""
    try:
        root = json.loads(text.removeprefix("\ufeff"))
    except (ValueError, RecursionError):
        return []
    return [t for t in map(_transmitter, root if isinstance(root, list) else []) if t]
