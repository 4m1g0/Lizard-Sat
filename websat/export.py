"""Files with passes."""
from __future__ import annotations

import csv as _csv
import io
import time
from datetime import datetime, timezone

from .orbit import Station, compass
from .passes import Pass
from .radio import downlink, uplink


def _utc(ms: float, pattern: str = "%Y-%m-%dT%H:%M:%SZ") -> str:
    return datetime.fromtimestamp(ms // 1000, timezone.utc).strftime(pattern)


def _ics_time(ms: float) -> str:
    return _utc(ms, "%Y%m%dT%H%M%SZ")


def _escape(text: str) -> str:
    text = text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    return "".join(c for c in text if c == "\t" or (c >= " " and not "\x7f" <= c <= "\x9f"))


def _fold(line: str) -> str:
    """RFC 5545 3.1: at most 75 octets a line, continuations start with a space, never inside a character."""
    out, octets = [], 0
    for c in line:
        size = len(c.encode("utf-8", "replace"))
        if octets + size > 75:
            out.append("\r\n ")
            octets = 1
        out.append(c)
        octets += size
    return "".join(out)


def ics(passes: list[Pass], station: Station, alarm_minutes: int = 5) -> str:
    """One event for each pass, with an alarm before it (0: none)."""
    stamp = _ics_time(time.time() * 1000)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Lizard Sat//Passes//EN", "CALSCALE:GREGORIAN"]
    for p in passes:
        summary = _escape(f"{p.name} pass, max {round(p.max_el)}°")
        description = (f"AOS azimuth {round(p.aos_az) % 360}° {compass(p.aos_az)}\n"
                       f"TCA azimuth {round(p.tca_az) % 360}° {compass(p.tca_az)}, elevation {round(p.max_el)}°\n"
                       f"LOS azimuth {round(p.los_az) % 360}° {compass(p.los_az)}")
        lines += ["BEGIN:VEVENT", f"UID:{p.key}-{station.lat:.4f}_{station.lon:.4f}@websat", f"DTSTAMP:{stamp}",
                  f"DTSTART:{_ics_time(p.aos)}", f"DTEND:{_ics_time(p.los)}", f"SUMMARY:{summary}", f"LOCATION:{_escape(station.name)}",
                  f"DESCRIPTION:{_escape(description)}"]
        if alarm_minutes > 0:
            lines += ["BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{summary}", f"TRIGGER:-PT{int(alarm_minutes)}M", "END:VALARM"]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "".join(_fold(line) + "\r\n" for line in lines)


def _cell(text: str) -> str:
    # The apostrophe stops spreadsheets from running a name as a formula.
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _table(header: list[str], rows) -> str:
    out = io.StringIO()
    writer = _csv.writer(out)
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


def csv(passes: list[Pass], station: Station) -> str:
    header = ["satellite", "norad_id", "station", "aos_utc", "tca_utc", "los_utc", "duration_s", "max_el_deg", "aos_az_deg", "tca_az_deg",
              "los_az_deg", "orbit", "visible", "continuous", "elements_age_days"]
    return _table(header, ([_cell(p.name), p.id, _cell(station.name), _utc(p.aos), _utc(p.tca), _utc(p.los), int((p.los - p.aos) // 1000),
                            f"{p.max_el:.1f}", f"{p.aos_az:.1f}", f"{p.tca_az:.1f}", f"{p.los_az:.1f}", p.orbit, str(p.visible).lower(),
                            str(p.continuous).lower(), f"{p.age_days:.2f}"] for p in passes))


def track_csv(points: list[dict], downlink_hz: float | None = None, uplink_hz: float | None = None) -> str:
    """One row for each point of a track and, for each frequency given, what to tune."""
    header = ["time_utc", "az_deg", "el_deg", "range_km", "range_rate_km_s"]
    header += ["rx_hz"] * (downlink_hz is not None) + ["tx_hz"] * (uplink_hz is not None)
    rows = []
    for p in points:
        row = [_utc(p["t"]), f"{p['az']:.1f}", f"{p['el']:.1f}", f"{p['range']:.1f}", f"{p['rate']:.3f}"]
        if downlink_hz is not None:
            row.append(round(downlink(downlink_hz, p["rate"])))
        if uplink_hz is not None:
            row.append(round(uplink(uplink_hz, p["rate"])))
        rows.append(row)
    return _table(header, rows)
