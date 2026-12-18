"""Tonies: Katalog aller Figuren und der Beschreibungstext von der Produktseite.

- Katalog: die offene Liste „tonies-json“ (github.com/toniebox-reverse-engineering/tonies-json) – je Artikelnummer Serie,
  Titel, Alter, Laufzeit, Bild, Titelliste und die Adresse der Produktseite. Sie ist rund 8 MB groß; geholt wird sie
  höchstens einmal pro Woche und verkleinert im Datenverzeichnis abgelegt (tonies/katalog.json ohne, tonies/titel.json
  mit den Titellisten – die braucht nur, wer eine neue Figur aufnimmt).
- Produktseite bei tonies.com: Die Seite trägt ihre Daten als JSON in sich (__NEXT_DATA__). Daraus kommt der
  Beschreibungstext. Aufgehoben wird nur ein kurzer Anriss (excerpt), der ganze Text bleibt bei tonies.com.
"""

from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import unicodedata

from .. import storage
from . import IntegrationError
from .http import request

CATALOG_URL = os.environ.get(
    "TONIES_CATALOG_URL", "https://raw.githubusercontent.com/toniebox-reverse-engineering/tonies-json/release/toniesV2.json")
WEB_PREFIX = os.environ.get("TONIES_WEB_PREFIX", "https://tonies.com/")       # nur Produktseiten von hier werden gelesen
# Bilder lädt der Browser direkt – nur von den Adressen, die tonies selbst nutzt (und über https)
IMAGE_HOSTS = ("tonies.de", "tonies.com", "tonie.cloud", "commercetools.com", "cloudinary.com", "shopify.com")
CATEGORIES = {"audio-play": "Hörspiel", "audio-book": "Hörbuch", "audiobook": "Hörbuch", "music": "Musik",
              "audio-play-songs": "Hörspiel mit Liedern", "audio-book-songs": "Hörbuch mit Liedern",
              "audio-play-educational": "Wissen", "creative-tonie": "Kreativ-Tonie", "creative tonie": "Kreativ-Tonie",
              "clever tonie": "Wissen"}
ARTICLE = re.compile(r"^[0-9][0-9-]{3,13}$")
TRACKS_MAX, TEXT_MAX = 60, 160
_lock = threading.Lock()
_index: dict = {"mtime": None, "data": None}


def _dir():
    return storage.DATA_DIR / "tonies"


def _write(name: str, data) -> None:
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / (name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, d / name)


def _text(value, limit: int = TEXT_MAX) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def image_url(value) -> str:
    """Bildadresse nur, wenn sie über https von einer der bekannten Bild-Adressen kommt – sonst leer."""
    url = str(value or "").strip()
    m = re.match(r"^https://([A-Za-z0-9.-]+)(/[^\s\"'<>]*)?$", url)
    if not m or len(url) > 400:
        return ""
    host = m.group(1).lower()
    return url if any(host == h or host.endswith("." + h) for h in IMAGE_HOSTS) else ""


def web_url(value) -> str:
    """Adresse der Produktseite – nur von tonies.com."""
    url = str(value or "").strip()
    return url if url.startswith(WEB_PREFIX) and len(url) <= 300 and not re.search(r"[\s\"'<>]", url) else ""


def norm(text: str) -> str:
    """Zum Suchen: klein, ohne Akzente und Satzzeichen („Blümchen“ = „blumchen“ = „Bluemchen“)."""
    t = str(text or "").lower().replace("ß", "ss").replace("ae", "a").replace("oe", "o").replace("ue", "u")
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def minutes(runtime) -> int:
    """Laufzeit in Minuten. Der Katalog führt Figuren in Minuten, reine Hörinhalte in Sekunden."""
    try:
        n = int(float(runtime or 0))
    except (TypeError, ValueError):
        return 0
    if n > 400:
        n = round(n / 60)
    return n if 0 < n <= 600 else 0


def _entry(article: str, d: dict) -> dict:
    try:
        age = int(d.get("age") or 0)
    except (TypeError, ValueError):
        age = 0
    try:
        release = int(d.get("release") or 0)
    except (TypeError, ValueError):
        release = 0
    series, episode = _text(d.get("series")), _text(d.get("episode"))
    return {"article": article, "series": series, "title": episode, "age": age if 0 <= age <= 18 else 0,
            "minutes": minutes(d.get("runtime")), "category": str(d.get("category") or "").lower()[:40],
            "lang": str(d.get("language") or "").lower()[:8], "stock": d.get("origin") == "stock",
            "image": image_url(d.get("image")), "web": web_url(d.get("web")), "release": release}


def build(raw) -> tuple[dict, dict]:
    """Rohdaten (toniesV2.json) → (Figuren je Artikelnummer, Titellisten je Artikelnummer)."""
    if not isinstance(raw, list):
        raise IntegrationError("Tonie-Katalog: unerwartetes Format.")
    items, tracks = {}, {}
    for a in raw:
        if not isinstance(a, dict):
            continue
        article = str(a.get("article") or "").strip()
        data = [d for d in (a.get("data") or []) if isinstance(d, dict)]
        if not ARTICLE.match(article) or not data:
            continue
        d = next((x for x in data if str(x.get("language") or "").startswith("de")), data[0])
        if str(d.get("category") or "").lower() == "system" or not (d.get("series") or d.get("episode")):
            continue
        items[article] = _entry(article, d)
        t = [_text(x) for x in (d.get("track-desc") or []) if _text(x)][:TRACKS_MAX]
        if t:
            tracks[article] = t
    if len(items) < 10:
        raise IntegrationError("Tonie-Katalog: kaum Einträge – vermutlich nicht die richtige Datei.")
    return items, tracks


