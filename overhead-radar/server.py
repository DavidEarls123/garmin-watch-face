#!/usr/bin/env python3
"""Overhead Radar server.

Serves index.html and a small, normalised JSON feed of nearby aircraft at
/api/aircraft, so the page never has to deal with API keys, CORS or the
different formats of each data source.

Sources:
  adsbfi        https://opendata.adsb.fi      (free, no key, 1 request/second; credit adsb.fi)
  adsblol       https://api.adsb.lol          (free; without a key only ~500 requests a day per address)
  airplaneslive https://api.airplanes.live    (closed to non-feeders since late 2026: answers 403)
  readsb        your own receiver (RTL-SDR dongle + readsb/dump1090/tar1090)
  hybrid        your receiver merged with an online network (--online), freshest position wins

Tapping an aircraft asks /api/info, which looks up the owner and type and the route
(hexdb.io), plus a photo of that airframe (planespotters.net, credited on screen).

Only the Python standard library is used.
"""

import argparse
import concurrent.futures
import functools
import gzip
import json
import re
import sys
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Where a flight has been: the trace files the community ADS-B maps (tar1090 "globe" sites) publish per aircraft.
TRACE_URLS = [
    "https://globe.adsb.lol/data/traces/{last2}/trace_full_{hex}.json",
    "https://globe.airplanes.live/data/traces/{last2}/trace_full_{hex}.json",
]
# Satellite imagery: Sentinel-2 cloudless by EOX (CC BY-NC-SA 4.0, personal use), Web Mercator tiles.
# Upcoming sport from ESPN's public scoreboards (unofficial, no key). GAA and horse racing have no free
# open feed wired up yet; add those to sports-extra.json (see sports-extra.example.json).
ESPN_URL = "https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard?dates={dates}"
SPORT_SOURCES = [
    ("soccer", "Premier League", "soccer/eng.1"),
    ("soccer", "Champions League", "soccer/uefa.champions"),
    ("soccer", "Europa League", "soccer/uefa.europa"),
    ("soccer", "League of Ireland", "soccer/irl.1"),
    ("soccer", "FA Cup", "soccer/eng.fa"),
    ("rugby", "Six Nations", "rugby/180659"),
    ("rugby", "United Rugby Championship", "rugby/270557"),
    ("rugby", "Champions Cup", "rugby/271937"),
    ("golf", "PGA Tour", "golf/pga"),
    ("golf", "DP World Tour", "golf/eur"),
]


def parse_espn(data, sport, competition):
    """ESPN scoreboard JSON -> [{sport, competition, title, time, venue, state}]."""
    out = []
    for ev in (data or {}).get("events") or []:
        comp = (ev.get("competitions") or [{}])[0]
        teams = comp.get("competitors") or []
        if len(teams) == 2 and all(isinstance(t.get("team"), dict) for t in teams):
            home = next((t for t in teams if t.get("homeAway") == "home"), teams[0])
            away = next((t for t in teams if t is not home), teams[1])
            title = f"{home['team'].get('displayName', '?')} v {away['team'].get('displayName', '?')}"
        else:
            title = ev.get("name") or ev.get("shortName") or "?"
        venue = (comp.get("venue") or {}).get("fullName") or ""
        state = ((ev.get("status") or {}).get("type") or {}).get("state") or "pre"
        if ev.get("date"):
            out.append({"sport": sport, "competition": competition, "title": title, "time": ev["date"],
                        "end": ev.get("endDate") or "", "venue": venue, "state": state})
    return out


METAR_URL = "https://aviationweather.gov/api/data/metar?ids={ids}&format=json"
TILE_URL = "https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2020_3857/default/g/{z}/{y}/{x}.jpg"


def flight_category(ceiling_ft, vis_sm):
    """FAA/ICAO flight category from the cloud ceiling (feet) and visibility (statute miles)."""
    c = ceiling_ft if ceiling_ft is not None else 99999
    v = vis_sm if vis_sm is not None else 99
    if c < 500 or v < 1:
        return "LIFR"
    if c < 1000 or v < 3:
        return "IFR"
    if c <= 3000 or v <= 5:
        return "MVFR"
    return "VFR"


