# Using Lizard Sat from an assistant (MCP)

With the MCP server an assistant such as Claude Code can say when and where a satellite can be worked, what
to tune, and show it on the globe of the page.

## Setting it up

Lizard Sat must be running (`websat`). Then, once:

```bash
claude mcp add --scope user websat -- /path/to/Lizard-Sat/.venv/bin/websat mcp
```

Assistants that speak MCP over HTTP can use `http://localhost:8070/mcp` directly. `GET /api/mcp` gives the command with the right path for your
installation and the last calls.

If Lizard Sat runs elsewhere or on another port: `websat mcp --url http://host:port --token <token>`, or the variables `WEBSAT_URL` and `WEBSAT_TOKEN`.
The token is only needed when Lizard Sat was started with `--host`. The use by assistants can be switched off in the settings.

## What you can ask

- "Show me tomorrow's best pass of FOSSASAT-2E22 over Madrid."
- "When do Svalbard and Madrid see it at the same time?"
- "At what frequency must I listen to 401.7 MHz in the middle of the pass?"
- "Simulate a 525 km sun-synchronous orbit with node at 10:30 and tell me the passes over my station this week."
- "Where was it yesterday at 14:32:10 UTC, in ECEF?"

## Tools

| Tool | |
|---|---|
| `status` | time, stations, followed satellites, sources with the age of the elements, pages open, what the page shows |
| `find_satellites` | search; with elements, orbit, age and frequencies when there are few |
| `passes` | passes of some satellites or of the followed ones, future or past, with filters |
| `pass_detail` | one pass: table with Doppler, sunlit part, previous and next pass, overlaps |
| `position` | one or several satellites at one time or along a series: az/el/range, lat/lon/height, ECEF, TEME |
| `convert_coordinates` | between geodetic, locator, ECEF, TEME and az/el/range of a station |
| `overhead` | what is above the horizon of a place |
| `mutual_windows` | when two stations see the same satellite |
| `doppler` | frequencies to tune and to transmit, path loss and delay, at a time or along a pass |
| `eclipses` | intervals in shadow |
| `sun_moon` | Sun, Moon and twilight |
| `design_orbit` | elements of a planned orbit, added to the catalogue to simulate it |
| `add_satellites` | from TLE or OMM text |
| `sources` | list, add an address, update, enable, disable, follow |
| `station` | list, add, choose |
| `show`, `show_pass` | change what the page shows; simulate one pass |
| `screenshot` | image of the globe as you see it |

Satellites are given by NORAD number or name. Times are ISO 8601 (UTC without zone) or relative (`now`, `+2h`, `-1d`). A station is the active
one, the name of a saved one, a locator or `{lat, lon, alt_m}`. A call takes up to 50 satellites, a series up to 500 points and passes up to 30 days.

## What it can and cannot do

- It changes the same view that you see, and you can take it back at any moment: the last change wins.
- `show_pass` over another saved station makes it the active one. With no page open the simulation is left paused.
- When the elements are more than 7 days from the time asked, the answer says so: expect errors of roughly 1-3 km a day in low orbit.
- It can change the stations, what is followed and the sources, and add satellites by hand. It cannot remove any of them.
- It never sees or sets passwords of sources. It cannot add an address of this computer or of the local network; you can, in the page. A source that it
  added is only ever downloaded from addresses of the internet: every connection is checked, also after a redirect or if the name later points
  elsewhere. Changing its address in the page lifts this limit.
- It transmits nothing and controls no radio or rotator.
