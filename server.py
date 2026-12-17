#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Steam Wishlist Explorer — a mini-server for browsing your Steam wishlist.

Run:        python3 server.py
Page:       http://<machine-address>:8000  (or http://localhost:8000 locally)
Stop:       Ctrl+C

Uses only the Python standard library — nothing to install.
Steam profile and port are configured in the .env file next to the script
(see .env.example for a template).
Data comes from public sources (no login or password):
  - official Steam API: the wishlist;
  - Steam store: title, prices, dates, genres;
  - SteamSpy: game tags and reviews.
Everything is downloaded once and stored in the cache/ folder, so Steam is
not hit with repeated requests.
"""

import json
import os
import re
import socket
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

# ------------------------- settings -------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def load_env(path):
    """Reads a simple .env file: KEY=value lines, # lines are comments."""
    env = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                env[key.strip()] = val.strip().strip('"').strip("'")
    return env


ENV = load_env(os.path.join(BASE_DIR, ".env"))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
REQUEST_TIMEOUT = 20                 # network request timeout, sec

CACHE_DIR = os.path.join(BASE_DIR, "cache")
GAMES_DIR = os.path.join(CACHE_DIR, "games")
WISHLIST_FILE = os.path.join(CACHE_DIR, "wishlist.json")
INDEX_FILE = os.path.join(BASE_DIR, "index.html")


def resolve_steamid(value):
    """Accepts a SteamID64 or a profile link, returns the SteamID64."""
    value = (value or "").strip()
    if not value:
        return None
    m = re.search(r"steamcommunity\.com/(?:id|profiles)/([^/?#\s]+)", value)
    name = m.group(1) if m else value
    if re.fullmatch(r"\d{17}", name):
        return name
    # a vanity name (steamcommunity.com/id/name) — ask Steam which numeric
    # ID it maps to (with retries — Steam sometimes rate-limits)
    for attempt in range(3):
        try:
            req = Request("https://steamcommunity.com/id/%s/?xml=1" % name,
                          headers={"User-Agent": UA})
            with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                page = resp.read().decode("utf-8", "replace")
            m = re.search(r"<steamID64>(\d{17})</steamID64>", page)
            if m:
                return m.group(1)
        except Exception as exc:
            print("Failed to resolve the SteamID (attempt %d of 3): %s" % (attempt + 1, exc))
        time.sleep(2)
    return None


STEAMID = None  # resolved in main() — importing the module must not touch the network
try:
    PORT = int(ENV.get("PORT", "8000"))  # web server port
except ValueError:
    PORT = 8000
    print("Invalid PORT in .env — falling back to 8000")
DETAILS_TTL = 7 * 24 * 60 * 60       # game data is considered stale after 7 days
DETAILS_DELAY = 1.6                  # pause between Steam requests, sec (anti-block)
STEAMSPY_DELAY = 1.1                 # pause before a tags request, sec

# ------------------------- state -------------------------

GAMES = {}     # appid -> game data
WISHLIST = []  # the wishlist: [{appid, priority, date_added}]


class SyncState:
    def __init__(self):
        self.lock = threading.Lock()
        self.running = False
        self.done = 0
        self.total = 0
        self.failed = 0
        self.error = None


SYNC = SyncState()

# ------------------------- helpers -------------------------


def log(message):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), message), flush=True)


def http_get_json(url, retries=2):
    """GET a URL and parse the response as JSON. A couple of retries on failure."""
    last_error = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers={
                "User-Agent": UA,
                "Accept-Language": "en-US,en;q=0.9",
            })
            with urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # network, timeout, malformed response
            last_error = exc
            if attempt < retries:
                time.sleep(2 + 2 * attempt)
    raise last_error


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def default_header(appid):
    return ("https://shared.akamai.steamstatic.com/store_item_assets/"
            "steam/apps/%d/header.jpg" % appid)


STEAMID_CACHE = os.path.join(CACHE_DIR, "steamid.txt")


def cached_steamid(profile):
    """ID resolved earlier for this exact profile value, or None."""
    try:
        with open(STEAMID_CACHE, "r", encoding="utf-8") as f:
            saved_profile, saved_id = f.read().strip().split("|", 1)
        return saved_id if saved_profile == (profile or "").strip() else None
    except Exception:
        return None