def parse_metar(m):
    """One aviationweather.gov JSON METAR -> the fields the weather face shows."""
    def num(v):
        try:
            return float(str(v).rstrip("+"))
        except (TypeError, ValueError):
            return None
    vis_raw = m.get("visib")
    vis_sm = num(vis_raw)
    clouds = [{"cover": c.get("cover"), "base": c.get("base")} for c in (m.get("clouds") or []) if isinstance(c, dict)]
    ceilings = [c["base"] for c in clouds if c["cover"] in ("BKN", "OVC", "OVX") and isinstance(c["base"], (int, float))]
    if isinstance(m.get("vertVis"), (int, float)):
        ceilings.append(m["vertVis"])
    ceiling = min(ceilings) if ceilings else None
    qnh = num(m.get("altim"))
    if qnh is not None and qnh < 40:           # inches of mercury -> hPa
        qnh = qnh * 33.8639
    wdir = m.get("wdir")
    cat = m.get("fltCat") or m.get("fltcat") or flight_category(ceiling, vis_sm)
    return {
        "icao": m.get("icaoId") or m.get("stationId") or "",
        "name": m.get("name") or "",
        "time": int(m["obsTime"]) * 1000 if isinstance(m.get("obsTime"), (int, float)) else None,
        "wind_dir": wdir if wdir == "VRB" else (int(wdir) if isinstance(wdir, (int, float)) else None),
        "wind_kt": num(m.get("wspd")),
        "gust_kt": num(m.get("wgst")),
        "vis_m": None if vis_sm is None else (9999 if str(vis_raw).endswith("+") or vis_sm >= 6 else int(round(vis_sm * 1609.34, -2))),
        "clouds": clouds,
        "ceiling_ft": ceiling,
        "temp": num(m.get("temp")),
        "dew": num(m.get("dewp")),
        "qnh": None if qnh is None else int(round(qnh)),
        "wx": m.get("wxString") or "",
        "cat": cat,
        "raw": m.get("rawOb") or "",
    }


def parse_trace(raw, max_gap=3 * 3600):
    """tar1090 trace_full JSON -> [[lat, lon, time_ms], ...] for the current flight only.

    Each trace point is [seconds after "timestamp", lat, lon, altitude or "ground", ...]. The flight starts
    after the last time the aircraft was on the ground or after the last gap longer than max_gap seconds.
    """
    base = float(raw.get("timestamp") or 0)
    pts = []
    for row in raw.get("trace") or []:
        if not isinstance(row, list) or len(row) < 4 or row[1] is None or row[2] is None:
            continue
        t = base + float(row[0])
        if row[3] == "ground" or (pts and t - pts[-1][2] / 1000 > max_gap):
            pts = []          # a new flight starts after this
            if row[3] == "ground":
                continue
        pts.append([round(float(row[1]), 4), round(float(row[2]), 4), int(t * 1000)])
    return pts
USER_AGENT = "overhead-radar/1.0 (+desktop display)"

SOURCES = {
    "adsbfi": "https://opendata.adsb.fi/api/v2/lat/{lat}/lon/{lon}/dist/{radius}",
    "adsblol": "https://api.adsb.lol/v2/point/{lat}/{lon}/{radius}",
    "airplaneslive": "https://api.airplanes.live/v2/point/{lat}/{lon}/{radius}",
}
SOURCE_CHOICES = list(SOURCES) + ["readsb", "hybrid"]
NET_LABELS = {"adsbfi": "adsb.fi", "adsblol": "adsb.lol", "airplaneslive": "airplanes.live"}   # shown under the clock (adsb.fi asks to be credited)
# networks to fall back on, in order, when the chosen one refuses (airplanes.live is feeders-only now)
FALLBACK = ["adsbfi", "adsblol"]
CALLSIGN_URLS = {
    "adsbfi": "https://opendata.adsb.fi/api/v2/callsign/{cs}",
    "adsblol": "https://api.adsb.lol/v2/callsign/{cs}",
    "airplaneslive": "https://api.airplanes.live/v2/callsign/{cs}",
}
# IATA airline code -> ICAO callsign prefix, so a flight number like EI105 also finds EIN105
AIRLINES = {
    "EI": "EIN", "FR": "RYR", "BA": "BAW", "AA": "AAL", "DL": "DAL", "UA": "UAL", "AC": "ACA", "LH": "DLH", "AF": "AFR",
    "KL": "KLM", "U2": "EZY", "W6": "WZZ", "VS": "VIR", "EK": "UAE", "QR": "QTR", "EY": "ETD", "TK": "THY", "IB": "IBE",
    "VY": "VLG", "SK": "SAS", "AY": "FIN", "LX": "SWR", "OS": "AUA", "SN": "BEL", "TP": "TAP", "LS": "EXS", "LM": "LOG",
    "B6": "JBU", "WS": "WJA", "TS": "TSC", "FI": "ICE", "DY": "NOZ", "D8": "IBK", "SQ": "SIA", "CX": "CPA", "ET": "ETH",
    "AI": "AIC", "QF": "QFA", "AS": "ASA", "WN": "SWA", "EW": "EWG", "BY": "TOM", "MT": "TCX", "AZ": "ITY",
}


