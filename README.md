# iPad Mini 1 Dashboard (iOS 9.3.5)

**Built specifically for the iPad mini 1st generation** — the model capped at
**iOS 9.3.5** (Safari 9, 1024x768 non-Retina). Modern dashboard apps require
iOS 12+, so this project is pure ES5 with no build step and no dependencies,
served by a small Python server on your LAN or VPN.

Turn that old iPad mini 1 into an always-on information screen with a
cinematic photo carousel.

- 2x2 cards: Taiwan stock closes, weather detail, commute, host status
- Alternates full-screen: dashboard 20 s, then one photo 12 s with a slow
  Ken Burns pan/zoom, tap to advance
- Pure ES5 front end, no build step, no external dependencies
- Python 3 server with a photo admin page (upload auto-resizes to 1024x768,
  strips EXIF, delete moves to trash)

## Quick start (home LAN)

1. Copy `config.example.json` to `config.json` and edit: weather locations
   (label + lat/lon), stock codes, optional Minecraft/host-status sources.
2. Generate data: `python3 update_data.py` (schedule every 10 min via cron).
3. Serve on your LAN address only:
   `python3 server.py --bind 192.168.1.10 --port 8090`
4. On the iPad, open `http://192.168.1.10:8090/dashboard.html`, then
   "Add to Home Screen" for true full screen. Guided Access locks it in.
5. Manage photos from your phone: `http://192.168.1.10:8090/photos-admin.html`

## Remote / VPN deployment

The same server can run on a VPS and bind only to a VPN address
(pass that VPN address to `--bind`). Old iPads support the built-in L2TP/IPsec client;
enable "Send All Traffic" so the dashboard address routes into the tunnel.

## Security warning

The photo admin page has **no login**. Never bind to `0.0.0.0` or expose the
port to the public internet. LAN or VPN addresses only.

## Data sources

Weather: Open-Meteo (fallback wttr.in). Stocks: TWSE OpenAPI daily closes.
Commute card reads an optional `commute.json` you produce yourself:
`{"outbound": {"date": "2026-01-01", "route": "Route A", "minutes": 40,
"other_route": "Route B", "other_minutes": 50, "eta": "07:30"}, "return": {...}}`

## License

MIT