def save_steamid_cache(profile, steamid):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(STEAMID_CACHE, "w", encoding="utf-8") as f:
            f.write("%s|%s" % ((profile or "").strip(), steamid))
    except Exception:
        pass

# ------------------------- data sources -------------------------


def fetch_wishlist_items():
    url = "https://api.steampowered.com/IWishlistService/GetWishlist/v1/?steamid=" + STEAMID
    data = http_get_json(url)
    items = (data or {}).get("response", {}).get("items", [])
    return [{
        "appid": it["appid"],
        "priority": it.get("priority", 0),
        "date_added": it.get("date_added", 0),
    } for it in items]


def _appdetails_once(appid, url):
    try:
        data = http_get_json(url)
    except Exception:
        return None
    if not data:
        return None
    entry = data.get(str(appid)) or {}
    return entry.get("data") if entry.get("success") else None


def fetch_details(appid):
    """Game details from the Steam store.

    Prices are always requested in US dollars (cc=us) so every game has
    the same currency: Steam only returns ruble prices for some games.
    None — if the game is unavailable at all.
    """
    url = "https://store.steampowered.com/api/appdetails?appids=%d&l=english&cc=us" % appid
    data = _appdetails_once(appid, url)
    if data is None:
        # retry in case of a transient failure: otherwise it is easy to
        # mistake a hiccup for a block
        time.sleep(2.0)
        data = _appdetails_once(appid, url)
    if data is None:
        return None

    price = data.get("price_overview") or {}
    release_date = (data.get("release_date") or {}).get("date")
    return {
        "name": data.get("name"),
        "is_free": bool(data.get("is_free")),
        "price_final": price.get("final", 0),
        "price_initial": price.get("initial", 0),
        "price_formatted": price.get("final_formatted"),
        "price_initial_formatted": price.get("initial_formatted"),
        "discount": price.get("discount_percent", 0) or 0,
        "currency": price.get("currency"),
        "release_date": release_date,
        "release_ts": parse_release_ts(release_date),
        "has_demo": bool(data.get("demos")),
        "coming_soon": bool((data.get("release_date") or {}).get("coming_soon")),
        "genres": [g.get("description") for g in data.get("genres", []) if g.get("description")],
        "image": data.get("header_image") or default_header(appid),
    }


def fetch_steamspy(appid):
    """Tags and review stats from SteamSpy. None — if the game is unknown there."""
    url = "https://steamspy.com/api.php?request=appdetails&appid=%d" % appid
    try:
        data = http_get_json(url)
    except Exception as exc:
        log("SteamSpy did not respond for %d: %s" % (appid, exc))
        return None
    if not data or not data.get("name"):
        return None
    tags = data.get("tags") or {}
    names = sorted(tags, key=lambda t: (-tags[t], t))
    positive = data.get("positive") or 0
    negative = data.get("negative") or 0
    return {"name": data["name"], "tags": names,
            "positive": positive, "negative": negative}

# ------------------------- date parsing -------------------------

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
    # Russian names — for entries saved to the cache earlier
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "май": 5, "мая": 5,
    "июн": 6, "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}


def parse_release_ts(text):
    """Release date text -> timestamp (for sorting). None if unrecognized.

    Understands both the current English format ("Jun 12, 2023") and the
    older Russian one ("12 июн. 2023") still present in old cache entries.
    """
    if not text:
        return None
    s = re.sub(r"\s+", " ", text.strip().lower().replace(".", " ").replace(",", " ")).strip()
    s = re.sub(r"\s*г$", "", s).strip()  # trailing «2007 г.» in old entries
    m = re.match(r"^(\d{1,2}) ([a-zа-яё]+) (\d{4})$", s)       # 12 jun 2023
    if m:
        day, mon, year = m.group(1), m.group(2), m.group(3)
    else:
        m = re.match(r"^([a-zа-яё]+) (\d{1,2}) (\d{4})$", s)   # jun 12 2023
        if m:
            day, mon, year = m.group(2), m.group(1), m.group(3)
        else:
            m = re.match(r"^(\d{4})$", s)                      # 2007
            if not m:
                return None
            day, mon, year = None, None, m.group(1)
    try:
        if day is None:
            return int(datetime(int(year), 1, 1).timestamp())
        month = _MONTHS.get(mon[:3])
        if not month:
            return None
        return int(datetime(int(year), month, int(day)).timestamp())
    except ValueError:
        return None