def callsign_candidates(query):
    q = "".join(c for c in query.upper() if c.isalnum())[:8]
    out = [q] if q else []
    m = re.match(r"^([A-Z0-9]{2})(\d{1,4}[A-Z]?)$", q)
    if m and m.group(1) in AIRLINES:
        out.insert(0, AIRLINES[m.group(1)] + (m.group(2).lstrip("0") or "0"))
    return out


def normalise(ac):
    """Map one readsb-style record (also used by adsb.lol and airplanes.live) to the page's format."""
    lat, lon = ac.get("lat"), ac.get("lon")
    if lat is None or lon is None:
        return None
    alt = ac.get("alt_baro", ac.get("alt_geom"))
    ground = alt == "ground"
    return {
        "hex": ac.get("hex", "").lower(),
        "flight": (ac.get("flight") or "").strip(),
        "reg": ac.get("r") or "",
        "type": ac.get("t") or "",
        "lat": lat,
        "lon": lon,
        "alt": None if ground or not isinstance(alt, (int, float)) else int(alt),
        "ground": ground,
        "gs": ac.get("gs"),
        "track": ac.get("track", ac.get("true_heading")),
        "vr": ac.get("baro_rate", ac.get("geom_rate")) or 0,
        "squawk": ac.get("squawk") or "",
        "category": ac.get("category") or "",
        "seen": ac.get("seen_pos", ac.get("seen", 0)) or 0,
    }


