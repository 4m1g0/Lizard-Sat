# Lizard Sat (web)

Satellite tracker in the browser with a 3D globe, for people who listen to and operate satellites. It has an MCP server, so that an AI assistant can calculate passes and coordinates and
show simulations on the page. Sister of [Lizard Sat for Android](https://github.com/4m1g0/Lizard-Sat-Android), with the same globe.

```bash
python3 -m venv .venv && .venv/bin/pip install -e .
tools/sync_globe.sh                    # once: copies the globe page from ../Lizard-Sat-Android and downloads CesiumJS and satellite.js
.venv/bin/websat                       # http://localhost:8070/
.venv/bin/websat --host 0.0.0.0        # remote access: generates a token and prints it in the URL
```

* **Elements**: CelesTrak by default (space stations, amateur, weather, FOSSA) and its other lists; any address with TLE or OMM (JSON, CSV, XML), updated alone; files; text; by hand; planned
  orbits. The page always says how old they are. CelesTrak blocks who downloads a list more than once every 2 hours: Lizard Sat does not do it.
* **Passes**: past and future, for the followed satellites (a list, a group, favourites): list, timeline, polar plot, elevation and Doppler, overlaps, windows shared with a second station,
  export to iCalendar and CSV.
* **Time**: any moment at any speed, also backwards.
* **Frequencies**: the SatNOGS database and your own, corrected by Doppler.

Prefer OMM (JSON) to TLE: catalogue numbers over 99999 do not fit in a TLE, and CelesTrak leaves those satellites out of its TLE files (for example FOSSASAT-2E27, 101140).

On a phone the lists and panels open over the globe with ☰ and ◨, and the other buttons are under ⋮.

## AI assistants (MCP)

Start `websat` and register it once (the 🤖 button gives the exact command):

```bash
claude mcp add --scope user websat -- /path/to/Lizard-Sat/.venv/bin/websat mcp
```

Then ask, for example: "show me tomorrow's best pass of FOSSASAT-2E22 over Madrid", "when do Madrid and Svalbard see it at the same time?", "where was it yesterday at 14:32:10 UTC, in ECEF?",
"simulate a 525 km sun-synchronous orbit with the node at 10:30 and tell me its passes this week". Tools and limits: `docs/mcp.md`.

## Not included

Control of rotators and radios (Lizard Sat for Android has it), high precision ephemerides (SGP4: about 1 km at the epoch, and 1 to 3 km more each day in LEO).

## Development

`docs/SPEC.md` has the modules, the REST interface and the messages. Tests: `.venv/bin/pip install -e '.[test]' && .venv/bin/python -m pytest`; the orbits are compared with skyfield. The page:
`tests/ui/ui_test.mjs` (needs playwright-core and Chrome; its header says how).

GPL-3.0-or-later. CesiumJS (Apache-2.0), satellite.js (MIT), sgp4 (MIT). Data: CelesTrak, SatNOGS DB (CC BY-SA 4.0).
