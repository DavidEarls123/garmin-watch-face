# Overhead Radar

A live radar of the aircraft around you, designed for a round desktop screen. It is centred on Galway by default.

- North-up scope with range rings, compass, a slow sweep and the local airfields (GAL Galway Airport, CRA Craughwell, EINN, EIKN, EICA, EIIM)
- A detailed outline of the land, coast and lakes from OpenStreetMap (down to about 10 m when zoomed in), optional major roads, plus towns and area names (Galway Bay, Lough Corrib, the Burren, Connemara…)
- **Eight looks:** Night Scope, Glass Cockpit, Paper Chart, Green Chart, Phosphor, Amber Tower, Red Devils and Minimal. Pick one from ⚙ settings (the *Look* row), or fine-tune it in the Appearance panel. The radar server saves the choice as a system setting in `settings.json`, so it survives restarts and browser resets and applies to every screen. Choose the starting look with `--theme` (or `setup-pi.sh --theme greenchart`). You can adjust any look: six bundled fonts, aircraft colour schemes, and layout options (clock, info card, labels, rings, compass, map style, sweep, trails, scanlines). The panel docks on the right of wide screens, sits below the radar on phones, and opens from ⚙ → *Appearance…* (or `A`) on the round display. Add `?theme=chart` and similar to the URL to pick a look directly.
- Each aircraft is drawn as its type (widebody, airliner, regional jet, turboprop, business jet, light aircraft, helicopter), pointed along its track and coloured by height, with a short trail. A height scale sits on the rim; tap it, or ⚙ → *Plane icons and colours…*, for the full key
- A small gold star marks your house, and **Home** is the first entry in the places list (both come from the `Home` preset near the top of `index.html`). Town, airfield and area names are laid out so they never overlap each other, the clock, the bottom card or the buttons; a name that doesn't fit is left out until you zoom. Aircraft labels may pass over them.
- Each label shows callsign, flight level or altitude, a climb/descent arrow and ground speed
- A **Nearest / Overhead now** panel shows type, registration, distance and bearing
- **Tap any plane** for its details: route, operator, type, registration, live altitude/speed/climb, and a photo of that exact aircraft (or a drawn outline of its type when there's no photo)
- Emergency squawks (7500 / 7600 / 7700) flash red
- **Move the map:** tap the four-arrow button (top right, or press `M`), then drag the map anywhere with a finger (zooming keeps your spot). Once moved, the button turns into a gold pin: tap it to jump back to the centre point. The centre point itself doesn't change
- Touch buttons zoom in and out (5–80 nm), switch between saved **places**, and edit or add places (presets, typed coordinates, the device's location, or tap a spot on the map)
- **Track a flight** by flight number or callsign (EI105 or EIN105): a progress card on the scope, plus a great-circle view showing distance flown, distance to go and ETA, even when the flight is far away
- If no live feed is reachable, it falls back to **demo traffic** (labelled `DEMO`)

Altitude colours run green (low) → yellow (FL100) → amber (FL200) → red (FL300) → purple (FL400). Grey means on the ground.

## Run it

Needs Python 3.8+ only; no packages to install.

```bash
python3 server.py
```

Then open <http://localhost:8000>. To see the look without any data, open <http://localhost:8000/?demo=1>.

### Data sources

| `--source` | What it is | Notes |
|---|---|---|
| `adsbfi` (default) | [adsb.fi](https://adsb.fi), a free community ADS-B network | No key, one request a second (the radar asks every 5 s). Shown as *ADSB.FI* under the clock, as adsb.fi asks to be credited. |
| `adsblol` | [adsb.lol](https://adsb.lol), another free community network | Without a key only about 500 requests a day per address, so it runs out within hours; used as a backup. |
| `airplaneslive` | [airplanes.live](https://airplanes.live) | Closed to non-feeders since late 2026 (answers 403). |
| `hybrid` | Your receiver **and** an online network (`--online`, default adsb.fi), merged per aircraft so the fresher position wins | Recommended with a receiver. |
| `readsb` | Your own receiver: RTL-SDR dongle + 1090 MHz antenna running readsb, dump1090 or tar1090 | Best coverage of low traffic overhead, and it works offline. |

```bash
python3 server.py --source adsblol
```

```bash
python3 server.py --source readsb --readsb-url http://localhost:8080/data/aircraft.json
```

If the chosen network refuses or fails (for example adsb.lol answering 429, "too many requests"), the server leaves it alone for a while and uses the other free network meanwhile, then switches back (the backups are adsb.fi, then adsb.lol). `journalctl -u overhead-radar` shows which one is in use.

### Options

| Option | Default | |
|---|---|---|
| `--lat`, `--lon` | 53.2707, -9.0568 | Centre of the scope (your house) |
| `--name` | Galway | Label under the clock |
| `--radius` | 100 | Search radius in nm for online sources |
| `--interval` | 5 | Seconds between data fetches |
| `--host`, `--port` | 127.0.0.1, 8000 | Use `--host 0.0.0.0` to view from other devices on your network |
| `--no-lookups` | off | Don't look up routes, owners or photos when a plane is tapped |

The page also accepts URL overrides: `?lat=53.30&lon=-8.94&name=Carnmore&range=20`.

### Changing the centre point

Tap ⚙ (bottom-left) or press `S`. You can:

- pick a preset (Galway, Carnmore, Shannon, Knock, Dublin),
- type or paste coordinates (pasting `53.27, -9.05` into Latitude fills both boxes),
- use the device's location, if it can provide one,
- or choose **Pick on the map** and tap the spot.

The choice is saved on that screen and survives restarts. **Reset** goes back to the server's `--lat`/`--lon`. The order of priority is: URL parameters, then the centre saved on the screen, then `--lat`/`--lon`, then Galway.

With an online source, the server fetches traffic around whichever centre the screen asks for. With your own receiver, the centre only moves the view; the receiver still hears what it hears.

## Aviation weather face

⚙ → **Show → Aviation weather** swaps the radar for a weather instrument: live METARs (aviationweather.gov) for Shannon, Knock, Dublin or Cork (or the nearest), flight category as the rim colour, wind arrow over the runway most into wind with crosswind/headwind, visibility, cloud, temperature, QNH, and sunset and the start of night (end of civil twilight) at the centre point. Tap it for the full reports. Runway headings are approximate; always use official sources for flight planning.

## Upcoming sport

The small trophy button (top left, or press `P`) switches the whole screen to a sport page listing the next two weeks, grouped by day. The trophy turns into a plane; tap it to go back to the radar. Use the drop-down to show All sport, My teams, or one sport. Tap **✎ Edit teams** to choose your teams: tap them in the list, or tap the box to type another on the built-in keyboard (it starts with Man Utd, Ireland, Connacht, Galway). Games with your teams are highlighted in orange. The teams and the filter are saved on the radar server (`settings.json`), like the look.

- **Soccer, rugby and golf** are live from ESPN's public scoreboard feed (Premier League, Champions League, Europa League, League of Ireland, FA Cup, Six Nations, URC, Champions Cup, PGA Tour, DP World Tour). It's an unofficial feed, so a competition can drop out without warning; the server refreshes it every 30 minutes.
- **GAA and horse racing** have no free live feed, so they come from your own list. Copy `sports-extra.example.json` to `sports-extra.json` (next to `server.py`) and add fixtures like this:

  ```json
  [{"sport": "gaa", "competition": "Hurling League", "title": "Galway v Kilkenny", "time": "2027-02-14T14:00:00Z", "venue": "Pearse Stadium"}]
  ```

  `sport` is `gaa`, `racing`, `soccer`, `rugby` or `golf`. Past entries drop off by themselves.

## Satellite map

Choose the **Satellite** look (⚙ → Look), or set **Map → Satellite** in Appearance for any look. Imagery is **Sentinel-2 cloudless by EOX** (CC BY-NC-SA 4.0, fine for personal use), downloaded once per map piece through the radar server and kept in `~/.cache/overhead-radar/tiles` (change with `--tile-cache`). With no internet the cached area still shows.

## Map

`geo.js` holds the land, coast, lakes and major roads, taken from OpenStreetMap via [Overture Maps](https://overturemaps.org) (November 2026 release). It covers longitude −12° to −3° and latitude 50.3° to 56.8°, at four levels of detail:

| Zoom | Detail | Area |
|---|---|---|
| up to 12 nm | about 10 m, every inlet and island | west of Ireland (Galway, Mayo, Clare, Shannon) |
| up to 30 nm | about 30 m | island of Ireland |
| up to 60 nm | about 80 m | whole map |
| beyond | about 200 m | whole map |

If you move the centre somewhere a finer level doesn't cover, the next level down is used. The map is drawn once and reused until you zoom or move, so the detail costs nothing per frame.

**Roads:** ⚙ → *Appearance* → Layout → **Roads**: *Off*, *Motorways*, or *Major roads* (motorways, national primary and national secondary roads; the secondary ones only up to 40 nm).

To rebuild the map, or build one for another area, see the steps at the top of `tools/build_geo_overture.py` (it downloads only the part of the Overture data it needs). Fonts in `fonts/` are bundled under the SIL Open Font License, so the display works offline.

Map data © OpenStreetMap contributors, available under the [Open Database License](https://opendatacommons.org/licenses/odbl/1.0/), via Overture Maps.

**Building the physical display:** see [HARDWARE.md](HARDWARE.md) for the parts list, controls, and the 3D-printable cases in `case/`.

### Flight details and photos

When you tap a plane, the server looks it up, caching each answer for 6 hours:

- **hexdb.io:** owner, type and registration, plus the route. Routes are crowd-sourced from callsigns, so a charter or a changed flight number can show the wrong route.
- **planespotters.net:** a photo of that airframe. The photographer is credited on screen, as their terms require.

Both are free community services. Use `--no-lookups` to turn them off.

## Simulator

Open <http://localhost:8000/sim.html> to try the radar inside a picture of the printed case (instrument or puck), at the same 480-point layout the 5″ screen uses with the kiosk's 2.25× scale. It runs demo traffic, and a checklist walks through every feature.

## Raspberry Pi setup in one step

```bash
sudo ./tools/setup-pi.sh --with-receiver --lat 53.2707 --lon -9.0568 --name Galway
```

This installs Chromium, readsb (if you have a receiver) and a systemd service, and sets the radar to open full screen at login. Leave out `--with-receiver` if you have no dongle. Add `--rtlsdr-v4` for an RTL-SDR Blog V4. The script hasn't yet been run on a real Pi, so watch its output the first time.

## Putting it on a round screen

A Raspberry Pi with a round display works well:

- **Screen:** any round display the Pi can drive, e.g. a 480×480 2.1″ round HAT, or a larger round HDMI panel. The page scales to whatever size it gets and fills the shortest side.
- **Pi:** a Pi 4, Pi 5 or Zero 2 W. The drawing is light, but a Zero is slower to start Chromium.
- **Optional receiver:** an RTL-SDR dongle and a 1090 MHz antenna near a window, running readsb. Then use `--source readsb`. You can also share your data with adsb.lol to improve local coverage for everyone.

### Start on boot

1. Copy this folder to the Pi, e.g. `/home/pi/overhead-radar`.

2. Create `/etc/systemd/system/overhead-radar.service`:

   ```ini
   [Unit]
   Description=Overhead Radar
   After=network-online.target
   Wants=network-online.target

   [Service]
   ExecStart=/usr/bin/python3 /home/pi/overhead-radar/server.py --source adsbfi
   Restart=always
   User=pi

   [Install]
   WantedBy=multi-user.target
   ```

3. Enable the service:

   ```bash
   sudo systemctl enable --now overhead-radar
   ```

4. Open the page full screen at login. On Raspberry Pi OS Bookworm (labwc desktop), add this line to `~/.config/labwc/autostart`:

   ```bash
   chromium --kiosk --force-device-scale-factor=2.25 --noerrdialogs --disable-infobars --password-store=basic http://localhost:8000 &
   ```

   On older Raspberry Pi OS versions the browser is called `chromium-browser`.

## Notes

- Community ADS-B data is unfiltered and can be delayed or incomplete. This is a display toy, not a navigation or traffic-avoidance tool.
- Aircraft without ADS-B, and many light aircraft with Mode S only, may not appear on the online sources.
- Positions are dead-reckoned between updates, so the motion is smooth even with a 5-second feed.