class Feed:
    """Aircraft around the centre, from an online network, your own receiver, or both ("hybrid").

    Online sources are fetched at most once per --interval seconds; the receiver at most once a second.
    In hybrid mode the two are merged per aircraft, keeping whichever position is fresher, so your
    antenna gives fast updates nearby and the network fills in what it can't hear.
    """

    def __init__(self, args):
        self.args = args
        self.lock = threading.Lock()
        self.online = {"key": None, "at": 0.0, "list": None, "error": None, "used": None}
        self.nets = {}   # per network: when to try again after a failure
        self.local = {"at": 0.0, "list": None, "error": None}

    @staticmethod
    def _read(location):
        """Read readsb-style JSON from a URL or a local file (readsb writes /run/readsb/aircraft.json)."""
        if location.startswith(("http://", "https://")):
            req = urllib.request.Request(location, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = json.load(r)
        else:
            with open(location.removeprefix("file://"), encoding="utf-8") as fh:
                raw = json.load(fh)
        records = raw.get("ac") or raw.get("aircraft") or []
        aircraft = [a for a in (normalise(x) for x in records) if a]
        # readsb data carries its own timestamp; age positions from that moment.
        if isinstance(raw.get("now"), (int, float)) and raw["now"] < 1e11:
            lag = max(0.0, time.time() - raw["now"])
            for a in aircraft:
                a["seen"] = round(a["seen"] + lag, 1)
        return aircraft

    def _online(self, lat, lon):
        """Traffic from the chosen network. If it refuses (e.g. 429 'too many requests') or fails, leave it alone
        for a while (as long as it asks, or 30 s doubling up to 10 min) and use the other free network meanwhile."""
        first = self.args.online if self.args.source == "hybrid" else self.args.source
        c, key = self.online, (lat, lon)
        if c["list"] is not None and c["key"] == key and time.time() - c["at"] < self.args.interval:
            return c["list"]
        if c["error"] and c["key"] == key and time.time() - c["at"] < self.args.interval:
            if self.args.source != "hybrid":
                raise RuntimeError(c["error"])
            return []
        errors = []
        for name in [first] + [n for n in FALLBACK if n != first]:
            st = self.nets.setdefault(name, {"retry_at": 0.0, "fails": 0})
            if time.time() < st["retry_at"]:
                errors.append(f"{name}: resting until {time.strftime('%H:%M:%S', time.localtime(st['retry_at']))}")
                continue
            try:
                c["list"] = self._read(SOURCES[name].format(lat=lat, lon=lon, radius=self.args.radius))
            except Exception as e:
                st["fails"] += 1
                wait = min(600, 30 * 2 ** (st["fails"] - 1))
                if isinstance(e, urllib.error.HTTPError) and e.code == 429:
                    try:
                        wait = max(wait, min(3600, int(e.headers.get("Retry-After") or 0)))
                    except ValueError:
                        pass
                st["retry_at"] = time.time() + wait
                print(f"traffic feed {name} failed: {e}; trying it again in {wait} s", flush=True)
                errors.append(f"{name}: {e}")
                continue
            if st["fails"] or c.get("used") != name:
                print(f"traffic feed: using {name}", flush=True)
            st["fails"] = 0
            c["error"], c["used"], c["key"], c["at"] = None, name, key, time.time()
            return c["list"]
        c["error"], c["list"], c["key"], c["at"] = "; ".join(errors), None, key, time.time()
        if self.args.source != "hybrid":
            raise RuntimeError(c["error"])
        return []

    def _local(self):
        c = self.local
        if c["list"] is not None and time.time() - c["at"] < 1.0:
            return c["list"]
        try:
            c["list"] = self._read(self.args.readsb_url)
            if c["error"]:
                print("receiver: working again", flush=True)
            c["error"] = None
        except Exception as e:
            if str(e) != c["error"]:
                print(f"receiver ({self.args.readsb_url}) failed: {e}", flush=True)
            c["list"], c["error"] = None, str(e)
            if self.args.source == "readsb":
                raise
        c["at"] = time.time()
        return c["list"] or []

    def get(self, lat=None, lon=None):
        """lat/lon: centre chosen on the screen; defaults to --lat/--lon."""
        lat = self.args.lat if lat is None else round(lat, 3)
        lon = self.args.lon if lon is None else round(lon, 3)
        src = self.args.source
        with self.lock:
            if src == "readsb":
                aircraft = [dict(a, via="receiver") for a in self._local()]
                label = "receiver"
            elif src == "hybrid":
                local = {a["hex"]: dict(a, via="receiver") for a in self._local()}
                merged = {a["hex"]: dict(a, via="network") for a in self._online(lat, lon)}
                for hex_, a in local.items():
                    net = merged.get(hex_)
                    if net is None or a["seen"] <= net["seen"]:
                        # keep the receiver's fresher position, but borrow identity fields it may lack
                        for k in ("reg", "type", "flight", "category"):
                            if not a.get(k) and net and net.get(k):
                                a[k] = net[k]
                        merged[hex_] = a
                aircraft = list(merged.values())
                parts = []
                if self.local["error"] is None:
                    parts.append("receiver")
                if self.online["error"] is None:
                    parts.append(NET_LABELS.get(self.online["used"] or self.args.online))
                label = "+".join(parts) or "no feed"
                if not parts:
                    raise RuntimeError(f"receiver: {self.local['error']}; online: {self.online['error']}")
            else:
                aircraft = [dict(a, via="network") for a in self._online(lat, lon)]
                label = NET_LABELS.get(self.online["used"] or src, src)
            return {"source": label, "now": time.time(), "aircraft": aircraft,
                    "receiver_count": sum(1 for a in aircraft if a.get("via") == "receiver")}


class Lookup:
    """Details for a tapped aircraft: owner/type (hexdb.io), route (hexdb.io) and a photo (planespotters.net).

    Every source is optional: if one is down or has nothing, that part is simply left out.
    Results are cached so tapping the same aircraft again costs nothing.
    """

    TTL = 6 * 3600

    def __init__(self):
        self.cache = {}
        self.lock = threading.Lock()
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=6)

    def _get_json(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=6) as r:
            return json.load(r)

    RETRY_AFTER = 120  # a failed lookup (no internet yet, site busy) is tried again after 2 minutes

    def _cached(self, key, fn, ttl=TTL):
        with self.lock:
            hit = self.cache.get(key)
            if hit and time.time() - hit[0] < (ttl if hit[2] else self.RETRY_AFTER):
                return hit[1]
        ok = True
        try:
            val = fn()
        except Exception as e:  # keep the radar running; say why in the log (journalctl -u overhead-radar)
            val, ok = None, False
            print(f"lookup {key[0]} {key[1]} failed: {e}", flush=True)
        with self.lock:
            self.cache[key] = (time.time(), val, ok)
        return val

    def aircraft(self, hex_):
        def fetch():
            d = self._get_json(f"https://hexdb.io/api/v1/aircraft/{hex_}")
            if not isinstance(d, dict) or d.get("status") == "404":
                return None
            return {"registration": d.get("Registration") or "", "type_code": d.get("ICAOTypeCode") or "",
                    "manufacturer": d.get("Manufacturer") or "", "type": d.get("Type") or "",
                    "owner": d.get("RegisteredOwners") or ""}
        return self._cached(("ac", hex_), fetch)

    def airport(self, icao):
        def fetch():
            d = self._get_json(f"https://hexdb.io/api/v1/airport/icao/{icao}")
            return {"icao": icao, "iata": d.get("iata") or "", "name": d.get("airport") or icao,
                    "lat": d.get("latitude"), "lon": d.get("longitude")}
        return self._cached(("apt", icao), fetch, ttl=30 * 24 * 3600) or {"icao": icao, "iata": "", "name": icao}

    def route(self, callsign):
        def fetch():
            d = self._get_json(f"https://hexdb.io/api/v1/route/icao/{urllib.parse.quote(callsign)}")
            parts = [p for p in str(d.get("route") or "").split("-") if p]
            if len(parts) < 2:
                return None
            return {"origin": self.airport(parts[0]), "destination": self.airport(parts[-1])}
        return self._cached(("rt", callsign), fetch) if callsign else None

    def photo(self, hex_):
        def fetch():
            d = self._get_json(f"https://api.planespotters.net/pub/photos/hex/{hex_}")
            photos = d.get("photos") or []
            if not photos:
                return None
            ph = photos[0]
            src = (ph.get("thumbnail_large") or ph.get("thumbnail") or {}).get("src")
            return {"src": src, "link": ph.get("link") or "", "photographer": ph.get("photographer") or ""} if src else None
        return self._cached(("ph", hex_), fetch)

    def find_callsign(self, callsign, network, feed):
        """Where is this callsign now? Checks the radar feed first, then asks the network worldwide."""
        for lst in (feed.local.get("list"), feed.online.get("list")):
            for a in lst or []:
                if a.get("flight") == callsign:
                    return a

        def fetch():
            d = self._get_json(CALLSIGN_URLS[network].format(cs=urllib.parse.quote(callsign)))
            found = [a for a in (normalise(x) for x in (d.get("ac") or d.get("aircraft") or [])) if a]
            return min(found, key=lambda a: a["seen"]) if found else None
        return self._cached(("cs", callsign), fetch, ttl=10)

    def track(self, query, network, feed):
        result = {"query": query, "callsign": None, "aircraft": None, "route": None}
        for cs in callsign_candidates(query):
            ac = self.find_callsign(cs, network, feed)
            if ac:
                result["callsign"], result["aircraft"] = cs, ac
                break
        cs = result["callsign"] or (callsign_candidates(query) or [None])[0]
        if cs:
            result["route"] = self.route(cs)
        return result

    def sports(self, days):
        def one(src):
            sport, comp, path = src
            d0 = time.strftime("%Y%m%d", time.gmtime())
            d1 = time.strftime("%Y%m%d", time.gmtime(time.time() + days * 86400))
            def fetch():
                try:   # the whole fortnight in one request
                    return parse_espn(self._get_json(ESPN_URL.format(path=path, dates=f"{d0}-{d1}")), sport, comp)
                except urllib.error.HTTPError as e:
                    if e.code != 400:
                        raise
                # some competitions refuse a date range: ask one day at a time instead
                out, seen = [], set()
                for i in range(days + 1):
                    day = time.strftime("%Y%m%d", time.gmtime(time.time() + i * 86400))
                    try:
                        evs = parse_espn(self._get_json(ESPN_URL.format(path=path, dates=day)), sport, comp)
                    except urllib.error.HTTPError:
                        continue
                    for e in evs:
                        if (e["title"], e["time"]) not in seen:
                            seen.add((e["title"], e["time"])); out.append(e)
                return out
            return self._cached(("sport", path, d0, days), fetch, ttl=1800)
        results = list(self.pool.map(one, SPORT_SOURCES))
        events = [e for r in results if r for e in r]
        sources = [{"sport": s_[0], "competition": s_[1], "ok": r is not None} for s_, r in zip(SPORT_SOURCES, results)]
        extra = HERE / "sports-extra.json"
        if extra.exists():
            try:
                for e in json.loads(extra.read_text(encoding="utf-8")):
                    if isinstance(e, dict) and e.get("time") and e.get("title"):
                        events.append({"sport": str(e.get("sport", "other"))[:12], "competition": str(e.get("competition", ""))[:60],
                                       "title": str(e["title"])[:80], "time": str(e["time"]), "end": str(e.get("end", "")),
                                       "venue": str(e.get("venue", ""))[:60], "state": "pre", "manual": True})
            except (OSError, ValueError) as err:
                print(f"sports-extra.json not read: {err}", flush=True)
        events.sort(key=lambda e: e["time"])
        return {"events": events, "sources": sources, "extra_file": extra.exists()}

    def metar(self, ids):
        def fetch():
            data = self._get_json(METAR_URL.format(ids=",".join(ids)))
            return [parse_metar(m) for m in (data if isinstance(data, list) else []) if isinstance(m, dict)]
        return self._cached(("metar", ",".join(ids)), fetch, ttl=300)

    def trace(self, hex_):
        def fetch():
            last_err = None
            for tmpl in TRACE_URLS:
                url = tmpl.format(hex=hex_, last2=hex_[-2:])
                host = url.split("/")[2]
                req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                                           "Referer": f"https://{host}/"})
                try:
                    with urllib.request.urlopen(req, timeout=8) as r:
                        body = r.read()
                    if body[:2] == b"\x1f\x8b":
                        body = gzip.decompress(body)
                    pts = parse_trace(json.loads(body))
                    if pts:
                        return pts
                except Exception as e:  # try the next source
                    last_err = e
            if last_err:
                raise last_err
            return []
        return self._cached(("trace", hex_), fetch, ttl=600)

    def info(self, hex_, callsign):
        f_ac = self.pool.submit(self.aircraft, hex_)
        f_rt = self.pool.submit(self.route, callsign)
        f_ph = self.pool.submit(self.photo, hex_)
        return {"hex": hex_, "callsign": callsign, "aircraft": f_ac.result(), "route": f_rt.result(), "photo": f_ph.result()}


