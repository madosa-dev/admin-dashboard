"""Dienst-Monitor: prüft alle 5 Minuten, ob deine Dienste über ihre echte Adresse
erreichbar sind und wie lange die Zertifikate noch gelten – mit Benachrichtigung."""

from __future__ import annotations

import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import integrations, storage
from ...integrations import IntegrationError, notify
from .. import Tool

bp = Blueprint("monitor", __name__)
STORE = "monitor"
DEFAULTS = {"manual": [], "hidden": [], "include_npm": True, "npm_targets": [],
            "cert_warn_days": 14, "fail_threshold": 2, "results": {}, "history": {}, "alerts": {},
            "last_run": 0}
HISTORY = 288  # 24 h bei 5-Minuten-Takt
_run_lock = threading.Lock()


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def targets(s: dict) -> list[str]:
    auto = s["npm_targets"] if s["include_npm"] else []
    return [t for t in dict.fromkeys(s["manual"] + auto) if t not in s["hidden"]]


def refresh_npm_targets(s: dict) -> None:
    """Alle aktiven Proxy Hosts als Ziel übernehmen (https, wenn Zertifikat)."""
    if not (s["include_npm"] and integrations.configured("npm")):
        return
    try:
        hosts = integrations.npm().proxy_hosts()
    except IntegrationError:
        return  # alte Liste behalten
    out = []
    for h in hosts:
        name = next((d for d in h.get("domain_names", []) if "*" not in d), None)  # Wildcards nicht prüfbar
        if h.get("enabled") and name:
            out.append(f"{'https' if h.get('certificate_id') else 'http'}://{name}/")
    s["npm_targets"] = sorted(out)


def cert_days(host: str, port: int = 443) -> tuple[int | None, str | None]:
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=8) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                not_after = tls.getpeercert()["notAfter"]
        exp = datetime.fromtimestamp(ssl.cert_time_to_seconds(not_after), timezone.utc)
        return (exp - datetime.now(timezone.utc)).days, None
    except ssl.SSLCertVerificationError as e:
        return None, f"Zertifikat ungültig: {e.verify_message}"
    except (OSError, KeyError, ValueError) as e:
        return None, str(e)


