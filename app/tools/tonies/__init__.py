"""Tonies: Welche Figuren haben wir schon? Eine Liste mit Bild und Beschreibung, damit niemand in der Familie eine
Figur doppelt kauft (Seite im Aussehen der Familien-Seiten, auch für das Familien-Konto, auf Wunsch ohne Anmeldung
über einen eigenen Port für eine Subdomain).

- Bestand: aus Home Assistant, Integration „Toniebox“ (HACS, github.com/git4sim/HA-Toniebox). Sie führt jede Figur des
  Haushalts als Gerät (Modell „Content Tonie“, „Content Disc“, „Creative Tonie“) mit Name, Bild und Artikelnummer.
  Abgefragt wird über eine Vorlage (POST /api/template), weil Modell und Gerätename in /api/states nicht stehen.
- Dazu aus dem Katalog (integrations/tonie_api): Serie, Titel, Alter, Laufzeit, Art, Titelliste, Adresse der Produktseite;
  von der Produktseite ein kurzer Anriss der Beschreibung. Beides wird je Figur einmal geholt und gemerkt.
- Von Hand = „noch verpackt“: Figuren, die gekauft sind, aber erst später verschenkt werden. Home Assistant kennt sie
  nicht (noch nie auf der Box), also nimmt man sie aus dem Katalog dazu. In der geteilten Liste stehen sie mit (die
  Verwandtschaft soll sie nicht noch einmal kaufen); auf der Seite im Haus liegen sie eingeklappt unter „Noch verpackt“,
  damit die Kinder am Tablet nicht darüber stolpern. Steht die Figur zum ersten Mal auf der Box, meldet Home Assistant
  sie – dann ersetzt sie den Eintrag und gilt ab da als neu.
- Eine Figur heißt hier „key“: „ha:<Geräte-ID>“ oder „m:<Artikelnummer>“.
- Hitliste: /tonies/hitliste zeigt, was am meisten gehört wird (wie oft, wie lange, zuletzt) – gezählt aus dem Verlauf
  von Home Assistant, siehe gehoert.py. Nur im Haus: In der geteilten Liste steht davon nichts.
- Teilen: /tonies/liste zeigt nur die Liste (nur lesen). Über den Tonie-Port (run.py, Standard 8082) geht sie ohne
  Anmeldung, wenn „Liste teilen“ eingeschaltet ist – alles andere gibt dort 404. Kreativ-Tonies stehen dort ohne ihren
  selbst vergebenen Namen (der nennt oft ein Kind).
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import date

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for

from ... import auth, integrations, storage
from ...integrations import IntegrationError, tonie_api
from .. import Tool
from . import gehoert

bp = Blueprint("tonies", __name__)
log = logging.getLogger("tonies")
STORE = "tonies"
DEFAULTS = {"share": False, "title": "Unsere Tonies", "figures": {}, "hidden": [], "seeded": False,
            "sync": {"at": 0, "tried": 0, "error": "", "catalog_error": "", "count": 0}}
SYNC_EVERY = 6 * 3600           # Abgleich mit Home Assistant
CATALOG_EVERY = 7 * 86400       # so alt darf der Katalog werden
GONE_KEEP = 7 * 86400           # so lange bleibt eine Figur stehen, die Home Assistant nicht mehr meldet
NEW_DAYS = 30                   # so lange trägt eine neue Figur „Neu“
DESC_RETRY = 14 * 86400         # Produktseite ohne Beschreibung: frühestens dann noch einmal fragen
DESC_SOON = 3600                # Produktseite nicht erreichbar: in einer Stunde noch einmal
MANUAL_MAX = 300
TITLE_MAX = 60
KINDS = {"Content Tonie": "content", "Content Disc": "disc", "Creative Tonie": "creative"}
LANGS = {"en": "Englisch", "fr": "Französisch", "es": "Spanisch", "it": "Italienisch", "nl": "Niederländisch",
         "da": "Dänisch", "sv": "Schwedisch", "pl": "Polnisch"}
MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
LANG_NAMES = {"english": "Englisch", "french": "Französisch", "français": "Französisch", "spanish": "Spanisch",
              "español": "Spanisch", "italian": "Italienisch", "italiano": "Italienisch", "dutch": "Niederländisch"}
KEY = re.compile(r"^(ha:[0-9a-f]{8,64}|m:[0-9][0-9-]{3,13})$")
BACKGROUND = True               # Beschreibungen im Hintergrund holen (der Schnelltest schaltet das ab und ruft selbst)

# Eine Zeile je Figur. device_entities() liefert alle Entitäten des Geräts; Bild, Artikelnummer und Sprache stehen
# je nach Art an verschiedenen davon (image_url/sales_id am Sensor „Aktuelle Box“, entity_picture am Kreativ-Tonie).
HA_TEMPLATE = (
    "{% set ns = namespace(out=[]) %}"
    "{% for d in integration_entities('toniebox') | map('device_id') | reject('none') | unique %}"
    "{% set m = device_attr(d, 'model') %}"
    "{% if m in ('Content Tonie', 'Content Disc', 'Creative Tonie') %}"
    "{% set f = namespace(img='', sid='', lang='') %}"
    "{% for e in device_entities(d) %}"
    "{% set a = states[e].attributes if states[e] else {} %}"
    "{% set f.img = f.img or a.get('image_url') or a.get('entity_picture') or '' %}"
    "{% set f.sid = f.sid or a.get('sales_id') or '' %}"
    "{% set f.lang = f.lang or a.get('language') or '' %}"
    "{% endfor %}"
    "{% set ns.out = ns.out + [{'id': d, 'model': m, 'name': device_attr(d, 'name_by_user') or device_attr(d, 'name'),"
    " 'image': f.img, 'article': f.sid, 'lang': f.lang}] %}"
    "{% endif %}{% endfor %}{{ ns.out | tojson }}"
)

_sync_lock = threading.Lock()        # nie zwei Abgleiche gleichzeitig (Job, Knopf, erster Seitenaufruf)
_details_lock = threading.Lock()
_details_thread: list[threading.Thread] = []


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def _text(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def tonie_port() -> int:
    try:
        return int(os.environ.get("DASHBOARD_TONIE_PORT", "8082") or 0)
    except ValueError:
        return 0


# --- Abgleich mit Home Assistant ----------------------------------------------------------

def _devices(rows) -> list[dict]:
    """Antwort der Vorlage prüfen: nur bekannte Arten, Geräte-ID, Artikelnummer und Bildadresse in erwarteter Form."""
    if not isinstance(rows, list):
        raise IntegrationError("Home Assistant: unerwartete Antwort auf die Tonie-Abfrage.")
    out, seen = [], set()
    for r in rows:
        if not isinstance(r, dict):
            continue
        dev, kind = str(r.get("id") or ""), KINDS.get(r.get("model"))
        if not kind or not re.fullmatch(r"[0-9a-f]{8,64}", dev) or dev in seen:
            continue
        seen.add(dev)
        article = str(r.get("article") or "").strip()
        out.append({"key": "ha:" + dev, "kind": kind, "name": _text(r.get("name"), 120) or "Tonie",
                    "article": article if tonie_api.ARTICLE.match(article) else "",
                    "image": tonie_api.image_url(r.get("image")), "lang": _text(r.get("lang"), 20)})
    return out


def _merge(s: dict, devices: list[dict], now: int) -> None:
    """Gemeldete Figuren übernehmen; was Home Assistant nicht mehr meldet, bleibt noch GONE_KEEP stehen (die Integration
    liefert nach einem Neustart oder bei einer Störung zeitweise weniger)."""
    figs, first, seen = s["figures"], not s.get("seeded"), set()
    for d in devices:
        key = d["key"]
        seen.add(key)
        f = figs.get(key)
        if f is None:
            # beim allerersten Abgleich ist nichts „neu“ – der Bestand war schon da
            f = figs[key] = {"key": key, "source": "ha", "added": 0 if first else now}
            old = figs.pop("m:" + d["article"], None) if d["article"] else None
            if old:                              # war noch verpackt und steht jetzt zum ersten Mal auf der Box
                f.update({k: v for k, v in old.items() if k not in ("key", "source", "added")})
                if old["key"] in s["hidden"]:
                    s["hidden"] = [key if k == old["key"] else k for k in s["hidden"]]
        if f.get("article") != d["article"]:     # andere Figur hinter derselben Geräte-ID: Angaben neu holen
            for k in ("series", "title", "age", "minutes", "category", "genre", "web", "tracks", "desc", "desc_at"):
                f.pop(k, None)
        f.update(kind=d["kind"], name=d["name"], article=d["article"], lang=d["lang"])
        if d["image"]:
            f["image"] = d["image"]
        f.pop("gone", None)
    for key, f in list(figs.items()):
        if f.get("source") == "ha" and key not in seen:
            if now - f.setdefault("gone", now) > GONE_KEEP:
                del figs[key]
    s["hidden"] = [k for k in s["hidden"] if k in figs]
    s["seeded"] = True


def _enrich(f: dict, tracks: dict) -> None:
    """Angaben aus dem Katalog an die Figur schreiben (Serie, Titel, Alter, Laufzeit, Art, Produktseite, Titelliste)."""
    e = tonie_api.lookup(f.get("article", "")) if f.get("article") else None
    if not e:
        return
    for k in ("series", "title", "age", "minutes", "category", "web"):
        if e.get(k):
            f[k] = e[k]
    if not f.get("image") and e.get("image"):
        f["image"] = e["image"]
    if f["article"] in tracks:
        f["tracks"] = tracks[f["article"]]
    elif "tracks" not in f:
        f["tracks"] = []


def sync(catalog: bool = False) -> dict:
    """Bestand aus Home Assistant holen, mit dem Katalog ergänzen, Beschreibungen anstoßen. Fehler landen in
    state()["sync"] – der Bestand bleibt dann, wie er war. ``catalog``: den Katalog auf jeden Fall neu holen."""
    with _sync_lock:
        out = _sync(catalog)
    kick_details()
    return out


def _sync(catalog: bool) -> dict:
    cat_err = ""
    if catalog or tonie_api.age() > CATALOG_EVERY:
        try:
            got = tonie_api.refresh()
            log.info("Katalog geholt: %s Figuren", got["count"])
        except IntegrationError as e:
            cat_err = str(e)
            log.warning("Katalog nicht geholt: %s", e)
    err, devices = "", None
    try:
        devices = _devices(integrations.homeassistant().render(HA_TEMPLATE, timeout=20))
    except IntegrationError as e:
        err = str(e)
    now, before = int(time.time()), state()
    if devices is not None and not devices and any(f.get("source") == "ha" for f in before["figures"].values()):
        err, devices = "Home Assistant meldet gerade keine Tonies – der Bestand bleibt, wie er war.", None
    have = {f.get("article") for f in before["figures"].values() if "tracks" in f}
    need = {f.get("article") for f in before["figures"].values()} | {d["article"] for d in devices or []}
    tracks = tonie_api.tracks([a for a in need if a and a not in have])
    with storage.locked(STORE, DEFAULTS) as s:
        if devices is not None:
            _merge(s, devices, now)
        for f in s["figures"].values():
            _enrich(f, tracks)
        old = s["sync"]
        s["sync"] = {"at": now if devices is not None else old.get("at", 0), "tried": now, "error": err, "catalog_error": cat_err,
                     "count": len(devices) if devices is not None else old.get("count", 0)}
        out = dict(s["sync"])
    if err:
        log.warning("Abgleich: %s", err)
    return out


def sync_job() -> None:
    sync()


# --- Beschreibungen von der Produktseite ---------------------------------------------------------

def describe_pending(limit: int = 60, pause: float = 0.7) -> int:
    """Für Figuren ohne Beschreibung die Produktseite lesen – eine nach der anderen, mit Pause. Liefert, wie viele
    Seiten gefragt wurden."""
    asked = 0
    for _ in range(limit):
        now = int(time.time())
        todo = next((f for f in state()["figures"].values()
                     if f.get("web") and not f.get("desc") and now >= f.get("desc_at", 0)), None)
        if not todo:
            break
        key, url, again = todo["key"], todo["web"], now + DESC_RETRY
        try:
            p = tonie_api.product(url)
        except IntegrationError as e:
            log.info("Beschreibung für %s nicht geholt: %s", todo.get("title") or todo.get("name"), e)
            p, again = None, now + DESC_SOON
        with storage.locked(STORE, DEFAULTS) as s:
            f = s["figures"].get(key)
            if f and f.get("web") == url:
                f["desc_at"] = again
                if p:
                    if p["description"]:
                        f["desc"] = p["description"]
                    for k in ("age", "minutes", "genre"):
                        if p.get(k) and not f.get(k):
                            f[k] = p[k]
        asked += 1
        if pause:
            time.sleep(pause)
    return asked


def kick_details() -> None:
    """Beschreibungen im Hintergrund holen (ein Arbeiter; läuft er schon, passiert nichts)."""
    if not BACKGROUND:
        return
    with _details_lock:
        if _details_thread and _details_thread[0].is_alive():
            return

        def run():
            try:
                describe_pending()
            except Exception:  # der Arbeiter darf still enden, der nächste Abgleich stößt ihn wieder an
                log.exception("Beschreibungen holen fehlgeschlagen")
        t = threading.Thread(target=run, name="tonies:details", daemon=True)
        _details_thread[:] = [t]
        t.start()


# --- Ansicht ----------------------------------------------------------------------------------

def _years(n: int) -> str:
    return "ab 1 Jahr" if n == 1 else f"ab {n} Jahren"


def _lang(value: str) -> str:
    """Sprache nur nennen, wenn sie nicht Deutsch ist („en-gb“ aus dem Katalog, „English“ aus Home Assistant)."""
    v = str(value or "").strip()
    low = v.lower()
    if not v or low.startswith("de"):
        return ""
    return LANGS.get(low[:2], v) if re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", low) else LANG_NAMES.get(low, v)


def _card(f: dict, public: bool, now: float) -> dict:
    kind = f.get("kind", "content")
    series, title = f.get("series", ""), f.get("title") or f.get("name") or "Tonie"
    if kind == "creative":
        # der eigene Name („Paulas Tonie“) bleibt im Haus
        series, title = "", ("Kreativ-Tonie" if public else f.get("name") or "Kreativ-Tonie")
    elif tonie_api.norm(series) == tonie_api.norm(title):
        series = ""
    elif series and title.lower().startswith(series.lower()) and len(title) > len(series) + 3:
        rest = title[len(series):].lstrip()
        if rest[:1] in "-–:":                    # „Die Playmos - Folge 13 …“ unter der Serie „Die Playmos“
            title = rest[1:].strip() or title
    meta = []
    if kind == "creative":
        meta.append("zum Selbstbespielen")
    else:
        if f.get("age"):
            meta.append(_years(f["age"]))
        if f.get("minutes"):
            meta.append(f"{f['minutes']} Min")
        cat = tonie_api.CATEGORIES.get(f.get("category", "")) or f.get("genre", "")
        if cat:
            meta.append(cat)
        if lang := _lang(f.get("lang", "")):
            meta.append(lang)
    tracks = [] if kind == "creative" else list(f.get("tracks") or [])
    return {"key": f["key"], "kind": kind, "series": series, "title": title, "image": tonie_api.image_url(f.get("image")),
            "meta": " · ".join(meta), "desc": "" if kind == "creative" else f.get("desc", ""), "tracks": tracks,
            "web": "" if kind == "creative" else tonie_api.web_url(f.get("web")),
            "new": f.get("source") != "manual" and bool(f.get("added")) and now - f["added"] < NEW_DAYS * 86400,
            "manual": f.get("source") == "manual", "article": f.get("article", ""),
            "q": tonie_api.norm(" ".join([series, title, f.get("series", ""), "" if public else f.get("name", ""), *tracks]))[:3000]}


def cards(public: bool = False, s: dict | None = None) -> list[dict]:
    """Sichtbare Figuren für die Seite: nach Serie und Titel, Kreativ-Tonies am Ende."""
    s = s or state()
    hidden, now = set(s["hidden"]), time.time()
    out = [_card(f, public, now) for k, f in s["figures"].items() if k not in hidden]
    out.sort(key=lambda c: (c["kind"] == "creative", tonie_api.norm(c["series"] or c["title"]), tonie_api.norm(c["title"]), c["key"]))
    return out


def counts(items: list[dict]) -> dict:
    """„figures“ sind Figuren im Gebrauch, „wrapped“ die noch verpackten (von Hand eingetragen)."""
    creative, wrapped = sum(c["kind"] == "creative" for c in items), sum(c["manual"] for c in items)
    return {"all": len(items), "figures": len(items) - creative - wrapped, "creative": creative, "wrapped": wrapped}


def _count_text(n: dict, public: bool = False) -> str:
    """Für die geteilte Liste zählen noch verpackte Figuren einfach mit – dort geht es nur um „haben wir schon“."""
    figures = n["figures"] + (n["wrapped"] if public else 0)
    parts = []
    if figures:
        parts.append("1 Figur" if figures == 1 else f"{figures} Figuren")
    if n["creative"]:
        parts.append("1 Kreativ-Tonie" if n["creative"] == 1 else f"{n['creative']} Kreativ-Tonies")
    if n["wrapped"] and not public:
        parts.append(f"{n['wrapped']} noch verpackt")
    return " · ".join(parts)


# --- Seiten ------------------------------------------------------------------------------------

def _json():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.errorhandler(400)
def _bad(e):
    if request.method == "POST" and request.endpoint != "tonies.save_settings":
        return jsonify({"error": e.description}), 400
    return e


def _page(public: bool, closed: bool = False):
    """``public``: nur lesen, ohne eigene Namen. ``closed``: über den Tonie-Port, aber die Liste ist nicht geteilt."""
    from ..einkauf import look
    s = state()
    items = [] if closed else cards(public, s)
    n = counts(items)
    hits = False
    if not public:                               # wie oft gehört: nur im Haus, nie in der geteilten Liste
        p = gehoert.state()
        tot, last, on, now = gehoert.totals(p), gehoert.last_heard(p), gehoert.live(p), time.time()
        hits = bool(p["since"])
        for c in items:
            c["heard"] = _heard(tot.get(c["key"]), last.get(c["key"], 0), c["key"] in on, now)
    return render_template("tonies/index.html", look=look(), items=items, n=n, count_text=_count_text(n, public), public=public,
                           closed=closed, title=s["title"] or DEFAULTS["title"], synced=bool(s["sync"].get("at")),
                           outside=auth.tonie_request(), hits=hits), 404 if closed else 200


def _heard(total, last: int, on: bool, now: float) -> str:
    """„12× gehört · 5 Std 20 Min · zuletzt gestern“ für die Karte einer Figur („“ = noch nie gezählt)."""
    if not total or not total[0]:
        return "läuft gerade" if on else ""
    parts = [f"{total[0]}× gehört", gehoert.duration(total[1]), "läuft gerade" if on else "zuletzt " + gehoert.when(last, now)]
    return " · ".join(parts)


@bp.route("/hitliste")
def ranking():
    """Was wird am meisten gehört? Nur im Haus – über den Tonie-Port gibt es diese Seite nicht."""
    from ..einkauf import look
    gehoert.refresh()
    s, p, now = state(), gehoert.state(), time.time()
    zeit = request.args.get("zeit", "")
    zeit = zeit if zeit in dict(gehoert.PERIODS) else "30"
    by = "lang" if request.args.get("nach") == "lang" else "oft"
    boxes = gehoert.box_list(p)
    box = request.args.get("box", "")
    box = box if box in dict(boxes) else ""
    tot, last, on = gehoert.totals(p, gehoert.since_day(zeit), box), gehoert.last_heard(p), gehoert.live(p)
    rows = []
    for c in cards(False, s):
        if c["manual"]:
            continue                             # noch verpackt: kann nicht gelaufen sein und soll hier nicht auftauchen
        n, sec = tot.get(c["key"], (0, 0))
        when = gehoert.when(last.get(c["key"], 0), now)
        rows.append({**c, "n": n, "sec": sec, "last": last.get(c["key"], 0), "when": when, "live": on.get(c["key"], "")})
    top = sorted((r for r in rows if r["n"]), key=lambda r: ((-r["sec"], -r["n"]) if by == "lang" else (-r["n"], -r["sec"]),
                                                               tonie_api.norm(r["title"])))
    best = max([r["sec"] if by == "lang" else r["n"] for r in top] or [1])
    for r in top:
        often, long_ = f"{r['n']}×", gehoert.duration(r["sec"])
        wide = long_.replace(" Std", "\u00a0Std").replace(" Min", "\u00a0Min")     # groß rechts: Umbruch nur zwischen Stunden und Minuten
        r["pct"] = max(3, round(100 * (r["sec"] if by == "lang" else r["n"]) / best))
        r["big"], small = (wide, often) if by == "lang" else (often, long_)
        r["facts"] = [small] if r["live"] else [small, "zuletzt " + r["when"]]      # was läuft, trägt schon die Marke „läuft“
    rest = sorted((r for r in rows if not r["n"]), key=lambda r: (-r["last"], tonie_api.norm(r["title"])))
    since = date.fromtimestamp(p["since"]) if p["since"] else None
    return render_template(
        "tonies/ranking.html", look=look(), periods=gehoert.PERIODS, zeit=zeit, by=by, boxes=boxes, box=box, top=top, rest=rest,
        running=[(r["title"], r["live"]) for r in rows if r["live"]], total_n=sum(r["n"] for r in top),
        total_time=gehoert.duration(sum(r["sec"] for r in top)), error=p["error"], stand=p["at"], counted=bool(p["since"]),
        since=f"{since.day}. {MONTHS[since.month - 1]} {since.year}" if since else "", ha_ok=integrations.configured("homeassistant"),
        min_seconds=gehoert.MIN, gap_minutes=gehoert.GAP // 60)


@bp.route("/")
def index():
    last = state()["sync"]
    stale = time.time() - max(last.get("at", 0), last.get("tried", 0)) > SYNC_EVERY * 2
    if stale and integrations.configured("homeassistant") and not _sync_lock.locked():
        try:                                     # lange nicht abgeglichen (frisch eingerichtet, Dienst war aus): jetzt
            sync()
        except Exception:
            log.exception("Abgleich beim Öffnen fehlgeschlagen")
    return _page(public=False)


@bp.route("/liste")
def public():
    """Nur die Liste, nur lesen. Über den Tonie-Port ohne Anmeldung – aber nur, wenn „Liste teilen“ an ist."""
    return _page(public=True, closed=auth.tonie_request() and not state()["share"])


def _hit(e: dict, have: set) -> dict:
    meta = [x for x in (_years(e["age"]) if e.get("age") else "", f"{e['minutes']} Min" if e.get("minutes") else "",
                        tonie_api.CATEGORIES.get(e.get("category", ""), ""), _lang(e.get("lang", ""))) if x]
    return {"article": e["article"], "series": e.get("series", ""), "title": e.get("title") or e.get("series", ""),
            "image": e.get("image", ""), "meta": " · ".join(meta), "have": e["article"] in have}


@bp.route("/search", methods=["POST"], endpoint="search")
def search_route():
    """Figuren im Katalog suchen, um eine von Hand aufzunehmen."""
    text = _text(_json().get("q"), 80)
    if len(tonie_api.norm(text).replace(" ", "")) < 2:
        abort(400, "Bitte mindestens zwei Buchstaben – Serie oder Titel.")
    if not tonie_api.index()["items"]:
        try:
            tonie_api.refresh()
        except IntegrationError as e:
            return jsonify({"error": f"Der Katalog ist gerade nicht erreichbar ({e})"}), 502
    have = {f.get("article") for f in state()["figures"].values() if f.get("article")}
    return jsonify({"q": text, "hits": [_hit(e, have) for e in tonie_api.search(text)]})


@bp.route("/add", methods=["POST"])
def add():
    """Noch verpackte Figur aus dem Katalog aufnehmen."""
    article = str(_json().get("article") or "").strip()
    e = tonie_api.lookup(article) if tonie_api.ARTICLE.match(article) else None
    if not e or not e.get("stock"):
        abort(400, "Diese Figur steht nicht im Katalog.")
    tracks = tonie_api.tracks([article])
    with storage.locked(STORE, DEFAULTS) as s:
        if any(f.get("article") == article for f in s["figures"].values()):
            abort(400, "Diese Figur steht schon in der Liste.")
        if sum(f.get("source") == "manual" for f in s["figures"].values()) >= MANUAL_MAX:
            abort(400, "Zu viele von Hand eingetragene Figuren.")
        key = "m:" + article
        f = s["figures"][key] = {"key": key, "source": "manual", "kind": "content", "name": e.get("title") or e.get("series") or "Tonie",
                                 "article": article, "lang": e.get("lang", ""), "added": int(time.time())}
        _enrich(f, tracks)
    kick_details()
    return jsonify({"ok": True, "key": key})


@bp.route("/remove", methods=["POST"])
def remove():
    """Noch verpackte (von Hand eingetragene) Figur wieder entfernen – was aus Home Assistant kommt, lässt sich nur
    ausblenden."""
    key = str(_json().get("key") or "")
    if not KEY.match(key) or not key.startswith("m:"):
        abort(400, "Diese Figur lässt sich hier nicht entfernen.")
    with storage.locked(STORE, DEFAULTS) as s:
        gone = s["figures"].pop(key, None)
        s["hidden"] = [k for k in s["hidden"] if k != key]
    return jsonify({"ok": bool(gone)})


# --- Einrichtung (nur Admin) ----------------------------------------------------------

@bp.route("/settings")
def settings():
    s = state()
    hidden, now = set(s["hidden"]), time.time()
    rows = sorted(({**_card(f, False, now), "hidden": k in hidden, "gone": f.get("gone"), "has_desc": bool(f.get("desc")),
                    "tried": bool(f.get("desc_at")), "added": f.get("added", 0)} for k, f in s["figures"].items()),
                  key=lambda c: (c["kind"] == "creative", tonie_api.norm(c["series"] or c["title"]), tonie_api.norm(c["title"])))
    cat = tonie_api.index()
    p = gehoert.state()
    heard = {"since": p["since"], "at": p["at"], "error": p["error"], "boxes": [b["name"] for b in p["boxes"].values()],
             "count": sum(c[0] for c in gehoert.totals(p).values()), "min": gehoert.MIN, "gap": gehoert.GAP // 60}
    return render_template("tonies/settings.html", s=s, rows=rows, n=counts(cards(False, s)), port=tonie_port(), heard=heard,
                           ha_ok=integrations.configured("homeassistant"), catalog_at=cat.get("at") or 0,
                           catalog_count=len(cat.get("items") or {}), title_max=TITLE_MAX,
                           waiting=sum(1 for f in s["figures"].values() if f.get("web") and not f.get("desc") and not f.get("desc_at")))


@bp.route("/settings", methods=["POST"])
def save_settings():
    f = request.form
    act = f.get("act", "save")
    if act in ("sync", "catalog"):
        got = sync(catalog=act == "catalog")
        if act == "sync" and not got["error"]:
            heard = gehoert.read()               # die Hitliste gleich mit auf Stand bringen
            if heard["error"]:
                flash(f"Hitliste: {heard['error']}", "error")
        if got["error"]:
            flash(f"Abgleich: {got['error']}", "error")
        elif got["catalog_error"]:
            flash(f"Abgeglichen ({got['count']} aus Home Assistant) – der Katalog war aber nicht erreichbar: {got['catalog_error']}", "error")
        else:
            flash(f"Abgeglichen: {got['count']} Tonies aus Home Assistant.", "ok")
    elif act in ("hide", "show"):
        key = f.get("key", "")
        with storage.locked(STORE, DEFAULTS) as s:
            if KEY.match(key) and key in s["figures"]:
                s["hidden"] = [k for k in s["hidden"] if k != key] + ([key] if act == "hide" else [])
    elif act == "remove":
        key = f.get("key", "")
        with storage.locked(STORE, DEFAULTS) as s:
            if KEY.match(key) and key.startswith("m:"):
                s["figures"].pop(key, None)
                s["hidden"] = [k for k in s["hidden"] if k != key]
        flash("Entfernt.", "ok")
    else:
        with storage.locked(STORE, DEFAULTS) as s:
            s["share"] = f.get("share") == "1"
            s["title"] = _text(f.get("title"), TITLE_MAX) or DEFAULTS["title"]
        flash("Gespeichert.", "ok")
    return redirect(url_for(".settings"))


def summary() -> str | tuple[str, str]:
    s = state()
    if not s["figures"]:
        if not integrations.configured("homeassistant"):
            return "Braucht Home Assistant mit der Integration „Toniebox“"
        return (f"Abgleich: {s['sync']['error']}", "warn") if s["sync"].get("error") else "Noch nicht abgeglichen"
    text = _count_text(counts(cards(False, s))) or "Alle ausgeblendet"
    if s["share"]:
        text += " · Liste geteilt"
    # ein einzelner verpasster Abgleich ist kein Grund zur Sorge – erst, wenn es einen Tag lang nicht klappt
    if s["sync"].get("error") and time.time() - s["sync"].get("at", 0) > 86400:
        return f"{text} · Abgleich klemmt: {s['sync']['error']}", "warn"
    return text


TOOL = Tool(
    slug="tonies", name="Tonies", icon="🧸", blueprint=bp, endpoint="tonies.index", summary=summary,
    description="Welche Tonie-Figuren haben wir schon? Liste mit Bild und Beschreibung, zum Teilen mit der Familie.",
    jobs=[("abgleich", SYNC_EVERY, sync_job), ("gehoert", gehoert.EVERY, gehoert.read_job)],
    about="Welche Tonie-Figuren haben wir schon? Liste mit Bild, Alter, Laufzeit und Inhalt – damit niemand eine Figur doppelt "
          "kauft. Der Bestand kommt von selbst aus dem Tonie-Konto. Die Liste lässt sich ohne Anmeldung mit Großeltern und Paten "
          "teilen; die Hitliste zeigt, was am meisten gehört wird.",
    needs=["homeassistant"],
    more=("tonies.settings", "Tonies → Einrichten: Liste teilen"),
    note="In Home Assistant muss die Integration „Toniebox“ (über HACS) mit dem Tonie-Konto eingerichtet sein.",
)