class Settings:
    """Small JSON file holding system settings chosen on the screen: the look and the screen position."""

    def __init__(self, path, default_theme):
        self.path = Path(path)
        self.default_theme = default_theme
        self.lock = threading.Lock()

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, key, value):
        with self.lock:
            data = self._read()
            data[key] = value
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(self.path)

    def theme(self):
        saved = self._read().get("theme")
        if saved:
            return saved
        return {"preset": self.default_theme, "font": None, "alt": None, "l": {}} if self.default_theme else None

    def display(self):
        return self._read().get("display")

    def save_display(self, d):
        mode = d.get("mode") if d.get("mode") in ("radar", "weather") else "radar"
        station = str(d.get("station") or "auto").upper()
        if station != "AUTO" and not re.fullmatch(r"[A-Z]{4}", station):
            raise ValueError("station")
        clean = {"mode": mode, "station": station.lower() if station == "AUTO" else station}
        self._write("display", clean)
        return clean

    def sport(self):
        return self._read().get("sport")

    def save_sport(self, d):
        show = d.get("show") if d.get("show") in ("all", "mine", "soccer", "golf", "rugby", "gaa", "racing") else "all"
        teams = [str(t).strip()[:40] for t in (d.get("teams") or []) if str(t).strip()][:40]
        clean = {"show": show, "teams": teams}
        self._write("sport", clean)
        return clean

    def screen(self):
        return self._read().get("screen")

    def save_screen(self, screen):
        def num(key, lo, hi, default):
            v = float(screen.get(key, default))
            if v != v:  # NaN
                raise ValueError(key)
            return round(min(hi, max(lo, v)), 2)
        clean = {"x": num("x", -15, 15, 0), "y": num("y", -15, 15, 0), "s": num("s", 0.8, 1.15, 1)}
        self._write("screen", clean)
        return clean

    def save_theme(self, theme):
        clean = {
            "preset": str(theme.get("preset", ""))[:32],
            "font": (str(theme["font"])[:32] if theme.get("font") else None),
            "alt": (str(theme["alt"])[:32] if theme.get("alt") else None),
            "l": {str(k)[:16]: v for k, v in (theme.get("l") or {}).items()
                  if isinstance(v, (bool, str)) and len(str(v)) <= 16 and re.fullmatch(r"[a-z]+", str(k))},
        }
        if not re.fullmatch(r"[a-z]+", clean["preset"]):
            raise ValueError("bad preset")
        self._write("theme", clean)
        return clean