def refresh() -> dict:
    """Katalog neu holen und ablegen. Liefert {count, at}."""
    status, raw = request("GET", CATALOG_URL, timeout=60)
    if status != 200:
        raise IntegrationError(f"Tonie-Katalog: HTTP {status}.")
    items, tracks = build(raw)
    del raw
    now = int(time.time())
    with _lock:
        _write("titel.json", tracks)
        _write("katalog.json", {"at": now, "items": items})
        _index.update(mtime=None, data=None)
    return {"count": len(items), "at": now}


def index() -> dict:
    """{at, items: {Artikelnummer: Figur}} – leer, solange noch kein Katalog geholt wurde. Bleibt im Speicher, bis sich
    die Datei ändert."""
    path = _dir() / "katalog.json"
    with _lock:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return {"at": 0, "items": {}}
        if _index["data"] is None or _index["mtime"] != mtime:
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                return {"at": 0, "items": {}}
            for e in data.get("items", {}).values():
                e["n"] = norm(f"{e.get('series', '')} {e.get('title', '')}")
            _index.update(mtime=mtime, data=data)
        return _index["data"]


def age() -> float:
    """Alter des abgelegten Katalogs in Sekunden (unendlich, wenn es keinen gibt)."""
    at = index().get("at") or 0
    return time.time() - at if at else float("inf")


def lookup(article: str) -> dict | None:
    return index()["items"].get(str(article or "").strip())


def tracks(articles) -> dict[str, list[str]]:
    """Titellisten zu den genannten Artikelnummern (liest die zweite Datei nur dafür ein). Figuren ohne Liste fehlen."""
    want = {str(a).strip() for a in articles or [] if a}
    if not want:
        return {}
    try:
        with open(_dir() / "titel.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for a in want:
        got = data.get(a) if isinstance(data, dict) else None
        if isinstance(got, list):
            out[a] = [_text(t) for t in got if _text(t)][:TRACKS_MAX]
    return out


def search(query: str, limit: int = 30) -> list[dict]:
    """Figuren zum Anfassen (keine reinen Hörinhalte), deren Serie oder Titel alle Wörter enthält – deutsche zuerst,
    neuere vor älteren. Eine Artikelnummer findet genau diese Figur."""
    q = str(query or "").strip()
    items = index()["items"]
    if ARTICLE.match(q) and q in items:
        return [items[q]]
    words = norm(q).split()
    if not words:
        return []
    hits = [e for e in items.values() if e.get("stock") and all(w in e.get("n", "") for w in words)]
    hits.sort(key=lambda e: (not e.get("lang", "").startswith("de"), -(e.get("release") or 0), e.get("n", "")))
    return hits[:limit]


# --- Produktseite ---------------------------------------------------------------------------

_NEXT = re.compile(rb'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


# Absatzende, Zeilenumbruch oder eine fette Zeile für sich (so beginnen die Texte: Überschrift, dann Absätze)
_BREAK = re.compile(r"(?i)</(?:p|div|li|h[1-6])\s*>|<br\s*/?>|</(?:b|strong)\s*>\s*(?=\n|<p\b|<br\b|<div\b)")


def excerpt(text, limit: int = 280) -> str:
    """Kurzer Anriss eines Beschreibungstexts: ohne Auszeichnung, am Satzende gekürzt (sonst am Wort, mit „…“).
    Eine Überschrift ohne Satzzeichen bekommt einen Punkt, damit sie nicht mit dem ersten Satz verschmilzt."""
    t = html.unescape(re.sub(r"<[^>]+>", " ", _BREAK.sub("\x00", str(text or ""))))
    t = re.sub(r"[#*_`]+", "", t)
    out = ""
    for part in t.split("\x00"):
        part = re.sub(r"\s+", " ", part).strip()
        if part:
            out += ("" if not out else " " if out[-1] in ".!?:…" else ". ") + part
    t = out
    if len(t) <= limit:
        return t
    cut = t[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if end >= limit * 0.45:
        return cut[:end + 1]
    return cut[:cut.rfind(" ")].rstrip(",;:–- ") + " …"


def product(url: str) -> dict | None:
    """Angaben von der Produktseite: {description, age, minutes, genre, series, name}. None, wenn es die Seite nicht
    (mehr) gibt oder sie keine Produktdaten trägt."""
    url = web_url(url)
    if not url:
        return None
    status, body = request("GET", url, headers={"Accept": "text/html"}, timeout=25, raw=True)
    if status in (404, 410):
        return None
    if status != 200:
        raise IntegrationError(f"tonies.com: HTTP {status}.")
    m = _NEXT.search(body or b"")
    if not m:
        return None
    try:
        p = json.loads(m.group(1))["props"]["pageProps"]["product"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(p, dict):
        return None
    label = lambda v: _text(v.get("label")) if isinstance(v, dict) else ""  # noqa: E731
    try:
        age_min = int(p.get("ageMin") or 0)
    except (TypeError, ValueError):
        age_min = 0
    return {"description": excerpt(p.get("description")), "age": age_min if 0 <= age_min <= 18 else 0,
            "minutes": minutes(p.get("runTime")), "genre": label(p.get("genre")), "series": label(p.get("series")),
            "name": _text(p.get("name"))}
