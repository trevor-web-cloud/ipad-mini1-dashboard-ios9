#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""產生 iPad mini 儀表板 data.json：天氣、台股收盤（皆由 config.json 設定）。
用法：python3 update_data.py（在 dashboard.html 同目錄執行，或以 DATA_JSON 指定輸出路徑）
排程建議：每 10 分鐘跑一次（cron）。任一來源失敗時該區塊保留舊值或省略，不整體中止。
"""
import json
import socket
import struct
import time
import os
import re
import shutil
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("DATA_JSON", os.path.join(HERE, "data.json"))
def _load_config():
    path = os.environ.get("DASH_CONFIG", os.path.join(HERE, "config.json"))
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


CFG = _load_config()
TAIPEI = timezone(timedelta(hours=CFG.get("utc_offset_hours", 8)))
HOME = CFG.get("weather_home", {"label": "台北", "lat": 25.033, "lon": 121.565})
DETAIL = CFG.get("weather_detail", {"label": "台中", "lat": 24.147, "lon": 120.673})
STOCK_CODES = CFG.get("stock_codes", ["0050", "2330"])
MC_HOSTS = CFG.get("minecraft_hosts", [])
MC_LOCAL = CFG.get("minecraft_local", False)
HOST_STATUS_URL = CFG.get("host_status_url", "")


def fetch_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def weather_open_meteo(lat, lon):
    url = (
        "https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
        "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
        "&timezone=Asia%%2FTaipei&forecast_days=1" % (lat, lon)
    )
    d = fetch_json(url)
    cur, day = d["current"], d["daily"]
    return {
        "temp": cur["temperature_2m"],
        "code": cur["weather_code"],
        "humidity": cur.get("relative_humidity_2m"),
        "wind": cur.get("wind_speed_10m"),
        "hi": day["temperature_2m_max"][0],
        "lo": day["temperature_2m_min"][0],
        "rain": day["precipitation_probability_max"][0],
    }


def weather_wttr(lat, lon):
    d = fetch_json("https://wttr.in/%s,%s?format=j1" % (lat, lon))
    c, w = d["current_condition"][0], d["weather"][0]
    return {
        "temp": float(c["temp_C"]),
        "code": 2,
        "humidity": int(c["humidity"]),
        "wind": float(c["windspeedKmph"]),
        "hi": float(w["maxtempC"]),
        "lo": float(w["mintempC"]),
        "rain": None,
    }


def stocks():
    d = fetch_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
    out, date = [], None
    for r in d:
        if r.get("Code") in STOCK_CODES:
            out.append({
                "code": r["Code"],
                "name": r["Name"],
                "close": r["ClosingPrice"],
                "change": float(r["Change"]),
            })
            raw = r.get("Date", "")  # 民國年 YYYMMDD，如 1151211
            if len(raw) == 7:
                date = "%d-%s-%s" % (int(raw[:3]) + 1911, raw[3:5], raw[5:7])
    out.sort(key=lambda s: s["code"])
    return out, date


def _varint(n):
    out = b""
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out += bytes([b | 0x80])
        else:
            out += bytes([b])
            return out


def _read_varint(sock):
    result = 0
    shift = 0
    while True:
        chunk = sock.recv(1)
        if not chunk:
            raise ConnectionError("eof")
        b = chunk[0]
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result
        shift += 7


def mc_ping(host, port=25565, timeout=3):
    """Minecraft Java Server List Ping：線上狀態、玩家數、名單、版本、延遲。"""
    start = time.time()
    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        addr = host.encode()
        handshake = (b"\x00" + _varint(767) + _varint(len(addr)) + addr
                     + struct.pack(">H", port) + _varint(1))
        s.sendall(_varint(len(handshake)) + handshake)
        s.sendall(_varint(1) + b"\x00")
        _read_varint(s)  # packet length
        _read_varint(s)  # packet id
        strlen = _read_varint(s)
        data = b""
        while len(data) < strlen:
            chunk = s.recv(min(4096, strlen - len(data)))
            if not chunk:
                break
            data += chunk
        info = json.loads(data.decode("utf-8"))
    players = info.get("players", {})
    sample = players.get("sample") or []
    return {
        "online": True,
        "players": players.get("online", 0),
        "max": players.get("max", 0),
        "names": [pl.get("name", "") for pl in sample],
        "version": (info.get("version") or {}).get("name", ""),
        "latency": int((time.time() - start) * 1000),
    }


def minecraft():
    main = {"online": False}
    for host in MC_HOSTS:
        try:
            main = mc_ping(host)
            break
        except Exception:
            continue
    sub = {"online": False}
    if MC_LOCAL:
        try:
            sub = mc_ping("127.0.0.1")
        except Exception:
            pass
    return {"main": main, "sub": sub}


def _cpu_percent():
    def read():
        with open("/proc/stat") as f:
            vals = [int(x) for x in f.readline().split()[1:]]
        return sum(vals), vals[3] + vals[4]
    t1, i1 = read()
    time.sleep(0.3)
    t2, i2 = read()
    dt, di = t2 - t1, i2 - i1
    return round(100 * (1 - di / dt)) if dt else 0


def _local_status():
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0])
    total_gb = mem["MemTotal"] / 1048576
    avail_gb = mem["MemAvailable"] / 1048576
    du = shutil.disk_usage("/")
    with open("/proc/uptime") as f:
        up = float(f.read().split()[0])
    return {
        "online": True,
        "cpu": _cpu_percent(),
        "load": round(os.getloadavg()[0], 2),
        "mem_used": round(total_gb - avail_gb, 1),
        "mem_total": round(total_gb, 1),
        "disk_pct": round(100 * du.used / du.total),
        "uptime_h": int(up // 3600),
    }


def hosts():
    main = {"online": False}
    if HOST_STATUS_URL:
        try:
            main = fetch_json(HOST_STATUS_URL, timeout=4)
        except Exception:
            pass
    sub = {"online": False}
    try:
        sub = _local_status()
    except Exception:
        pass
    return {"main": main, "sub": sub}



def main():
    now = datetime.now(TAIPEI)
    data = {"updated": now.strftime("%Y-%m-%d %H:%M")}
    data["weather_label"] = HOME.get("label", "")
    data["weather_detail_label"] = DETAIL.get("label", "")
    for key, lat, lon in (("weather", HOME["lat"], HOME["lon"]),
                          ("weather_detail", DETAIL["lat"], DETAIL["lon"])):
        try:
            data[key] = weather_open_meteo(lat, lon)
        except Exception:
            try:
                data[key] = weather_wttr(lat, lon)
            except Exception as e:
                print(key, "failed:", e, file=sys.stderr)
    try:
        s, sd = stocks()
        if s:
            data["stocks"] = s
            data["stockDate"] = sd
    except Exception as e:
        print("stocks failed:", e, file=sys.stderr)
    try:
        data["minecraft"] = minecraft()
    except Exception as e:
        print("minecraft failed:", e, file=sys.stderr)
    try:
        data["hosts"] = hosts()
    except Exception as e:
        print("hosts failed:", e, file=sys.stderr)
    try:
        with open(os.path.join(HERE, "commute.json"), encoding="utf-8") as fh:
            data["commute"] = json.load(fh)
    except Exception:
        pass
    try:
        photos_dir = os.path.join(HERE, "photos")
        names = sorted(n for n in os.listdir(photos_dir)
                       if n.lower().endswith((".jpg", ".jpeg", ".png")))
        if names:
            data["photos"] = ["photos/" + n for n in names]
    except Exception:
        pass
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("wrote", OUT)
    print(json.dumps(data, ensure_ascii=False))


if __name__ == "__main__":
    main()