# ------------------------- single game loading -------------------------


def fetch_game(appid):
    """Collects all data for one game and returns a record for the cache."""
    rec = {"appid": appid, "fetched_at": int(time.time())}

    details = fetch_details(appid)
    if details:
        rec.update(details)
        rec["details_ok"] = True
    else:
        rec["details_ok"] = False

    time.sleep(STEAMSPY_DELAY)
    spy = fetch_steamspy(appid)
    if spy:
        rec.setdefault("name", spy["name"])
        rec["tags"] = spy["tags"]
        rec["review_positive"] = spy["positive"]
        rec["review_negative"] = spy["negative"]
        total = spy["positive"] + spy["negative"]
        rec["review_count"] = total
        rec["review_percent"] = round(100 * spy["positive"] / total) if total else None
    else:
        rec.setdefault("name", None)
        rec["tags"] = []
    return rec

# ------------------------- background refresh -------------------------


def sync_worker(refetch_stale):
    global WISHLIST
    try:
        try:
            WISHLIST = fetch_wishlist_items()
            save_json(WISHLIST_FILE, WISHLIST)
            log("Wishlist fetched: %d games" % len(WISHLIST))
        except Exception as exc:
            with SYNC.lock:
                SYNC.error = "Failed to fetch the wishlist: %s" % exc
            if not WISHLIST:
                return
            log("Using the saved wishlist (%d games): %s" % (len(WISHLIST), exc))

        now = int(time.time())
        with SYNC.lock:
            known = dict(GAMES)
        full_queue = []     # games missing from the cache (or stale) — full load
        reprice_queue = []  # games priced in another currency — refresh details only
        for it in WISHLIST:
            appid = it["appid"]
            rec = known.get(appid)
            if rec is None or (
                refetch_stale and now - rec.get("fetched_at", 0) > DETAILS_TTL):
                full_queue.append(appid)
            elif rec.get("currency") not in (None, "USD"):
                reprice_queue.append(appid)
            elif not rec.get("tags"):
                # the game has no tags yet (SteamSpy adds them to new games
                # with a delay) — try again on every refresh
                full_queue.append(appid)
            elif "has_demo" not in rec:
                # one-time catch-up: entries saved before the demo field
                # was introduced get fresh details on the next refresh
                full_queue.append(appid)

        total = len(full_queue) + len(reprice_queue)
        with SYNC.lock:
            SYNC.total = total
            SYNC.done = 0
            SYNC.failed = 0
            SYNC.error = None
            SYNC.running = True

        if not total:
            log("All games are already cached — no refresh needed")
            return

        log("Full load: %d games, price refresh: %d games" %
            (len(full_queue), len(reprice_queue)))

        index = 0
        for appid in full_queue:
            index += 1
            try:
                rec = fetch_game(appid)
                with SYNC.lock:
                    GAMES[appid] = rec
                save_json(os.path.join(GAMES_DIR, "%d.json" % appid), rec)
            except Exception as exc:
                with SYNC.lock:
                    SYNC.failed += 1
                log("Failed to load %d: %s" % (appid, exc))
            with SYNC.lock:
                SYNC.done += 1
            if index % 25 == 0:
                log("Progress: %d of %d" % (index, total))
            time.sleep(DETAILS_DELAY)

        # Older downloads may have a price in another currency —
        # re-fetch details only, tags and reviews stay from the cache.
        for appid in reprice_queue:
            index += 1
            try:
                with SYNC.lock:
                    rec = GAMES.get(appid)
                if rec is not None:
                    details = fetch_details(appid)
                    if details:
                        rec.update(details)
                        rec["fetched_at"] = int(time.time())
                        rec.pop("region_locked", None)
                        with SYNC.lock:
                            GAMES[appid] = rec
                        save_json(os.path.join(GAMES_DIR, "%d.json" % appid), rec)
            except Exception as exc:
                with SYNC.lock:
                    SYNC.failed += 1
                log("Failed to refresh price for %d: %s" % (appid, exc))
            with SYNC.lock:
                SYNC.done += 1
            if index % 25 == 0:
                log("Progress: %d of %d" % (index, total))
            time.sleep(DETAILS_DELAY)
    finally:
        with SYNC.lock:
            SYNC.running = False
        log("Refresh finished")


