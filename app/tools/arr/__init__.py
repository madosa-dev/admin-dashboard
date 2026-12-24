"""Arr: die Medien-Apps an einer Stelle.

Anfragen aus Seerr freigeben oder ablehnen, Downloads von Radarr/Sonarr (über SABnzbd und qBittorrent) mit
Fortschritt, VPN-Status von qBittorrent, Speicher, Kalender der nächsten 14 Tage, was zuletzt dazugekommen ist,
was gerade in Jellyfin läuft, und die Warnungen aller Apps. Alle 5 Minuten geprüft, Neues per Benachrichtigung.
Dazu jeden Morgen ein Bericht mit allem auf einen Blick (was dazukam, was fehlschlug, was ansteht, Speicher) und
den Neuigkeiten der Apps selbst (neue Versionen mit kleinem Changelog, releases.py).
"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import cache, integrations, storage
import logging

from ...integrations import ARR_APPS, IntegrationError, notify
from .. import Tool
from . import releases

bp = Blueprint("arr", __name__)
log = logging.getLogger("arr")
STORE = "arr"
DEFAULTS = {"notify_requests": True, "notify_imports": True, "notify_problems": True, "disk_warn_gb": 50,
            "seen_requests": [], "seen_imports": [], "alerts": {}, "strikes": {}, "last": {}, "last_check": 0,
            "report": True, "report_hour": 7, "report_last": "", "report_ts": 0, "report_free": None,
            "report_news": True, "versions": {}, "rel_notes": {}}
CAL_DAYS = 14
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
REPORT_TITLE = "Arr · Morgenbericht"       # ntfy-Titel geht nur in Latin-1: „·“ ja, Gedankenstrich und Emojis nicht
REPORT_WINDOW = 4                           # Stunden: so lange wird ein verpasster Bericht (Neustart) noch nachgeholt


def settings() -> dict:
    return storage.load(STORE, DEFAULTS)


def _web(app: str) -> str:
    if app == "recyclarr":  # Der Versionszugang bietet nicht zwingend eine Weboberfläche.
        return ""
    url = integrations.section("arr").get(f"{app}_url", "").rstrip("/")
    return url + "/web/" if app == "jellyfin" and url else url


def _client(app: str):
    return {"radarr": lambda: integrations.arr("radarr"), "sonarr": lambda: integrations.arr("sonarr"),
            "prowlarr": lambda: integrations.arr("prowlarr"), "sabnzbd": integrations.sabnzbd,
            "qbit": integrations.qbittorrent, "seerr": integrations.seerr, "jellyfin": integrations.jellyfin,
            "recyclarr": integrations.recyclarr}[app]()


def test_all() -> str:
    """Für „Speichern & testen“ in den Einstellungen: jede eingerichtete App einmal ansprechen."""
    good, bad = [], []
    for app, name in ARR_APPS.items():
        if not integrations.arr_configured(app):
            continue
        try:
            good.append(f"{name} {_client(app).version()}")
        except IntegrationError as e:
            bad.append(str(e))
    if bad:
        raise IntegrationError("; ".join(bad) + (f" – verbunden: {', '.join(good)}" if good else ""))
    missing = [n for a, n in ARR_APPS.items() if not integrations.arr_configured(a)]
    return ("Verbunden: " + ", ".join(good) + "." + (f" Noch ohne Zugang: {', '.join(missing)}." if missing else "")
            + " Zu sehen unter 🎬 Arr.")


# --- Daten sammeln -------------------------------------------------------------------------------

def collect() -> dict:
    """Alles für Seite und Benachrichtigungen – parallel, jede App für sich (eine kaputte stört die anderen nicht)."""
    today = date.today()
    end = today + timedelta(days=CAL_DAYS)
    jobs: dict[str, tuple[str, callable]] = {}
    for app in ARR_APPS:
        if integrations.arr_configured(app):
            jobs[f"{app}:version"] = (app, lambda a=app: _client(a).version())
    for app in ("radarr", "sonarr"):
        if integrations.arr_configured(app):
            jobs[f"{app}:queue"] = (app, lambda a=app: _client(a).queue())
            jobs[f"{app}:imported"] = (app, lambda a=app: _client(a).imported(8))
            jobs[f"{app}:calendar"] = (app, lambda a=app: _client(a).calendar(today, end))
            jobs[f"{app}:health"] = (app, lambda a=app: _client(a).health())
            jobs[f"{app}:torrents"] = (app, lambda a=app: _client(a).torrents_enabled())
    if integrations.arr_configured("radarr"):
        jobs["radarr:disk"] = ("radarr", lambda: _client("radarr").disk())
    elif integrations.arr_configured("sonarr"):
        jobs["sonarr:disk"] = ("sonarr", lambda: _client("sonarr").disk())
    if integrations.arr_configured("prowlarr"):
        jobs["prowlarr:health"] = ("prowlarr", lambda: _client("prowlarr").health())
    if integrations.arr_configured("sabnzbd"):
        jobs["sabnzbd:queue"] = ("sabnzbd", lambda: _client("sabnzbd").queue())
    if integrations.arr_configured("qbit"):
        jobs["qbit:transfer"] = ("qbit", lambda: _client("qbit").transfer())
    if integrations.arr_configured("seerr"):
        jobs["seerr:pending"] = ("seerr", lambda: _client("seerr").requests("pending", 20))
        jobs["seerr:recent"] = ("seerr", lambda: _client("seerr").requests("all", 8))
    if integrations.arr_configured("jellyfin"):
        jobs["jellyfin:playing"] = ("jellyfin", lambda: _client("jellyfin").playing())
        jobs["jellyfin:counts"] = ("jellyfin", lambda: _client("jellyfin").counts())

    def run(item):
        key, (_, fn) = item
        try:
            return key, fn(), None
        except IntegrationError as e:
            return key, None, str(e)
        except Exception as e:  # noqa: BLE001 – unerwartete Antwort einer App darf die Seite nicht kippen
            log.exception("Arr: %s fehlgeschlagen", key)
            return key, None, f"{ARR_APPS.get(key.split(':')[0], key)}: unerwartete Antwort ({type(e).__name__})"

    res, errors = {}, {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for key, value, err in ex.map(run, jobs.items()):
            res[key] = value
            if err:
                errors.setdefault(jobs[key][0], err)

    apps = [{"key": a, "name": n, "url": _web(a), "configured": integrations.arr_configured(a),
             "version": res.get(f"{a}:version"), "error": errors.get(a)} for a, n in ARR_APPS.items()]

    pending = _with_titles(res.get("seerr:pending") or [])
    recent = _with_titles([r for r in res.get("seerr:recent") or [] if r["status"] != 1][:6])
    queue = (res.get("radarr:queue") or []) + (res.get("sonarr:queue") or [])
    queue.sort(key=lambda q: (not q["problem"], -(q["pct"] or 0)))
    imported = sorted((res.get("radarr:imported") or []) + (res.get("sonarr:imported") or []),
                      key=lambda x: x["ts"], reverse=True)[:10]
    calendar = sorted((res.get("radarr:calendar") or []) + (res.get("sonarr:calendar") or []), key=lambda x: x["ts"])
    disk = res.get("radarr:disk") or res.get("sonarr:disk")
    qbit = res.get("qbit:transfer")
    cfg = settings()
    torrents = _torrent_state(res)

    problems = []
    for a in apps:
        if a["configured"] and a["error"]:
            problems.append({"level": "error", "app": a["name"], "message": a["error"], "key": f"down:{a['key']}"})
    if torrents == "off":
        pass                     # Torrents ausgeschaltet: VPN und Port von qBittorrent spielen keine Rolle
    elif qbit and qbit["connection"] == "disconnected":
        problems.append({"level": "error", "app": "qBittorrent", "key": "vpn",
                         "message": "Keine Verbindung – das VPN ist vermutlich getrennt, Torrents laden nicht."})
    elif qbit and qbit["connection"] == "firewalled":
        problems.append({"level": "warning", "app": "qBittorrent", "key": "port",
                         "message": "VPN verbunden, aber die Port-Weiterleitung ist zu – Torrents laden langsamer."})
    if disk and disk["free"] < cfg["disk_warn_gb"] * 1024 ** 3:
        problems.append({"level": "error", "app": "Speicher", "key": "disk",
                         "message": f"Nur noch {disk['free'] / 1024 ** 3:.0f} GB frei auf {disk['path']}."})
    for app in ("radarr", "sonarr", "prowlarr"):
        for h in res.get(f"{app}:health") or []:
            if h["type"] in ("warning", "error"):
                problems.append({"level": h["type"], "app": ARR_APPS[app], "message": h["message"],
                                 "key": f"health:{app}:{h['source']}"})
    for q in queue:
        if q["problem"]:
            problems.append({"level": "warning", "app": ARR_APPS[q["app"]], "key": f"stuck:{q['app']}:{q['id']}",
                             "message": f"Download hängt: {q['title']}{' ' + q['sub'] if q['sub'] else ''} – {q['problem']}"})
    problems.sort(key=lambda p: p["level"] != "error")

    return {"apps": apps, "pending": pending, "recent": recent, "queue": queue, "imported": imported,
            "calendar": _days(calendar), "calendar_count": len(calendar), "disk": disk, "qbit": qbit, "torrents": torrents,
            "sab": res.get("sabnzbd:queue"), "playing": res.get("jellyfin:playing") or [],
            "counts": res.get("jellyfin:counts"), "problems": problems, "cfg": cfg, "now": time.time(),
            "has": {a["key"]: a["configured"] for a in apps}}


def _torrent_state(res: dict) -> str | None:
    """„on“/„off“ wenn Radarr und Sonarr sich einig sind, „mixed“ wenn nicht, None wenn keine es meldet."""
    known = [res[k] for k in ("radarr:torrents", "sonarr:torrents") if res.get(k) is not None]
    if not known:
        return None
    return "on" if all(known) else ("off" if not any(known) else "mixed")


def _with_titles(reqs: list[dict]) -> list[dict]:
    """Seerr liefert zu Anfragen nur die TMDB-Nummer – Titel und Poster je Film/Serie einen Tag merken."""
    if not reqs:
        return reqs
    sr = integrations.seerr()

    def one(r):
        if not r.get("tmdb"):
            return {**r, "title": "?", "year": "", "poster": ""}
        try:
            d = cache.cached(f"arr:tmdb:{r['type']}:{r['tmdb']}", 86400, lambda: sr.details(r["type"], r["tmdb"]))
        except IntegrationError:
            d = {"title": f"TMDB {r['tmdb']}", "year": "", "poster": ""}
        return {**r, **d}

    with ThreadPoolExecutor(max_workers=6) as ex:
        return list(ex.map(one, reqs))


def _days(items: list[dict]) -> list[tuple[str, list[dict]]]:
    """Kalender nach Tagen: [("Heute", [...]), ("Do 3.12.", [...])]."""
    today = date.today()
    out: dict[date, list[dict]] = {}
    for x in items:
        out.setdefault(datetime.fromtimestamp(x["ts"]).date(), []).append(x)

    def label(d: date) -> str:
        if d == today:
            return "Heute"
        if d == today + timedelta(days=1):
            return "Morgen"
        return f"{WEEKDAYS[d.weekday()]} {d.day}.{d.month}."
    return [(label(d), v) for d, v in sorted(out.items())]


def page_data() -> dict:
    return cache.cached("arr:page", 10, collect, stale=60)


# --- Benachrichtigungen ----------------------------------------------------------------------------

def _label(r: dict) -> str:
    t = f"{r.get('title', '?')}{' (' + r['year'] + ')' if r.get('year') else ''}"
    if r.get("type") == "tv" and r.get("seasons"):
        t += " – Staffel " + ", ".join(str(s) for s in r["seasons"])
    return t


def check_job() -> None:
    """Alle 5 Minuten: neue Anfragen, fertige Downloads und neue Probleme melden (ein Problem nur einmal,
    Ausfälle und das VPN erst beim zweiten Mal in Folge, damit ein Neustart beim Update nicht meldet)."""
    if not integrations.configured("arr"):
        return
    data = collect()
    cache.clear("arr:page")
    with storage.locked(STORE, DEFAULTS) as cfg:
        first = not cfg["last_check"]
        lines, urgent = [], False
        seen = set(cfg["seen_requests"])
        new_reqs = [r for r in data["pending"] if r["id"] not in seen]
        if cfg["notify_requests"] and not first:
            lines += [f"Neue Anfrage von {r['by']}: {_label(r)}" for r in new_reqs]

        seen_imp = set(cfg["seen_imports"])
        fresh = [x for x in data["imported"] if f"{x['app']}:{x['id']}" not in seen_imp]
        if cfg["notify_imports"] and not first:
            lines += [f"Fertig: {x['title']}{' – ' + x['sub'] if x['sub'] else ''}" for x in reversed(fresh)]

        alerts, strikes = dict(cfg["alerts"]), {}
        now_keys = {p["key"]: p for p in data["problems"]}
        for key, p in now_keys.items():
            two_step = key.startswith("down:") or key == "vpn"
            strikes[key] = cfg["strikes"].get(key, 0) + 1
            if key in alerts or (two_step and strikes[key] < 2):
                continue
            alerts[key] = time.time()
            if cfg["notify_problems"] and not first:
                lines.append(f"{p['app']}: {p['message']}")
                urgent = urgent or p["level"] == "error"
        for key in [k for k in alerts if k not in now_keys]:
            del alerts[key]
            if key in ("vpn", "port") and data["torrents"] == "off":
                continue         # nicht „wieder verbunden“ melden, nur weil Torrents ausgeschaltet wurden
            if cfg["notify_problems"] and (key.startswith("down:") or key in ("vpn", "disk")):
                what = {"vpn": "qBittorrent ist wieder verbunden.", "disk": "Wieder genug Speicher frei."}.get(
                    key, f"{ARR_APPS.get(key[5:], key[5:])} ist wieder erreichbar.")
                lines.append(what)

        sent = True
        if lines and integrations.configured("notify"):
            sent = not notify.send("Arr", "\n".join(f"• {x}" for x in lines), priority="high" if urgent else "default",
                                   tags=["clapper"])
        if sent:      # sonst beim nächsten Lauf noch einmal versuchen
            cfg["seen_requests"] = list(dict.fromkeys([r["id"] for r in data["pending"]] + cfg["seen_requests"]))[:300]
            cfg["seen_imports"] = list(dict.fromkeys([f"{x['app']}:{x['id']}" for x in data["imported"]]
                                                     + cfg["seen_imports"]))[:300]
            cfg["alerts"] = alerts
        cfg["strikes"] = strikes
        cfg["last"] = _short(data)
        cfg["last_check"] = time.time()


def _short(data: dict) -> dict:
    return {"pending": len(data["pending"]), "queue": len(data["queue"]), "playing": len(data["playing"]),
            "problems": len([p for p in data["problems"] if p["level"] == "error"]),
            "warnings": len([p for p in data["problems"] if p["level"] != "error"])}


def summary() -> str | tuple[str, str]:
    if not integrations.configured("arr"):
        return "Noch nicht eingerichtet"
    last = settings().get("last") or {}
    if not last:
        return "Noch nicht geprüft"
    parts = []
    if last.get("pending"):
        parts.append(f"{last['pending']} Anfrage(n) offen")
    if last.get("queue"):
        parts.append(f"{last['queue']} Download(s)")
    if last.get("playing"):
        parts.append(f"{last['playing']} schaut gerade")
    tone = ""
    if last.get("problems"):
        parts.append(f"{last['problems']} Problem(e)")
        tone = "err"
    elif last.get("warnings"):
        parts.append(f"{last['warnings']} Warnung(en)")
        tone = "warn"
    return " · ".join(parts) or "Alles ruhig", tone or "ok"


# --- Morgenbericht ----------------------------------------------------------------------------------

def _more(items: list[str], n: int = 8) -> list[str]:
    return items[:n] + ([f"  … und {len(items) - n} weitere"] if len(items) > n else [])


def _gb(b: float) -> str:
    return f"{b / 1024 ** 3:.0f} GB"


def _since_label(since: float, now: datetime) -> str:
    d = datetime.fromtimestamp(since)
    if d.date() == now.date() - timedelta(days=1):
        return "seit gestern"
    if d.date() == now.date():
        return f"seit {d:%H:%M} Uhr"
    return f"seit {WEEKDAYS[d.weekday()]} {d.day}.{d.month}."


def _grouped(items: list[dict]) -> list[str]:
    """Filme einzeln, Folgen je Serie in einer Zeile („Severance: S03E05, S03E06“), in der Reihenfolge des Eintreffens."""
    out: dict[tuple[str, str], list[str]] = {}
    for x in items:
        codes = out.setdefault((x["app"], x["title"]), [])
        if x["app"] == "sonarr" and x.get("code") and x["code"] not in codes:
            codes.append(x["code"])
    lines = []
    for (app, title), codes in out.items():
        if codes:
            title += ": " + ", ".join(codes[:6]) + (f" (+{len(codes) - 6})" if len(codes) > 6 else "")
        lines.append(title)
    return lines


def _count(items: list[dict]) -> str:
    films = len({x["title"] for x in items if x["app"] == "radarr"})
    eps = len({(x["title"], x.get("code") or x["id"]) for x in items if x["app"] == "sonarr"})
    return ", ".join(x for x in (f"{films} Film{'e' if films != 1 else ''}" if films else "",
                                 f"{eps} Folge{'n' if eps != 1 else ''}" if eps else "") if x)


def _cal_line(x: dict) -> str:
    if x["app"] == "radarr":
        what = {"Kino": "startet im Kino", "Digital": "erscheint digital", "Blu-ray": "erscheint auf Blu-ray"}.get(x["sub"], x["sub"])
        return f"{x['title']} {what}" + (" (schon da)" if x["has_file"] else "")
    code = x["sub"].split(" · ")[0]
    return f"{x['title']} {code} um {datetime.fromtimestamp(x['ts']):%H:%M} Uhr" + (" (schon da)" if x["has_file"] else "")


def _since(cfg: dict, now: datetime) -> float:
    """Ab wann „neu“ zählt: seit dem letzten Bericht, beim ersten Mal (oder nach langer Pause) die letzten 24 Stunden."""
    last = cfg.get("report_ts") or 0
    return last if 0 < now.timestamp() - last < 7 * 86400 else now.timestamp() - 86400


def build_report(cfg: dict, since: float, now: datetime | None = None) -> tuple[str, dict]:
    """Text des Morgenberichts und was davon fürs nächste Mal zu merken ist (freier Speicher, laufende Versionen,
    Zusammenfassungen der Changelogs)."""
    now = now or datetime.now()
    prev_free = cfg.get("report_free")
    data = collect()
    jobs = {}
    for app in ("radarr", "sonarr"):
        if integrations.arr_configured(app):
            jobs[f"{app}:imported"] = lambda a=app: _client(a).imported(250)
            jobs[f"{app}:failed"] = lambda a=app: _client(a).failed(50)

    def run(item):
        key, fn = item
        try:
            return key, fn()
        except Exception as e:  # noqa: BLE001 – die App fehlt dann schon unter den Problemen
            log.info("Arr-Bericht: %s fehlgeschlagen: %s", key, e)
            return key, []
    with ThreadPoolExecutor(max_workers=4) as ex:
        hist = dict(ex.map(run, jobs.items()))

    def recent(kind: str) -> list[dict]:
        return sorted((x for k, v in hist.items() if k.endswith(kind) for x in v or [] if x["ts"] >= since),
                      key=lambda x: x["ts"])
    new = recent(":imported")
    done = {(x["title"], x.get("code")) for x in new}
    failed = [x for x in recent(":failed") if (x["title"], x.get("code")) not in done]   # inzwischen doch geklappt
    label = _since_label(since, now)
    lines: list[str] = []

    problems = data["problems"]
    errors = [p for p in problems if p["level"] == "error"]
    warnings = [p for p in problems if p["level"] != "error"]
    if problems:
        head = " · ".join(x for x in (f"{len(errors)} Problem{'e' if len(errors) != 1 else ''}" if errors else "",
                                      f"{len(warnings)} Warnung{'en' if len(warnings) != 1 else ''}" if warnings else "") if x)
        lines.append(f"{'🔴' if errors else '🟠'} {head}:")
        lines += _more([f"• {p['app']}: {p['message'][:160]}" for p in problems], 6)
    else:
        n = len([a for a in data["apps"] if a["configured"]])
        lines.append(f"✅ Alles in Ordnung – {n} Apps laufen")
    if data["sab"] and data["sab"]["paused"]:
        lines.append("⏸ SABnzbd ist pausiert (wenig Platz?)")

    lines.append("")
    if new:
        lines.append(f"🎬 Neu {label}: {_count(new)}")
        lines += _more([f"• {x}" for x in _grouped(new)])
    else:
        lines.append(f"🎬 Nichts Neues {label}")
    if failed:
        lines.append(f"❌ Fehlgeschlagen, wird neu gesucht: {_count(failed)}")
        lines += _more([f"• {x}" for x in _grouped(failed)], 5)

    if data["queue"]:
        stuck = len([q for q in data["queue"] if q["problem"]])
        lines.append(f"⏬ In Arbeit: {len(data['queue'])}" + (f" ({stuck} hängt)" if stuck == 1 else f" ({stuck} hängen)" if stuck else ""))
        lines += _more([f"• {q['title']}{' ' + q['sub'].split(' · ')[0] if q['sub'] else ''} – "
                        + ("hängt" if q["problem"] else f"{q['pct']} %") for q in data["queue"]], 5)
    if data["pending"]:
        lines.append(f"🙋 Anfragen warten auf dich: {len(data['pending'])}")
        lines += _more([f"• {_label(r)} (von {r['by']})" for r in data["pending"]], 5)
    today = next((v for k, v in data["calendar"] if k == "Heute"), [])
    if today:
        lines.append(f"📅 Heute: {len(today)}")
        lines += _more([f"• {_cal_line(x)}" for x in today], 6)

    lines.append("")
    disk, free = data["disk"], None
    if disk:
        free = disk["free"]
        line = f"💾 {_gb(free)} frei von {_gb(disk['total'])}"
        if prev_free is not None and abs(free - prev_free) >= 1024 ** 3:
            line += f" ({'+' if free > prev_free else '−'}{_gb(abs(free - prev_free))} {label})"
        lines.append(line)
    if data["counts"]:
        c = data["counts"]
        lines.append(f"📚 Jellyfin: {c['movies']} Filme · {c['series']} Serien · {c['episodes']} Folgen")

    versions = {a["key"]: a["version"] for a in data["apps"] if a["version"]}
    notes: dict = {}
    if cfg.get("report_news", True):
        news, notes = releases.section(cfg, since, versions, now.timestamp())
        if news:
            lines += [""] + news
    return "\n".join(lines).strip()[:3900], {"free": free, "versions": versions, "notes": notes}


def report_job(now: datetime | None = None) -> None:
    """Alle 5 Minuten: einmal am Tag ab der eingestellten Stunde den Morgenbericht schicken. Läuft das Dashboard
    da gerade nicht (Update, Neustart), wird er bis zu REPORT_WINDOW Stunden später nachgeholt, sonst fällt er aus."""
    if not integrations.configured("arr") or not integrations.configured("notify"):
        return
    now = now or datetime.now()
    cfg = settings()
    hour = cfg["report_hour"]
    if not cfg["report"] or cfg["report_last"] == now.date().isoformat() or not hour <= now.hour < hour + REPORT_WINDOW:
        return
    text, keep = build_report(cfg, _since(cfg, now), now)
    if notify.send(REPORT_TITLE, text, tags=["sunrise"]):
        _remember(keep, notes_only=True)
        return                       # nicht zugestellt: beim nächsten Lauf noch einmal
    _remember(keep, day=now)


def _remember(keep: dict, day: datetime | None = None, notes_only: bool = False) -> None:
    """Nach dem Bericht merken: Zusammenfassungen immer (die KI soll nicht zweimal gefragt werden), Speicher und
    Versionen nur beim echten Tagesbericht – sonst sähe der nächste ein Update nicht mehr."""
    with storage.locked(STORE, DEFAULTS) as c:
        if keep["notes"]:
            c["rel_notes"] = dict(list({**c["rel_notes"], **keep["notes"]}.items())[-60:])
        if notes_only or not day:
            return
        c["report_last"] = day.date().isoformat()
        c["report_ts"] = day.timestamp()
        c["versions"] = {**c["versions"], **keep["versions"]}      # eine gerade nicht erreichbare App behält ihre Version
        if keep["free"] is not None:
            c["report_free"] = keep["free"]


# --- Seiten und Aktionen -------------------------------------------------------------------------

@bp.route("/")
def index():
    if not integrations.configured("arr"):
        return render_template("not_configured.html", what="arr", title="🎬 Arr")
    data = page_data()
    with storage.locked(STORE, DEFAULTS) as cfg:
        cfg["last"] = _short(data)
    return render_template("arr/index.html", d=data, ki=bool(releases.ki_entity()))


def _done(msg: str):
    cache.clear("arr:page")
    flash(msg, "ok")
    return redirect(url_for(".index"))


def _fail(e: Exception):
    flash(str(e), "error")
    return redirect(url_for(".index"))


@bp.route("/request/<int:rid>/<action>", methods=["POST"])
def request_action(rid: int, action: str):
    if action not in ("approve", "decline"):
        return redirect(url_for(".index"))
    title = request.form.get("title", f"Anfrage {rid}")[:120]
    try:
        sr = integrations.seerr()
        (sr.approve if action == "approve" else sr.decline)(rid)
    except IntegrationError as e:
        return _fail(e)
    return _done(f"{title}: {'freigegeben – die Suche startet' if action == 'approve' else 'abgelehnt'}.")


@bp.route("/sab/<action>", methods=["POST"])
def sab_action(action: str):
    if action not in ("pause", "resume"):
        return redirect(url_for(".index"))
    try:
        sab = integrations.sabnzbd()
        (sab.pause if action == "pause" else sab.resume)()
    except IntegrationError as e:
        return _fail(e)
    return _done("SABnzbd pausiert." if action == "pause" else "SABnzbd lädt weiter.")


@bp.route("/qbit/<action>", methods=["POST"])
def qbit_action(action: str):
    if action not in ("stop", "start"):
        return redirect(url_for(".index"))
    try:
        qb = integrations.qbittorrent()
        (qb.stop_all if action == "stop" else qb.start_all)()
    except IntegrationError as e:
        return _fail(e)
    return _done("Alle Torrents angehalten." if action == "stop" else "Alle Torrents laufen wieder.")


@bp.route("/torrents/<state>", methods=["POST"])
def torrents_switch(state: str):
    """Torrents ganz aus (nur noch Usenet) oder wieder an: Verzögerungsprofile in Radarr/Sonarr umstellen und die
    Torrents in qBittorrent anhalten bzw. fortsetzen. qBittorrent selbst läuft weiter – Prowlarr nutzt dessen
    Proxy (Privoxy) für die Indexer-Suche."""
    if state not in ("on", "off"):
        return redirect(url_for(".index"))
    on = state == "on"
    changed, errors = [], []
    for app in ("radarr", "sonarr"):
        if not integrations.arr_configured(app):
            continue
        try:
            integrations.arr(app).set_torrents(on)
            changed.append(ARR_APPS[app])
        except IntegrationError as e:
            errors.append(str(e))
    qbit_done = False
    if integrations.arr_configured("qbit"):
        try:
            qb = integrations.qbittorrent()
            (qb.start_all if on else qb.stop_all)()
            qbit_done = True
        except IntegrationError as e:
            errors.append(str(e))
    cache.clear("arr:page")
    if not changed and not qbit_done:
        return _fail(IntegrationError("; ".join(errors) or "Radarr und Sonarr sind nicht eingerichtet."))
    apps = " und ".join(changed) or "Radarr/Sonarr"
    if on:
        msg = f"Torrents an: {apps} dürfen wieder Torrents nutzen" + (", angehaltene Torrents laufen weiter." if qbit_done else ".")
    else:
        msg = f"Torrents aus: {apps} laden nur noch über Usenet" + (", laufende Torrents sind angehalten." if qbit_done else ".")
    if errors:
        flash("Nicht alles hat geklappt: " + "; ".join(errors), "error")
    return _done(msg)


@bp.route("/queue/<app>/<int:qid>/remove", methods=["POST"])
def queue_remove(app: str, qid: int):
    if app not in ("radarr", "sonarr"):
        return redirect(url_for(".index"))
    title = request.form.get("title", "Download")[:160]
    try:
        integrations.arr(app).queue_remove(qid, blocklist=True)
    except IntegrationError as e:
        return _fail(e)
    return _done(f"{title}: entfernt und gesperrt – {ARR_APPS[app]} sucht ein anderes Release.")


@bp.route("/report", methods=["POST"])
def report_now():
    """Morgenbericht sofort schicken (zum Ausprobieren) – zählt nicht als heutiger Bericht."""
    if not integrations.configured("notify"):
        return _fail(IntegrationError("Noch kein Benachrichtigungs-Kanal eingerichtet (Einstellungen → Benachrichtigungen)."))
    cfg, now = settings(), datetime.now()
    text, keep = build_report(cfg, _since(cfg, now), now)
    _remember(keep, notes_only=True)
    errors = notify.send(REPORT_TITLE, text, tags=["sunrise"], strict=True)
    if errors:
        return _fail(IntegrationError("Nicht verschickt: " + "; ".join(errors)))
    return _done("Morgenbericht verschickt – so kommt er jeden Morgen.")


@bp.route("/settings", methods=["POST"])
def save_settings():
    f = request.form
    with storage.locked(STORE, DEFAULTS) as cfg:
        for k in ("notify_requests", "notify_imports", "notify_problems", "report", "report_news"):
            cfg[k] = f.get(k) == "1"
        try:
            cfg["disk_warn_gb"] = min(2000, max(5, int(f.get("disk_warn_gb", 50))))
        except ValueError:
            pass
        try:
            cfg["report_hour"] = min(11, max(4, int(f.get("report_hour", 7))))
        except ValueError:
            pass
    return _done("Gespeichert.")


TOOL = Tool(
    slug="arr", name="Arr", icon="🎬", blueprint=bp, endpoint="arr.index", summary=summary,
    description="Medien-Apps an einer Stelle: Anfragen freigeben, Downloads, VPN, Speicher, Kalender, was gerade läuft.",
    jobs=[("check", 300, check_job), ("report", 300, report_job)],
    about="Die Medien-Apps an einer Stelle: Wünsche aus Seerr freigeben oder ablehnen, Downloads von Radarr und Sonarr verfolgen,"
          " hängende Downloads ersetzen, VPN-Status, freier Speicher, was als Nächstes erscheint und was gerade in Jellyfin "
          "läuft. Probleme und fertige Filme kommen als Nachricht. Jede App ist für sich optional.",
    needs=["arr"],
    optional=["notify"],
)
