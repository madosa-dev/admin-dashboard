"""Internet-Qualität: regelmäßiger Speedtest, Erreichbarkeits-Prüfung jede Minute
(erkennt Ausfälle) und Verbindungsereignisse der FRITZ!Box – als Verlauf und Bericht.

Speedtest über speed.cloudflare.com (4 parallele Verbindungen). Ein Test lädt
ca. 100 MB herunter und 20 MB hoch.
"""

from __future__ import annotations

import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import integrations, storage
from ...charts import line_chart
from ...integrations import IntegrationError, notify
from .. import Tool

bp = Blueprint("internet", __name__)
STORE, PROBE = "internet", "internet_probe"
DEFAULTS = {"booked_down": 0, "booked_up": 0, "interval_h": 6, "tests": [], "reconnects": [], "enabled": True}
PROBE_DEFAULTS = {"fails": 0, "outage_start": None, "outages": [], "hourly": [], "last_ok": None}
CF = os.environ.get("SPEEDTEST_URL", "https://speed.cloudflare.com")
TARGETS = [("1.1.1.1", 443), ("8.8.8.8", 53), ("9.9.9.9", 443)]
KEEP_DAYS = 90
_test_lock = threading.Lock()


# --- Messungen ----------------------------------------------------------------

def _fetch(url: str, data: bytes | None = None, timeout: int = 30) -> int:
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"User-Agent": "admin-dashboard-speedtest/0.4"})
    n = 0
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while chunk := r.read(65536):
            n += len(chunk)
    return n


def speedtest() -> dict:
    res = {"ts": int(time.time()), "down": None, "up": None, "ping": None, "error": None}
    try:
        # Ping = reine TCP-Verbindungszeit zum Messserver (ohne TLS-Aufbau), bester von 5
        u = urllib.parse.urlparse(CF)
        pings = []
        for _ in range(5):
            t = time.perf_counter()
            with socket.create_connection((u.hostname, u.port or (443 if u.scheme == "https" else 80)), timeout=5):
                pings.append((time.perf_counter() - t) * 1000)
        res["ping"] = round(min(pings), 1)
        with ThreadPoolExecutor(4) as ex:
            t = time.perf_counter()
            total = sum(ex.map(lambda _: _fetch(f"{CF}/__down?bytes=25000000", timeout=60), range(4)))
            res["down"] = round(total * 8 / (time.perf_counter() - t) / 1e6, 1)
        payload = b"0" * 5_000_000
        with ThreadPoolExecutor(4) as ex:
            t = time.perf_counter()
            list(ex.map(lambda _: _fetch(f"{CF}/__up", data=payload, timeout=60), range(4)))
            res["up"] = round(len(payload) * 4 * 8 / (time.perf_counter() - t) / 1e6, 1)
    except Exception as e:  # noqa: BLE001
        res["error"] = str(getattr(e, "reason", e))[:200]
    return res


def run_speedtest() -> dict:
    with _test_lock:
        r = speedtest()
        s = storage.load(STORE, DEFAULTS)
        s["tests"].append(r)
        cutoff = time.time() - KEEP_DAYS * 86400
        s["tests"] = [t for t in s["tests"] if t["ts"] >= cutoff]
        storage.save(STORE, s)
    return r


def probe_once() -> float | None:
    for host, port in TARGETS:
        t = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=3):
                return (time.perf_counter() - t) * 1000
        except OSError:
            continue
    return None


def probe_job() -> None:
    """Jede Minute: erreichbar? Ausfälle als Ereignis, Latenz stündlich gemittelt."""
    ms = probe_once()
    p = storage.load(PROBE, PROBE_DEFAULTS)
    now = int(time.time())
    hour = now - now % 3600
    if ms is None:
        p["fails"] += 1
        if p["fails"] >= 2 and not p["outage_start"]:
            p["outage_start"] = (p["last_ok"] or now - 120) + 60
    else:
        if p["outage_start"]:
            dur = now - p["outage_start"]
            p["outages"].append({"start": p["outage_start"], "end": now})
            p["outage_start"] = None
            if integrations.configured("notify"):
                notify.send("Internet", f"🌐 Das Internet war ca. {max(1, dur // 60)} Minuten weg "
                            f"({datetime.fromtimestamp(now - dur):%d.%m. %H:%M}–{datetime.fromtimestamp(now):%H:%M}).",
                            tags=["globe_with_meridians"])
        p["fails"], p["last_ok"] = 0, now
        if p["hourly"] and p["hourly"][-1][0] == hour:
            h = p["hourly"][-1]
            h[1], h[2], h[3] = h[1] + ms, max(h[2], ms), h[3] + 1
        else:
            p["hourly"].append([hour, ms, ms, 1])
    cutoff = now - KEEP_DAYS * 86400
    p["hourly"] = [h for h in p["hourly"] if h[0] >= cutoff][-24 * 31:]
    p["outages"] = [o for o in p["outages"] if o["end"] >= cutoff]
    storage.save(PROBE, p)


def collect_reconnects(s: dict) -> None:
    """Verbindungsereignisse aus dem Ereignisprotokoll der FRITZ!Box übernehmen."""
    if not integrations.configured("fritzbox"):
        return
    try:
        log = integrations.fritzbox().device_log()
    except IntegrationError:
        return
    known = {r["text"] for r in s["reconnects"]}
    pat = re.compile(r"^(\d\d\.\d\d\.\d\d \d\d:\d\d:\d\d) (.*(Internetverbindung|Zwangstrennung|DOCSIS|Kabel-|"
                     r"Verbindung zum Internet|PPP|DSL).*)$")
    for line in log:
        m = pat.match(line.strip())
        if m and line.strip() not in known:
            try:
                ts = int(datetime.strptime(m[1], "%d.%m.%y %H:%M:%S").timestamp())
            except ValueError:
                continue
            s["reconnects"].append({"ts": ts, "text": line.strip(), "msg": m[2]})
    s["reconnects"] = sorted(s["reconnects"], key=lambda r: r["ts"])[-200:]


