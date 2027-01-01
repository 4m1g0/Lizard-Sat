# Lizard Sat: contracts

Sister of Lizard Sat for Android (`../Lizard-Sat-Android`), with the same globe page. Python >= 3.10 + aiohttp + numpy + sgp4 server, plain JavaScript page (no framework, no build).
Conventions everywhere: times are Unix **milliseconds** UTC (ISO 8601 accepted at the MCP and REST borders), km, km/s, degrees, Hz. Azimuth clockwise from north.

## Modules

| Module | Has |
|---|---|
| `orbit.py` | `Elements`, `Satellite` (positions, look angles; numpy arrays of times), frames, sun, moon, locator |
| `elements.py` | `parse(text)`, `to_tle`, `to_omm`, `design(...)` |
| `passes.py` | `predict`, `track`, `mutual`, `conflicts` |
| `radio.py` | `Transmitter`, Doppler, path loss, SatNOGS parser |
| `export.py` | iCalendar and CSV |
| `store.py` | `Store`: settings, sources with automatic update, catalogue, transmitters; in one folder, `~/.config/websat` (`--folder` changes it) |
| `view.py` | `View`: what the page shows (time, satellite, camera...), shared by every page that is open and by the assistant |
| `server.py`, `cli.py` | aiohttp, REST, WebSocket, token as in web-logic, port 8070 |
| `mcp/` | `protocol.py`, `stdio.py`, `http.py` (from web-logic), `schemas.py`, `tools.py` |
| `static/` | `index.html`, `app.css`, `app.js` and modules; `globe/` is the page of Lizard Sat for Android, identical |

## REST (`/api/...`, JSON; errors `{"error": text}` with 4xx)

| Method and path | Answer or body |
|---|---|
| GET `/api/state` | `{settings, sources, view, station, counts}` |
| POST `/api/settings` | partial settings; returns them |
| GET `/api/satellites?view=1` | `[{id, name, color, epochMs, source, omm}]` of the followed set (`view=0`: all) |
| GET `/api/satellites/{id}` | elements, tle, orbit (period, apogee, perigee, type), transmitters, source |
| GET `/api/passes?from&hours&min_el&mask&ids&station` | `{passes:[Pass], truncated, conflicts:[[key,key]]}`; `station` index, or `lat,lon,alt` |
| GET `/api/pass?id&tca` | `{pass, track:[{t,az,el,range,rate,sunlit}], sun, moon, previous, next, mutual}` |
| GET `/api/position?id&t` | the same as `Satellite.now` |
| GET `/api/export?format=ics\|csv&...` | the filtered passes as a file |
| POST `/api/sources`, PATCH/DELETE `/api/sources/{id}`, POST `/api/sources/{id}/update`, POST `/api/sources/file` (multipart), GET `/api/presets` | sources |
| POST `/api/manual` `{text}`, `{elements}` or `{design}` (planned orbit); DELETE `/api/manual/{id}` | satellites by hand |
| POST/DELETE `/api/transmitters...` | own frequencies |
| GET `/ws` | WebSocket, below |

## View and WebSocket

Server state, JSON: `{live, simMs, atMs, rate, selected, pass: {id, fromMs, tcaMs, toMs}|null, camera, options: {imagery, lighting, labels, orbits, tracks, footprints, mode}, panel, note: {text, by}|null, seq}`.
Simulated time = `live ? now : simMs + (serverNow - atMs) * rate`. Server → page: `{type:"view", view, serverNow}` on every change, `{type:"catalog"}`, `{type:"sources"}`, `{type:"passes"}` when something
must be read again, `{type:"screenshot", id}`. Page → server: `{type:"set", ...partial view}`, `{type:"screenshot", id, png|error}` (base64, the globe with the overlay of the time).
`panel`: `globe`, `passes`, `sky`, `satellites`, `sources`, `settings`. `note` is a caption that the assistant can show over the globe.
The last writer wins; the user always can take the control back.

## Tools of the MCP server

Satellites are given by NORAD number or name; a name that fits several returns the candidates. Times: ISO 8601 (UTC without zone), or relative: `now`, `+2h`, `-1d`. A station is the active one, the name of
another, or `{lat, lon, alt_m}`. Answers: short readable text with units, then the JSON; long lists cut with a notice.

| Tool | Does |
|---|---|
| `status` | station, followed satellites, sources with the age of the elements, pages open, what the page shows |
| `find_satellites` | search; with elements, orbit, age and frequencies when there are few |
| `passes` | passes of some satellites or of the followed ones, future or past, filters (min elevation, visible, hours) |
| `pass_detail` | one pass: table az/el/range/Doppler, sunlit part, overlaps |
| `position` | one or several satellites at one time, or a series: az/el/range/rate, lat/lon/height, ECEF, TEME, sunlit |
| `convert_coordinates` | between geodetic, locator, ECEF, TEME and az/el/range of a station |
| `overhead` | what is over the horizon of a place at a time |
| `mutual_windows` | two stations and one satellite |
| `doppler` | tuned frequencies, shift, rate, path loss and delay, at a time or along a pass |
| `eclipses` | intervals in shadow, with the fraction of the orbit |
| `sun_moon` | position in the sky, twilight |
| `design_orbit` | elements from height, inclination/SSO, LTAN; optionally added to the catalogue to simulate it |
| `add_satellites` | from TLE/OMM text |
| `sources` | list, add an address, update, enable, follow one |
| `station` | list, add, choose |
| `show` | changes the page: satellite, time, speed, camera, imagery, orbits, footprints, 2D/3D, note |
| `show_pass` | simulation of one pass on the page: goes to AOS, speed, camera, marks the arc, note |
| `screenshot` | image of the globe as the user sees it |
