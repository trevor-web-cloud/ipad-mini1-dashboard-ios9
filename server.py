#!/usr/bin/env python3
"""iPad dashboard server: static files + VPN-only photo admin API.

Binds only to the address given (default 127.0.0.1 by default; pass --bind with your LAN/VPN address.
address). Never bind 0.0.0.0: the admin API has no auth beyond the
VPN boundary.
"""
import argparse
import threading
import io
import json
import os
import re
import secrets
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

BASE = os.path.dirname(os.path.abspath(__file__))
PHOTOS = os.path.join(BASE, "photos")
TRASH = os.path.join(BASE, "photos-trash")
DATA_JSON = os.path.join(BASE, "data.json")
MAX_TOTAL = 60 * 1024 * 1024
MAX_FILE = 25 * 1024 * 1024
MAX_FILES = 20
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.(jpg|jpeg|png)$", re.I)
DENY_PREFIXES = ("/photos-trash/", "/server.py", "/update_data.py")
LOCK = threading.Lock()
os.environ.setdefault("TZ", "Asia/Taipei")
if hasattr(time, "tzset"):
    time.tzset()


def photo_names():
    if not os.path.isdir(PHOTOS):
        return []
    return sorted(n for n in os.listdir(PHOTOS) if NAME_RE.match(n))


def refresh_data_json():
    """Update only the photos field of data.json, atomically."""
    with LOCK:
        try:
            with open(DATA_JSON, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
        names = photo_names()
        if names:
            data["photos"] = ["photos/" + n for n in names]
        else:
            data.pop("photos", None)
        tmp = DATA_JSON + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, DATA_JSON)


def process_image(raw):
    """Decode, orient, fit whole photo into 1024x768 with blurred pad,
    strip EXIF by re-encoding. Returns JPEG bytes."""
    im = Image.open(io.BytesIO(raw))
    im.load()
    im = ImageOps.exif_transpose(im).convert("RGB")
    W, H = 1024, 768
    bg = ImageOps.fit(im, (W, H), method=Image.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(24))
    bg = ImageEnhance.Brightness(bg).enhance(0.55)
    fg = im.copy()
    fg.thumbnail((W, H), Image.LANCZOS)
    bg.paste(fg, ((W - fg.width) // 2, (H - fg.height) // 2))
    out = io.BytesIO()
    bg.save(out, "JPEG", quality=82, optimize=True)
    return out.getvalue()


def parse_multipart(body, content_type):
    """Return list of (filename, bytes) for file parts."""
    m = re.search(r"boundary=(.+)$", content_type or "")
    if not m:
        raise ValueError("no boundary")
    boundary = m.group(1).strip().strip('"').encode()
    parts = []
    for chunk in body.split(b"--" + boundary):
        if not chunk or chunk in (b"--", b"--\r\n", b"\r\n"):
            continue
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        if chunk.endswith(b"--"):
            chunk = chunk[:-2]
            if chunk.endswith(b"\r\n"):
                chunk = chunk[:-2]
        head, sep, data = chunk.partition(b"\r\n\r\n")
        if not sep:
            continue
        fm = re.search(rb'filename="([^"]*)"', head)
        if not fm or not fm.group(1):
            continue
        parts.append((fm.group(1).decode("utf-8", "replace"), data))
    return parts


SimpleHTTPRequestHandler.extensions_map[".mobileconfig"] = "application/x-apple-aspen-config"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=BASE, **kw)

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/photos":
            items = []
            for n in photo_names():
                st = os.stat(os.path.join(PHOTOS, n))
                items.append({"name": n, "url": "photos/" + n,
                              "size": st.st_size, "mtime": int(st.st_mtime)})
            return self.send_json({"photos": items})
        if path.startswith(DENY_PREFIXES) or ".bak" in path or "/." in path:
            return self.send_json({"error": "not found"}, 404)
        return super().do_GET()

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_TOTAL:
            return self.send_json({"error": "bad size"}, 413)
        body = self.rfile.read(length)
        if path == "/api/photos/upload":
            return self.handle_upload(body)
        if path == "/api/photos/delete":
            return self.handle_delete(body)
        return self.send_json({"error": "not found"}, 404)

    def handle_upload(self, body):
        try:
            parts = parse_multipart(body, self.headers.get("Content-Type", ""))
        except Exception as e:
            return self.send_json({"error": "parse: %s" % e}, 400)
        if not parts:
            return self.send_json({"error": "no files"}, 400)
        if len(parts) > MAX_FILES:
            return self.send_json({"error": "too many files"}, 400)
        os.makedirs(PHOTOS, exist_ok=True)
        saved, errors = [], []
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for i, (filename, data) in enumerate(parts, 1):
            if len(data) > MAX_FILE:
                errors.append({"file": filename, "error": "over 25MB"})
                continue
            try:
                jpeg = process_image(data)
            except Exception:
                errors.append({"file": filename,
                               "error": "cannot decode (HEIC not supported, use JPG)"})
                continue
            name = "%s-%02d-%s.jpg" % (stamp, i, secrets.token_hex(2))
            with open(os.path.join(PHOTOS, name), "wb") as f:
                f.write(jpeg)
            saved.append(name)
        if saved:
            refresh_data_json()
        code = 200 if saved else 400
        return self.send_json({"saved": saved, "errors": errors,
                               "photos": photo_names()}, code)

    def handle_delete(self, body):
        try:
            name = json.loads(body.decode("utf-8")).get("name", "")
        except Exception:
            return self.send_json({"error": "bad json"}, 400)
        if not NAME_RE.match(name or "") or os.path.basename(name) != name:
            return self.send_json({"error": "bad name"}, 400)
        src = os.path.join(PHOTOS, name)
        if not os.path.isfile(src):
            return self.send_json({"error": "not found"}, 404)
        os.makedirs(TRASH, exist_ok=True)
        dst = os.path.join(TRASH, time.strftime("%Y%m%d-%H%M%S-") + name)
        os.replace(src, dst)
        refresh_data_json()
        return self.send_json({"deleted": name, "photos": photo_names()})


def serve(bind, port):
    # VPN interfaces may come up after this service; retry binding.
    for attempt in range(30):
        try:
            server = ThreadingHTTPServer((bind, port), Handler)
            break
        except OSError:
            if attempt == 29:
                raise
            time.sleep(2)
    print("listening %s:%d dir=%s" % (bind, port, BASE), flush=True)
    server.serve_forever()


def main():
    ap = argparse.ArgumentParser()
    # L2TP (iPad) + AWG (owner devices); never 0.0.0.0.
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8090)
    args = ap.parse_args()
    os.makedirs(PHOTOS, exist_ok=True)
    binds = [b.strip() for b in args.bind.split(",") if b.strip()]
    threads = [threading.Thread(target=serve, args=(b, args.port), daemon=True)
               for b in binds]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
