# Steam Wishlist Explorer

[English](README.md) | [Русский](README.ru.md)

A web page for browsing your Steam wishlist:
sorting, tag filtering, search

![Python](https://img.shields.io/badge/Python-3.8%2B-blue) ![License](https://img.shields.io/badge/License-MIT-green)

<img src="https://github.com/avelender/Steam-wishlist-explorer/blob/main/ss.png">

## Features

- Game list as rows: cover, title, tags, release date, rating, demo availability, discounted price
- Tag panel. The tag list is recalculated on the fly to match the current filters
- Sorting by date added, title, price, discount, rating and release date,
  with a direction toggle
- Search across both titles and tags
- A "Refresh data" button: downloads new games and refreshes entries older than 7 days

## How it works

```
Browser (any device on the home network)
   |  opens the page
   v
Mini server in Python (a single script, standard library only)
   |  serves the page and JSON data
   v
On-disk cache (cache/ folder)  <-->  Steam / SteamSpy (only when the cache lacks data)
```

Only **public** sources are used — the same ones that open in a browser without
logging in. No passwords or authorization:

| Source | What it provides |
|---|---|
| Official Steam API (`IWishlistService/GetWishlist`) | the wishlist |
| Steam store (`api/appdetails`) | title, description, price, discount, screenshot, release date |
| SteamSpy | game tags and review rating |

All responses are saved to disk (the `cache/` folder). The same game is never
requested again until its cache expires — so Steam is not overloaded, and the
page opens instantly after the first load.

## Getting started

Only Python 3 is required (tested on 3.9+).

1. Download the project and go to its folder.
2. Create a `.env` file — you can simply copy the template:

   ```sh
   cp .env.example .env
   ```

3. Open `.env` in any editor and enter the link to **your** Steam profile:

   ```
   STEAM_PROFILE=https://steamcommunity.com/id/your-name
   ```

   Instead of a link, you can specify a SteamID64 (17 digits). The wishlist must
   be set to public in the Steam privacy settings.
4. Run:

   ```sh
   ./start.sh        # or: python3 server.py
   ```

5. Open the address the server prints at startup
   (`http://localhost:8000`; from other devices on the home
   network — `http://<address>:8000`). Stop with Ctrl+C.

Optional `.env` setting: `PORT` — the web server port (8000 by default).

## Project files

| File | What it is |
|---|---|
| `server.py` | The whole server: web, data loading, cache |
| `index.html` | The page (markup, styles, logic — all in one file) |
| `start.sh` | Startup script |
| `.env` | Your settings: Steam profile, port |
| `.env.example` | Settings template |
| `cache/` | Cache: the wishlist and per-game data |

## Limitations

- The wishlist must be **public** in the Steam privacy settings — otherwise the
  API won't return it.
- The first full load of a large wishlist (~1000 games) takes about 40–45 minutes:
  pauses are kept between requests so Steam doesn't block the IP.
  The page keeps working during the load and shows games as they arrive.
  All subsequent runs are instant from the cache.
- Prices are shown in US dollars
- SteamSpy may not know the tags of brand-new games yet — they will appear at the
  next data refresh

## License

[MIT](LICENSE)