class Handler(SimpleHTTPRequestHandler):
    lookup = None
    settings = None
    feed = None
    args = None

    def end_headers(self):
        # always fetch the newest page, map and fonts after an update instead of an old browser copy
        if self.path.startswith("/api/tile/"):
            self.send_header("Cache-Control", "max-age=2592000")
        elif not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *a):  # keep the console quiet apart from errors
        if self.args.verbose:
            super().log_message(fmt, *a)

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_tile(self, z, x, y):
        """Satellite tile, downloaded once and kept in the tile cache."""
        if not (3 <= z <= 15 and x < 2 ** z and y < 2 ** z):
            self.send_error(404)
            return
        cache = Path(self.args.tile_cache) / str(z) / str(x) / f"{y}.jpg"
        if not cache.exists():
            if self.args.no_lookups:
                self.send_error(404)
                return
            req = urllib.request.Request(TILE_URL.format(z=z, x=x, y=y), headers={"User-Agent": USER_AGENT})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    data = r.read()
                if data[:2] != b"\xff\xd8":
                    raise ValueError("not a JPEG")
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(cache)
            except Exception as e:
                self.log_error("tile %s/%s/%s failed: %s", z, x, y, e)
                self.send_error(502)
                return
        data = cache.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Radar-Cache", "1")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        savers = {"/api/theme": ("theme", self.settings.save_theme), "/api/screen": ("screen", self.settings.save_screen),
                  "/api/display": ("display", self.settings.save_display), "/api/sport": ("sport", self.settings.save_sport)}
        if path not in savers:
            self.send_error(404)
            return
        key, save = savers[path]
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("body too large")
            saved = save(json.loads(self.rfile.read(length)))
        except (ValueError, AttributeError, TypeError) as e:
            return self.send_json({"error": f"could not save {key}: {e}"}, 400)
        return self.send_json({key: saved})

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/api/config":
            return self.send_json({"name": self.args.name, "lat": self.args.lat, "lon": self.args.lon,
                                   "poll_seconds": 2 if self.args.source in ("readsb", "hybrid") else self.args.interval,
                                   "source": self.args.source, "theme": self.settings.theme(),
                                   "screen": self.settings.screen(), "display": self.settings.display(),
                                   "sport": self.settings.sport()})
        if path == "/api/aircraft":
            q = urllib.parse.parse_qs(query)
            try:
                lat = float(q["lat"][0]) if "lat" in q else None
                lon = float(q["lon"][0]) if "lon" in q else None
                if (lat is not None and not -85 <= lat <= 85) or (lon is not None and not -180 <= lon <= 180):
                    raise ValueError
            except ValueError:
                return self.send_json({"error": "lat must be -85..85 and lon -180..180"}, 400)
            try:
                return self.send_json(self.feed.get(lat, lon))
            except Exception as e:  # upstream down, network error, bad JSON…
                self.log_error("feed error: %s", e)
                return self.send_json({"error": str(e)}, 502)
        if path == "/api/info":
            q = urllib.parse.parse_qs(query)
            hex_ = (q.get("hex", [""])[0]).strip().lower()
            callsign = "".join(c for c in q.get("callsign", [""])[0].upper() if c.isalnum())[:8]
            if not hex_ or not all(c in "0123456789abcdef~" for c in hex_) or len(hex_) > 7:
                return self.send_json({"error": "hex must be the aircraft's 24-bit ICAO address"}, 400)
            if self.args.no_lookups:
                return self.send_json({"hex": hex_, "callsign": callsign, "aircraft": None, "route": None, "photo": None})
            return self.send_json(self.lookup.info(hex_.lstrip("~"), callsign))
        if path == "/api/sports":
            try:
                days = max(1, min(21, int(urllib.parse.parse_qs(query).get("days", ["10"])[0])))
            except ValueError:
                days = 10
            if self.args.no_lookups:
                return self.send_json({"events": [], "sources": [], "extra_file": False})
            return self.send_json(self.lookup.sports(days))
        if path == "/api/metar":
            ids = [i.strip().upper() for i in urllib.parse.parse_qs(query).get("ids", ["EINN,EIKN"])[0].split(",") if i.strip()]
            if not ids or len(ids) > 8 or not all(re.fullmatch(r"[A-Z]{4}", i) for i in ids):
                return self.send_json({"error": "ids must be up to 8 four-letter ICAO codes, e.g. EINN,EIKN"}, 400)
            if self.args.no_lookups:
                return self.send_json({"metars": []})
            return self.send_json({"metars": self.lookup.metar(ids) or []})
        if path == "/api/trace":
            hex_ = (urllib.parse.parse_qs(query).get("hex", [""])[0]).strip().lower().lstrip("~")
            if not re.fullmatch(r"[0-9a-f]{6}", hex_):
                return self.send_json({"error": "hex must be the aircraft's 24-bit ICAO address"}, 400)
            if self.args.no_lookups:
                return self.send_json({"hex": hex_, "points": []})
            return self.send_json({"hex": hex_, "points": self.lookup.trace(hex_) or []})
        m = re.fullmatch(r"/api/tile/(\d{1,2})/(\d{1,6})/(\d{1,6})", path)
        if m:
            return self.send_tile(*(int(v) for v in m.groups()))
        if path == "/api/track":
            q = urllib.parse.parse_qs(query).get("flight", [""])[0]
            if not re.fullmatch(r"[A-Za-z0-9 ]{3,10}", q or ""):
                return self.send_json({"error": "flight must be a flight number or callsign, e.g. EI105"}, 400)
            if self.args.no_lookups:
                return self.send_json({"error": "lookups are turned off (--no-lookups)"}, 503)
            network = self.feed.online.get("used") or (self.args.online if self.args.source in ("readsb", "hybrid") else self.args.source)
            return self.send_json(self.lookup.track(q, network, self.feed))
        if path.startswith("/fonts/"):
            if not re.fullmatch(r"/fonts/[a-z0-9-]+\.(woff2|css)", path):
                self.send_error(404)
                return
            return super().do_GET()
        if path not in ("/", "/index.html", "/sim.html", "/geo.js"):
            self.send_error(404)
            return
        return super().do_GET()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=SOURCE_CHOICES, default="adsbfi",
                    help="online network, your own receiver (readsb), or both merged (hybrid)")
    ap.add_argument("--online", choices=list(SOURCES), default="adsbfi", help="network used by --source hybrid")
    ap.add_argument("--lat", type=float, default=53.2707, help="centre latitude (default: Galway)")
    ap.add_argument("--lon", type=float, default=-9.0568, help="centre longitude (default: Galway)")
    ap.add_argument("--name", default="Galway", help="label shown on screen")
    ap.add_argument("--radius", type=int, default=100, help="search radius in nm for online sources (max 250)")
    ap.add_argument("--interval", type=float, default=5, help="seconds between upstream fetches")
    ap.add_argument("--readsb-url", default="/run/readsb/aircraft.json",
                    help="readsb/dump1090 aircraft.json: a file path or an http:// URL")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--theme", default="", help="look used until one is chosen on screen, e.g. scope, glass, chart, greenchart, phosphor, amber, devils, minimal")
    ap.add_argument("--settings", default=str(HERE / "settings.json"), help="where looks chosen on screen are saved")
    ap.add_argument("--tile-cache", default=str(Path.home() / ".cache" / "overhead-radar" / "tiles"),
                    help="where downloaded satellite map tiles are kept")
    ap.add_argument("--no-lookups", action="store_true", help="don't look up routes, owners or photos for tapped aircraft")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(line_buffering=True)   # log lines reach journalctl straight away, with the right time

    Handler.args = args
    Handler.feed = Feed(args)
    Handler.lookup = Lookup()
    Handler.settings = Settings(args.settings, args.theme)
    server = ThreadingHTTPServer((args.host, args.port), functools.partial(Handler, directory=str(HERE)))
    print(f"Overhead Radar on http://{args.host}:{args.port}  source={args.source}  centre={args.lat},{args.lon}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