def check(url: str) -> dict:
    start = time.time()
    res = {"ts": int(start), "ok": False, "code": None, "ms": None, "error": None, "cert_days": None}
    req = urllib.request.Request(url, headers={"User-Agent": "admin-dashboard-monitor/0.3"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            res["code"] = r.status
    except urllib.error.HTTPError as e:
        res["code"] = e.code
    except urllib.error.URLError as e:
        reason = e.reason
        res["error"] = (f"Zertifikat ungültig: {reason.verify_message}"
                        if isinstance(reason, ssl.SSLCertVerificationError) else str(reason))
    except (TimeoutError, socket.timeout):
        res["error"] = "Zeitüberschreitung (10 s)"
    except Exception as e:  # noqa: BLE001 – lieber melden als abstürzen
        res["error"] = str(e)
    res["ms"] = int((time.time() - start) * 1000)
    # 401/403 heißt: Dienst läuft, will nur einen Login
    res["ok"] = res["code"] is not None and res["code"] < 500
    if res["code"] and res["code"] >= 500:
        res["error"] = f"HTTP {res['code']}"
    u = urllib.parse.urlparse(url)
    if u.scheme == "https" and res["ok"]:
        res["cert_days"], err = cert_days(u.hostname, u.port or 443)
        if err and not res["error"]:
            res["cert_error"] = err
    return res


def run_checks(send: bool = True) -> dict:
    with _run_lock:
        snap = state()
        refresh_npm_targets(snap)
        tlist = targets(snap)
        with ThreadPoolExecutor(max_workers=8) as ex:
            results = dict(zip(tlist, ex.map(check, tlist)))
        # Die Prüfung dauert – darum erst jetzt den aktuellen Stand holen und nur die Ergebnisse eintragen.
        # Was in der Zwischenzeit auf der Seite geändert wurde (Ziel hinzugefügt/entfernt), bleibt erhalten.
        with storage.locked(STORE, DEFAULTS) as s:
            s["npm_targets"] = snap["npm_targets"]
            keep = targets(s)
            messages = [tuple(m) for m in s.pop("unsent", [])]      # beim letzten Mal nicht zustellbar
            for t, r in results.items():
                if t not in keep:
                    continue
                hist = s["history"].setdefault(t, [])
                hist.append([r["ts"], 1 if r["ok"] else 0, r["ms"]])
                del hist[:-HISTORY]
                s["results"][t] = r
                messages += _alerts(s, t, r, hist)
            # Ergebnisse entfernter Ziele aufräumen
            for d in (s["results"], s["history"], s["alerts"]):
                for k in [k for k in d if k not in keep]:
                    del d[k]
            s["last_run"] = int(time.time())
        if send and messages and integrations.configured("notify"):
            down = [m for m in messages if m[0] == "down"]
            prio = "urgent" if down else "default"
            tags = ["red_circle"] if down else ["white_check_mark"]
            if notify.send("Dienst-Monitor", "\n".join(m[1] for m in messages), priority=prio, tags=tags):
                with storage.locked(STORE, DEFAULTS) as s:           # nicht zustellbar: beim nächsten Lauf noch einmal
                    s["unsent"] = [list(m) for m in messages][-20:]
    return results


def _alerts(s: dict, t: str, r: dict, hist: list) -> list[tuple[str, str]]:
    a = s["alerts"].setdefault(t, {})
    out = []
    name = t.split("//", 1)[-1].rstrip("/")
    fails = 0
    for h in reversed(hist):
        if h[1]:
            break
        fails += 1
    if fails >= s["fail_threshold"] and not a.get("down_since"):
        a["down_since"] = hist[-fails][0]
        out.append(("down", f"🔴 {name} ist nicht erreichbar: {r['error'] or 'HTTP ' + str(r['code'])}"))
    elif r["ok"] and a.get("down_since"):
        mins = int((r["ts"] - a.pop("down_since")) / 60)
        out.append(("up", f"✅ {name} ist wieder erreichbar (Ausfall ca. {mins} Min)"))
    days = r.get("cert_days")
    today = datetime.now().strftime("%Y-%m-%d")
    if days is not None and days < s["cert_warn_days"] and a.get("cert_notified") != today:
        a["cert_notified"] = today
        out.append(("cert", f"🔒 Zertifikat von {name} läuft in {days} Tagen ab"))
    return out


def job() -> None:
    run_checks(send=True)


def summary() -> str | tuple[str, str]:
    s = state()
    if not s["results"]:
        return "Noch keine Prüfung"
    down = [t for t, r in s["results"].items() if not r["ok"]]
    return (f"{len(down)} von {len(s['results'])} gestört", "err") if down else (f"Alle {len(s['results'])} erreichbar", "ok")


# --- Routen -----------------------------------------------------------------

@bp.route("/")
def index():
    s = state()
    rows = []
    for t in targets(s):
        hist = s["history"].get(t, [])
        rows.append({"url": t, "r": s["results"].get(t), "hist": hist[-48:],
                     "uptime": (sum(h[1] for h in hist) / len(hist) * 100) if hist else None,
                     "manual": t in s["manual"]})
    rows.sort(key=lambda x: (x["r"] is None or x["r"]["ok"], x["url"]))
    hidden = [t for t in s["hidden"]]
    return render_template("monitor/index.html", s=s, rows=rows, hidden=hidden,
                           npm_ok=integrations.configured("npm"), notify_ok=integrations.configured("notify"))


@bp.route("/run", methods=["POST"])
def run_now():
    res = run_checks(send=True)
    bad = sum(1 for r in res.values() if not r["ok"])
    flash(f"{len(res)} Dienste geprüft, {bad} gestört." if res else "Keine Ziele zum Prüfen.", "warn" if bad else "ok")
    return redirect(url_for(".index"))


@bp.route("/add", methods=["POST"])
def add():
    url = request.form.get("url", "").strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if not urllib.parse.urlparse(url).hostname:
        flash("Ungültige Adresse.", "error")
    else:
        with storage.locked(STORE, DEFAULTS) as s:
            if url not in s["manual"]:
                s["manual"].append(url)
            if url in s["hidden"]:
                s["hidden"].remove(url)
        flash(f"{url} wird ab jetzt überwacht.", "ok")
    return redirect(url_for(".index"))


@bp.route("/remove", methods=["POST"])
def remove():
    url = request.form.get("url", "")
    with storage.locked(STORE, DEFAULTS) as s:
        if url in s["manual"]:
            s["manual"].remove(url)
        elif url not in s["hidden"]:
            s["hidden"].append(url)  # automatisches Ziel ausblenden
    return redirect(url_for(".index"))


@bp.route("/unhide", methods=["POST"])
def unhide():
    url = request.form.get("url", "")
    with storage.locked(STORE, DEFAULTS) as s:
        if url in s["hidden"]:
            s["hidden"].remove(url)
    return redirect(url_for(".index"))


@bp.route("/settings", methods=["POST"])
def save_settings():
    f = request.form
    try:
        warn_days = max(1, int(f.get("cert_warn_days", 14)))
        threshold = max(1, min(10, int(f.get("fail_threshold", 2))))
    except ValueError:
        flash("Bitte ganze Zahlen eingeben.", "error")
        return redirect(url_for(".index"))
    with storage.locked(STORE, DEFAULTS) as s:
        s["include_npm"] = f.get("include_npm") == "1"
        s["cert_warn_days"], s["fail_threshold"] = warn_days, threshold
    flash("Gespeichert.", "ok")
    return redirect(url_for(".index"))


TOOL = Tool(
    slug="monitor", name="Monitor", icon="📡", blueprint=bp, endpoint="monitor.index", summary=summary,
    description="Prüft alle 5 Minuten deine Dienste über die echte Adresse – mit Nachricht bei Ausfall und Zertifikatsablauf.",
    jobs=[("check", 300, job)],
    about="Prüft alle 5 Minuten, ob deine Dienste über ihre echte Adresse antworten und wie lange die Zertifikate noch gelten. "
          "Fällt etwas aus, kommt eine Nachricht – und eine Entwarnung, wenn es wieder läuft. Die Ziele kommen von selbst aus dem"
          " Proxy Manager, eigene Adressen lassen sich ergänzen.",
    optional=["npm", "notify"],
)