def speed_job() -> None:
    """Alle 15 Min aufgerufen: Ereignisse sammeln; Speedtest, wenn fällig."""
    s = storage.load(STORE, DEFAULTS)
    collect_reconnects(s)
    storage.save(STORE, s)
    last = s["tests"][-1]["ts"] if s["tests"] else 0
    if s["enabled"] and time.time() - last >= s["interval_h"] * 3600:
        run_speedtest()


# --- Auswertung ---------------------------------------------------------------

def stats(s: dict, days: int = 30) -> dict:
    cutoff = time.time() - days * 86400
    tests = [t for t in s["tests"] if t["ts"] >= cutoff]
    ok = [t for t in tests if t["down"] is not None]
    out = {"count": len(tests), "failed": len(tests) - len(ok)}
    for k in ("down", "up", "ping"):
        vals = [t[k] for t in ok if t[k] is not None]
        out[k] = {"avg": sum(vals) / len(vals), "min": min(vals), "max": max(vals)} if vals else None
    bd = s.get("booked_down") or 0
    if bd and ok:
        out["below90"] = sum(1 for t in ok if t["down"] < 0.9 * bd)
        out["below50"] = sum(1 for t in ok if t["down"] < 0.5 * bd)
        out["pct_of_booked"] = out["down"]["avg"] / bd * 100
    return out


def summary() -> str | tuple[str, str]:
    s = storage.load(STORE, DEFAULTS)
    p = storage.load(PROBE, PROBE_DEFAULTS)
    if p.get("outage_start"):
        return "Gerade kein Internet", "err"
    if not s["tests"]:
        return "Noch keine Messung"
    t = s["tests"][-1]
    if t["down"] is None:
        return "Letzte Messung fehlgeschlagen", "warn"
    num = lambda v: f"{v:.0f}" if isinstance(v, (int, float)) else "–"   # Upload/Ping können einzeln fehlschlagen
    return f"↓ {num(t['down'])} · ↑ {num(t.get('up'))} Mbit/s · {num(t.get('ping'))} ms"


@bp.route("/")
def index():
    s = storage.load(STORE, DEFAULTS)
    p = storage.load(PROBE, PROBE_DEFAULTS)
    days = request.args.get("days", "30")
    days = max(1, min(365, int(days))) if days.isdigit() else 30
    cutoff = time.time() - days * 86400
    tests = [t for t in s["tests"] if t["ts"] >= cutoff]
    charts = {
        "down": line_chart([(t["ts"], t["down"]) for t in tests], "Mbit/s", s["booked_down"] or None,
                           f"gebucht {s['booked_down']}" if s["booked_down"] else ""),
        "up": line_chart([(t["ts"], t["up"]) for t in tests], "Mbit/s", s["booked_up"] or None,
                         f"gebucht {s['booked_up']}" if s["booked_up"] else ""),
        "ping": line_chart([(h[0], h[1] / h[3]) for h in p["hourly"] if h[0] >= cutoff], "ms", fmt="{:.0f}"),
    }
    outages = [o for o in p["outages"] if o["end"] >= cutoff][::-1]
    return render_template("internet/index.html", s=s, p=p, tests=tests[::-1][:60], charts=charts,
                           st=stats(s, days), days=days, outages=outages,
                           reconnects=[r for r in s["reconnects"] if r["ts"] >= cutoff][::-1],
                           report=request.args.get("report") == "1")


@bp.route("/run", methods=["POST"])
def run_now():
    r = run_speedtest()
    if r["error"]:
        flash(f"Speedtest fehlgeschlagen: {r['error']}", "error")
    else:
        flash(f"↓ {r['down']} Mbit/s · ↑ {r['up']} Mbit/s · Ping {r['ping']} ms", "ok")
    return redirect(url_for(".index"))


@bp.route("/settings", methods=["POST"])
def save_settings():
    s = storage.load(STORE, DEFAULTS)
    f = request.form
    try:
        s["booked_down"] = max(0, int(f.get("booked_down") or 0))
        s["booked_up"] = max(0, int(f.get("booked_up") or 0))
        s["interval_h"] = min(24, max(1, int(f.get("interval_h") or 6)))
    except ValueError:
        flash("Bitte ganze Zahlen eingeben.", "error")
        return redirect(url_for(".index"))
    s["enabled"] = f.get("enabled") == "1"
    storage.save(STORE, s)
    flash("Gespeichert.", "ok")
    return redirect(url_for(".index"))


TOOL = Tool(
    slug="internet", name="Internet", icon="📈", blueprint=bp, endpoint="internet.index", summary=summary,
    description="Speedtest-Verlauf, Ausfälle und Verbindungsabbrüche – mit Bericht für Reklamationen beim Anbieter.",
    jobs=[("probe", 60, probe_job), ("speed", 900, speed_job)],
    about="Misst alle paar Stunden die Geschwindigkeit deines Anschlusses und prüft jede Minute, ob das Internet erreichbar ist. "
          "Daraus entstehen Diagramme, eine Liste der Ausfälle und ein Bericht, den du deinem Anbieter bei einer Reklamation "
          "schicken kannst. Läuft ohne Zugangsdaten.",
    optional=["fritzbox"],
)