def start_sync(refetch_stale=False):
    with SYNC.lock:
        if SYNC.running:
            return False
        SYNC.running = True
    threading.Thread(target=sync_worker, args=(refetch_stale,), daemon=True).start()
    return True

# ------------------------- cache -------------------------


def load_cache():
    global WISHLIST
    if os.path.exists(WISHLIST_FILE):
        try:
            WISHLIST = load_json(WISHLIST_FILE) or []
            log("Wishlist cache: %d games" % len(WISHLIST))
        except Exception as exc:
            log("Failed to read the wishlist cache: %s" % exc)
    if os.path.isdir(GAMES_DIR):
        for name in os.listdir(GAMES_DIR):
            if not name.endswith(".json"):
                continue
            try:
                rec = load_json(os.path.join(GAMES_DIR, name))
                if rec and rec.get("appid"):
                    # older cache entries have no release_ts — restore it
                    # from the saved date text
                    if rec.get("release_ts") is None and rec.get("release_date"):
                        rec["release_ts"] = parse_release_ts(rec["release_date"])
                    GAMES[rec["appid"]] = rec
            except Exception as exc:
                log("Skipping broken cache file %s: %s" % (name, exc))
        log("Games cache: %d records" % len(GAMES))

# ------------------------- web server -------------------------


def build_api_response():
    with SYNC.lock:
        sync = {
            "running": SYNC.running,
            "done": SYNC.done,
            "total": SYNC.total,
            "failed": SYNC.failed,
            "error": SYNC.error,
        }
        items = list(WISHLIST)
        games_map = dict(GAMES)
    games = []
    for it in items:
        game = {
            "appid": it["appid"],
            "priority": it.get("priority", 0),
            "date_added": it.get("date_added", 0),
        }
        rec = games_map.get(it["appid"])
        if rec:
            game.update(rec)
            game["pending"] = False
        else:
            game["pending"] = True
        games.append(game)
    return {"sync": sync, "games": games}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            try:
                with open(INDEX_FILE, "rb") as f:
                    body = f.read()
                self._send(200, body, "text/html; charset=utf-8")
            except OSError:
                self._send(500, b'{"error":"index.html not found"}')
        elif path == "/api/wishlist":
            body = json.dumps(build_api_response(), ensure_ascii=False).encode("utf-8")
            self._send(200, body)
        else:
            self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/refresh":
            started = start_sync(refetch_stale=True)
            body = json.dumps({"started": started}, ensure_ascii=False).encode("utf-8")
            self._send(200, body)
        else:
            self._send(404, b'{"error":"not found"}')

    def log_message(self, fmt, *args):
        pass  # keep the console clean of page requests


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return None


def main():
    global STEAMID
    profile = ENV.get("STEAM_PROFILE")
    STEAMID = resolve_steamid(profile)
    if not STEAMID:
        # Steam is unreachable or rate-limiting — fall back to the ID
        # resolved on one of the previous runs
        STEAMID = cached_steamid(profile)
        if STEAMID:
            log("Steam is unreachable — using the previously resolved profile ID")
    if not STEAMID:
        print("Steam profile is not set.")
        print("Create a .env file next to server.py with the line:")
        print('  STEAM_PROFILE=https://steamcommunity.com/id/your-name')
        print("See .env.example for a template")
        return
    save_steamid_cache(profile, STEAMID)

    os.makedirs(GAMES_DIR, exist_ok=True)
    load_cache()
    start_sync(refetch_stale=False)

    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print("=" * 46)
    print("Steam Wishlist Explorer")
    print("  profile:          steamcommunity.com/profiles/%s" % STEAMID)
    print("  on this machine:  http://localhost:%d" % PORT)
    ip = lan_ip()
    if ip:
        print("  on the home network:  http://%s:%d" % (ip, PORT))
    print("  stop: Ctrl+C")
    print("=" * 46, flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
