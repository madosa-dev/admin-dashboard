"""Bücher: Was bringt ein Buch beim Weiterverkaufen? ISBN eingeben, den Strichcode scannen oder nach Titel und Autor
suchen (Handy-Seite im Aussehen der Familien-Seiten, auch für das Familien-Konto).

- Ein Buch heißt hier „ref“: die ISBN-13 oder – für Bücher ohne ISBN aus der Titelsuche – „dnb:<Katalognummer>“.
- Ausgabe: Titel, Verlag, Jahr, Einband, Ausgabe-Vermerk und Neupreis von der Deutschen Nationalbibliothek, sonst von
  Open Library. Frühere Ausgaben desselben Titels zeigen, ob es die Erstausgabe ist; Lizenz- und Buchclub-Ausgaben
  werden erkannt. Welcher Druck ein Exemplar ist, steht in keiner Datenbank – das gibt man an („Dein Exemplar“: Zustand,
  1. Auflage/Druck, Schutzumschlag, signiert, Notiz).
- Markt (optional, eBay-Schlüssel unter Einstellungen): aktuelle Angebote zur ISBN; gibt es dazu fast nichts (oder hat
  das Buch keine ISBN), Angebote zu Titel und Autor. Getrennt nach „Erstausgabe“ und „signiert“ im Titel; Pakete und
  Hörbücher zählen nicht. Daraus eine Spanne nach festen Regeln.
- Schätzung (optional, KI-Aufgabe aus Home Assistant, z. B. Claude): Erlös beim Weiterverkaufen privat und beim Ankauf
  (momox & Co.), Empfehlung, wo es sich lohnt, Begründung, woran man den wertvollen Druck erkennt.
- Verlauf „Zuletzt geprüft“ mit Summe – praktisch, wenn man einen Stapel zum Verkaufen durchgeht.
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for

from ... import auth, cache, integrations, storage
from ...integrations import IntegrationError, buch_api
from .. import Tool

bp = Blueprint("buecher", __name__)
log = logging.getLogger("buecher")
STORE = "buecher"
# ki.set fehlt = noch nie eingestellt → dieselbe KI-Aufgabe wie beim Einkaufen
DEFAULTS = {"ki": {}, "calls": {"day": "", "n": 0}, "history": []}
HISTORY_MAX = 60
AI_DAY_MAX = 100              # Sicherung gegen Kosten: höchstens so viele Schätzungen am Tag
AI_KEEP = 30 * 86400          # so lange gilt eine Schätzung für dasselbe Buch mit denselben Angaben
META_TTL, MARKET_TTL, SEARCH_TTL = 86400, 6 * 3600, 3600
SEARCH_MAX = 40

LEVELS = {"neu": "Neu / wie neu", "sehr_gut": "Sehr gut", "gut": "Gut", "gebraucht": "Gebraucht", "stark": "Stark gebraucht"}
FIRST = {"ja": "Ja", "nein": "Nein", "": "Weiß nicht"}
JACKET = {"ja": "Ja", "nein": "Nein", "": "Weiß nicht"}
SIGNED = {"": "Nein", "signiert": "Signiert", "widmung": "Mit Widmung"}
SURE = ("hoch", "mittel", "niedrig")
VERDICTS = ("privat", "ankauf", "sammler", "lohnt_nicht")
REF_DNB = re.compile(r"^dnb:(\d{6,12}X?)$")

FIRST_RE = re.compile(r"erstausgabe|erstauflage|erste\s+auflage|\b1\.\s*(auflage|aufl|druck|ausgabe)|erstdruck|"
                      r"first\s+edition|\b1st\s+(edition|ed\b|print)|first\s+printing", re.I)
SIGNED_RE = re.compile(r"signiert|signed|signatur|autogramm|widmung|handsigniert", re.I)
LOT_RE = re.compile(r"konvolut|paket|sammlung|\bset\b|\bband\s*\d+\s*(-|–|bis)\s*\d+|\b\d+\s*(bücher|bände|bde)\b|"
                    r"komplett|reihe\s+\d|\bbundle\b|\blot\b", re.I)
MEDIA_RE = re.compile(r"hörbuch|hörspiel|audio|\bcd\b|\bdvd\b|\bmp3\b|e-?book|kindle", re.I)
JOBS_MAX = 20                 # so viele Schätzungen dürfen gleichzeitig warten
JOB_KEEP = 600                # so lange bleibt das Ergebnis eines Auftrags abrufbar (Sekunden)
_jobs: dict[str, dict] = {}   # Schlüssel (Buch + Angaben) → {state: running|done|error, est, error, at}
_jobs_lock = threading.Lock()
_queue: queue.Queue = queue.Queue()
_worker: list[threading.Thread] = []


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def ki_entity() -> str:
    """KI-Aufgabe für Schätzungen; nie eingestellt → die vom Einkaufen."""
    if not integrations.configured("homeassistant"):
        return ""
    ki = state()["ki"]
    if not ki.get("set"):
        return storage.load("einkauf").get("ki", {}).get("entity", "") or ""
    return ki.get("entity", "")


# --- Eingaben -----------------------------------------------------------------------

def parse_ref(raw) -> str | None:
    """ISBN (10/13, mit Strichen) → ISBN-13; „dnb:123…“ bleibt; sonst None."""
    raw = str(raw or "").strip()
    return raw if REF_DNB.match(raw) else buch_api.isbn13(raw)


def exemplar(data) -> dict:
    """Angaben zum Exemplar aus dem Formular – nur bekannte Werte."""
    data = data if isinstance(data, dict) else {}
    pick = lambda key, allowed, default: data.get(key) if data.get(key) in allowed else default  # noqa: E731
    note = re.sub(r"\s+", " ", str(data.get("notiz") or "")).strip()[:200]
    return {"zustand": pick("zustand", LEVELS, "gut"), "erst": pick("erst", FIRST, ""), "umschlag": pick("umschlag", JACKET, ""),
            "sign": pick("sign", SIGNED, ""), "notiz": note}


def _ex_key(ref: str, ex: dict) -> str:
    return hashlib.sha1(json.dumps([ref, ex], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def _ref_of(h: dict) -> str:
    return h.get("ref") or h.get("isbn") or ""       # Einträge bis 0.21 hatten nur „isbn“


# --- Nachschlagen ----------------------------------------------------------------------

def _safe(fn, *args):
    try:
        return fn(*args), ""
    except IntegrationError as e:
        return None, str(e)


def _meta(ref: str) -> dict:
    """Buchdaten und frühere Ausgaben (DNB + Open Library), einen Tag gemerkt (unvollständige nur 10 Minuten)."""
    def fetch():
        if ref.startswith("dnb:"):
            dnb, dnb_err = _safe(buch_api.dnb_by_idn, ref[4:])
            ol, ol_err = None, ""
            if dnb_err:
                raise IntegrationError("Die Nationalbibliothek ist gerade nicht erreichbar.")
        else:
            with ThreadPoolExecutor(2) as ex:
                f_dnb, f_ol = ex.submit(_safe, buch_api.dnb_lookup, ref), ex.submit(_safe, buch_api.openlibrary, ref)
                (dnb, dnb_err), (ol, ol_err) = f_dnb.result(), f_ol.result()
            if dnb is None and ol is None and dnb_err and ol_err:
                raise IntegrationError("Nationalbibliothek und Open Library sind gerade nicht erreichbar.")
        earlier, err = [], ""
        if dnb:
            earlier, err = _safe(buch_api.dnb_earlier, dnb)
            earlier = earlier or []
        return {"book": _book(ref, dnb, ol), "earlier": earlier, "errors": [e for e in (dnb_err, ol_err, err) if e], "at": time.time()}
    key = f"buecher:meta:{ref}"
    hit = cache.cached(key, META_TTL, fetch)
    if hit["errors"] and time.time() - hit["at"] > 600:
        cache.clear(key)
        hit = cache.cached(key, META_TTL, fetch)
    return hit


def _book(ref: str, dnb: dict | None, ol: dict | None) -> dict | None:
    if not dnb and not ol:
        return None
    d, o = dnb or {}, ol or {}
    isbn = "" if ref.startswith("dnb:") else ref
    isbn = isbn or next(iter(d.get("isbns") or []), "")
    title = d.get("title") or o.get("title") or ""
    orig = d.get("original_title") or ""
    if orig and buch_api._norm_title(orig) == buch_api._norm_title(title):
        orig = ""
    if not orig and o.get("work_title") and buch_api._norm_title(o["work_title"]) != buch_api._norm_title(title):
        orig = o["work_title"]
    series = d.get("series", "")
    if buch_api._norm_title(series).split(" ")[0:1] == buch_api._norm_title(d.get("publisher", "")).split(" ")[0:1]:
        series = ""                                   # Verlagsreihe ohne Namen („Carlsen ; 5401“) sagt nichts
    binding = d.get("binding") or o.get("format") or ""
    hard = d.get("hardcover")
    if hard is None and o.get("format"):
        hard = bool(re.search(r"hard|gebunden", o["format"], re.I))
    author = d.get("author") or o.get("author") or ""
    return {"ref": ref, "isbn": isbn, "isbn10": buch_api.isbn10(isbn) if isbn else "", "title": title,
            "subtitle": d.get("subtitle") or o.get("subtitle") or "", "author": author,
            "author_last": d.get("author_last") or (author.split(",")[0].split(" ")[-1] if author else ""),
            "publisher": d.get("publisher") or o.get("publisher") or "",
            "place": d.get("place", ""), "year": d.get("year") or o.get("year"), "edition": d.get("edition") or o.get("edition") or "",
            "binding": binding, "hardcover": hard, "pages": d.get("pages") or o.get("pages") or "", "price": d.get("price"),
            "series": series, "license": bool(d.get("license")), "original_title": orig,
            "first_year": o.get("first_year"), "lang": d.get("lang", ""), "orig_lang": d.get("orig_lang", ""),
            "dnb": buch_api.dnb_link(d.get("idn", "")), "covers": buch_api.covers(isbn) if isbn else [],
            "sources": [s for s, v in (("Nationalbibliothek", dnb), ("Open Library", ol)) if v]}


def _printing(edition: str) -> int | None:
    """„6. Aufl.“ → 6, „1. Auflage“ → 1."""
    m = re.search(r"(\d+)\.\s*(aufl|auflage|druck)", edition or "", re.I)
    return int(m.group(1)) if m else None


def _pub_key(p: str) -> str:
    return re.sub(r"[^a-zäöüß]", "", (p or "").lower().split(" ")[0])[:10]


def _earliest(earlier: list[dict], publisher: str) -> dict | None:
    """Frühere Ausgabe, die als Erstausgabe gilt: am liebsten die älteste desselben Verlags (Taschenbuch → gebundene
    Ausgabe), sonst die älteste, die keine Lizenzausgabe ist. Einzelne falsch datierte Fremdeinträge stören so weniger."""
    if not earlier:
        return None
    base = [e for e in earlier if not e["license"]] or earlier
    same = [e for e in base if _pub_key(e["publisher"]) and _pub_key(e["publisher"]) == _pub_key(publisher)]
    return (same or base)[0]


def first_edition(book: dict, earlier: list[dict]) -> dict:
    """Ist das die Erstausgabe? {state: erst|spaeter|lizenz|unklar, text, first}."""
    year, pub = book.get("year"), book.get("publisher") or "dem Verlag"
    de = bool(book.get("orig_lang")) and book.get("orig_lang") != book.get("lang")       # Übersetzung: „deutsche Erstausgabe“
    n = _printing(book.get("edition", ""))
    first = _earliest(earlier, pub)
    what = "diese ISBN gehört" if book.get("isbn") else "diese Ausgabe ist"
    if book.get("license"):
        return {"state": "lizenz", "first": first,
                "text": "Lizenz- oder Buchclub-Ausgabe – meist weniger gesucht als die Ausgabe des Verlags."}
    old = " Ältere Ausgaben fehlen dort oft – vollständig gesammelt wird erst seit 1913."
    if first:
        bits = ", ".join(x for x in (first["binding"], first["edition"]) if x)
        return {"state": "spaeter", "first": first,
                "text": f"Nicht die{' deutsche' if de else ''} Erstausgabe: zuerst {first['year']} bei {first['publisher'] or 'einem Verlag'}"
                        + (f" ({bits})" if bits else "") + "." + (old if first["year"] <= 1920 else "")}
    if n and n > 1:
        return {"state": "spaeter", "first": None, "text": f"Laut Nationalbibliothek die {n}. Auflage."}
    if book.get("dnb") and year:
        return {"state": "erst" if year > 1920 else "unklar", "first": None,
                "text": f"Früheste Ausgabe bei der Nationalbibliothek ({year}, {pub}) – {what} zur"
                        f"{' deutschen' if de else ''} Erstausgabe." if year > 1920 else
                        f"Früheste Ausgabe bei der Nationalbibliothek ({year}, {pub}).{old}"}
    fy = book.get("first_year")
    if year and fy and year == fy:
        return {"state": "erst", "first": None, "text": f"Erschienen im Jahr der Ersterscheinung ({fy})."}
    if year and fy and year > fy:
        return {"state": "spaeter", "first": None, "text": f"Erstmals erschienen {fy}, diese Ausgabe {year}."}
    return {"state": "unklar", "first": None, "text": "Ob das die Erstausgabe ist, ist nicht bekannt."}


# --- Suche nach Titel und Autor ----------------------------------------------------------------

def search(text: str, oldest: bool = False) -> dict:
    """{results: [{ref, isbn, title, subtitle, author, publisher, year, binding, edition, license}], total, source}."""
    def fetch():
        recs, total = buch_api.dnb_search(text, oldest, SEARCH_MAX)
        out, seen = [], set()
        for r in recs:
            ref = r["isbns"][0] if r["isbns"] else f"dnb:{r['idn']}"
            if ref in seen or not REF_DNB.match(ref) and not buch_api.isbn13(ref):
                continue
            seen.add(ref)
            out.append({"ref": ref, "isbn": r["isbns"][0] if r["isbns"] else "", "title": r["title"], "subtitle": r["subtitle"],
                        "author": r["author"], "publisher": r["publisher"], "year": r["year"] or r["year_raw"],
                        "binding": r["binding"], "edition": r["edition"], "license": r["license"]})
        if out:
            return {"results": out, "total": total, "source": "dnb"}
        ol = buch_api.openlibrary_search(text)                # Bücher, die die DNB nicht kennt (oft englische)
        return {"results": [{"ref": x["isbn"], "isbn": x["isbn"], "title": x["title"], "subtitle": "", "author": x["author"],
                             "publisher": "", "year": x["year"], "binding": "", "edition": "", "license": False} for x in ol],
                "total": len(ol), "source": "ol"}
    return cache.cached(f"buecher:search:{int(oldest)}:{text.lower()}", SEARCH_TTL, fetch)


# --- Markt (eBay) ------------------------------------------------------------------------

def _quart(prices: list[float]) -> dict:
    p = sorted(prices)
    if not p:
        return {"n": 0}
    at = lambda q: p[min(len(p) - 1, max(0, round(q * (len(p) - 1))))]  # noqa: E731
    return {"n": len(p), "lo": p[0], "q1": at(.25), "med": at(.5), "q3": at(.75), "hi": p[-1]}


def _skip(title: str) -> bool:
    return bool(LOT_RE.search(title) or MEDIA_RE.search(title))


def _title_query(book: dict) -> str:
    """Suchbegriff für Angebote ohne ISBN: Haupttitel (ohne Untertitel) und Nachname."""
    main = re.split(r"\s[-–:]\s|\s*[:(]", book.get("title") or "")[0].strip()[:60]
    return f"{main} {book.get('author_last') or ''}".strip() if main else ""


def _matches(item_title: str, book: dict) -> bool:
    """Passt ein Angebot zum Buch? Die markanten Wörter des Titels müssen drinstehen."""
    have = buch_api._norm_title(item_title)
    words = [w for w in buch_api._norm_title(re.split(r"\s[-–:]\s|\s*[:(]", book.get("title") or "")[0]).split() if len(w) > 3][:3]
    if not words:
        last = buch_api._norm_title(book.get("author_last") or "")
        return bool(last) and last in have
    return all(w in have for w in words)


def market(ref: str, book: dict | None) -> dict | None:
    """Angebote bei eBay, eingeteilt; None ohne eBay-Schlüssel oder Buchdaten. Fehler stehen in „err“.
    by = „isbn“ (genau diese Ausgabe) oder „titel“ (Titel und Autor, auch andere Ausgaben)."""
    if not integrations.configured("ebay") or not book:
        return None
    isbn = book.get("isbn") or ""

    def fetch():
        eb = integrations.ebay()
        items, total, by = [], 0, "isbn"
        if isbn:
            found = eb.search(isbn)
            items, total = found["items"], found["total"]
            if len(items) < 5 and book.get("isbn10"):
                seen = {x["id"] for x in items}
                items += [x for x in eb.search(book["isbn10"])["items"] if x["id"] not in seen]
                total = max(total, len(items))
        q = _title_query(book)
        if sum(not _skip(x["title"]) for x in items) < 2 and q:      # zur ISBN fast nichts: Titel und Autor
            seen = {x["id"] for x in items}
            more = [x for x in eb.search(q)["items"] if x["id"] not in seen and _matches(x["title"], book)]
            items, total, by = items + more, len(items) + len(more), "titel"
        return {"total": total, "items": items, "by": by, "query": q if by == "titel" else isbn}
    try:
        raw = cache.cached(f"buecher:ebay:{ref}", MARKET_TTL, fetch)
    except IntegrationError as e:
        return {"err": str(e), "total": 0, "groups": {}, "items": [], "lots": 0, "by": "isbn"}
    groups = {"normal": [], "erst": [], "sign": []}
    shown, lots = [], 0
    for it in raw["items"]:
        t = it["title"]
        if _skip(t):
            lots += 1
            continue
        tags = [tag for tag, rx in (("erst", FIRST_RE), ("sign", SIGNED_RE)) if rx.search(t)]
        for g in tags or ["normal"]:
            groups[g].append(it["price"])
        shown.append({**it, "tags": tags})
    shown.sort(key=lambda x: x["price"])
    return {"err": "", "total": raw["total"], "lots": lots, "groups": {k: _quart(v) for k, v in groups.items()},
            "items": shown[:12], "by": raw["by"], "search": f"https://www.ebay.de/sch/i.html?_nkw={urllib.parse.quote_plus(raw['query'])}"}


def rule_value(m: dict | None, ex: dict) -> dict | None:
    """Spanne aus den Angeboten: vergleichbare Gruppe, nach Zustand das untere oder obere Feld.
    Angebotspreise liegen meist über dem, was am Ende bezahlt wird – deshalb höchstens bis zum Median (außer „neu“)."""
    if not m or m.get("err"):
        return None
    g = m["groups"]
    pick, label = g.get("normal", {"n": 0}), "Angeboten"
    if ex["erst"] == "ja" and g.get("erst", {}).get("n", 0) >= 2:
        pick, label = g["erst"], "Angeboten mit „Erstausgabe“"
    elif ex["sign"] and g.get("sign", {}).get("n", 0) >= 2:
        pick, label = g["sign"], "signierten Angeboten"
    if pick.get("n", 0) < 2:
        return None
    lo, hi = {"neu": ("med", "q3"), "sehr_gut": ("q1", "med"), "gut": ("q1", "med"),
              "gebraucht": ("lo", "q1"), "stark": ("lo", "lo")}[ex["zustand"]]
    a, b = pick[lo], pick[hi]
    if ex["zustand"] == "stark":
        b = max(a, pick["q1"] * .6)
        a = a * .5
    where = " zu Titel und Autor" if m.get("by") == "titel" else ""
    return {"lo": round(a, 2), "hi": round(max(a, b), 2), "src": "ebay", "basis": f"aus {pick['n']} {label}{where} bei eBay"}


# --- Links zum Selbst-Nachsehen ----------------------------------------------------------------

def links(ref: str, book: dict | None, ex: dict) -> list[dict]:
    q, qp = urllib.parse.quote, urllib.parse.quote_plus
    isbn = (book or {}).get("isbn") or ("" if ref.startswith("dnb:") else ref)
    title_q = _title_query(book) if book else ""
    title, author = ((book or {}).get("title") or "")[:80], ((book or {}).get("author") or "")[:60]
    out = []
    if isbn:
        out += [{"name": "eBay verkauft", "note": "was wirklich bezahlt wurde",
                 "url": f"https://www.ebay.de/sch/i.html?_nkw={isbn}&LH_Sold=1&LH_Complete=1"},
                {"name": "momox", "note": "Ankaufpreis sofort", "url": f"https://www.momox.de/offer/{isbn}"},
                {"name": "ZVAB", "note": "Antiquariate", "url": f"https://www.zvab.com/servlet/SearchResults?isbn={isbn}"},
                {"name": "booklooker", "note": "gebraucht", "url": f"https://www.booklooker.de/B%C3%BCcher/Angebote/isbn={isbn}"},
                {"name": "eurobuch", "note": "Preisvergleich", "url": f"https://www.eurobuch.de/buch/isbn/{isbn}.html"}]
    elif title_q:
        out += [{"name": "eBay verkauft", "note": "Titel und Autor",
                 "url": f"https://www.ebay.de/sch/i.html?_nkw={qp(title_q)}&LH_Sold=1&LH_Complete=1"},
                {"name": "ZVAB", "note": "Antiquariate", "url": f"https://www.zvab.com/servlet/SearchResults?tn={q(title)}&an={q(author)}"}]
    if title_q:
        slug = "-".join(re.findall(r"[\wäöüß]+", title_q.lower()))[:80]
        out.append({"name": "Kleinanzeigen", "note": "was andere verlangen", "url": f"https://www.kleinanzeigen.de/s-{q(slug)}/k0"})
    if book and book.get("dnb"):
        out.append({"name": "Nationalbibliothek", "note": "Katalogeintrag", "url": book["dnb"]})
    if title and (ex["erst"] == "ja" or ex["sign"]):
        flags = ("&fe=on" if ex["erst"] == "ja" else "") + ("&sgnd=on" if ex["sign"] else "")
        out.insert(2, {"name": "ZVAB " + ("Erstausgaben" if ex["erst"] == "ja" else "signiert"), "note": "auch ohne ISBN gelistet",
                       "url": f"https://www.zvab.com/servlet/SearchResults?tn={q(title)}&an={q(author)}{flags}"})
    return out


# --- KI-Schätzung ----------------------------------------------------------------------------

PROMPT = """Jemand will ein gebrauchtes Buch in Deutschland weiterverkaufen. Schätze, was es dabei bringt.

Buch:
{book}

Erstausgabe? {first}
Frühere Ausgaben laut Nationalbibliothek: {earlier}

Exemplar (Angaben der Person, die das Buch in der Hand hat):
{ex}

Aktuelle Angebote bei eBay {market_what} (Angebotspreise ohne Versand, keine Verkaufspreise):
{market}

Regeln:
- "privat_*": realistischer Erlös beim Verkauf an Privatleute (eBay, booklooker, Kleinanzeigen, Flohmarkt) für genau dieses
  Exemplar in Euro, ohne Versand (den zahlt meist der Käufer). Angebotspreise liegen meist über dem, was bezahlt wird.
- "ankauf": was Ankaufdienste wie momox, rebuy oder Medimops etwa zahlen (sofort, ohne Aufwand); 0, wenn die es nicht nehmen.
  Bei Massenware sind das oft nur 0,10–2 €.
- "empfehlung": "privat" (lohnt sich, selbst zu verkaufen), "ankauf" (privat bringt kaum mehr – einfach an momox & Co.),
  "sammler" (gesuchtes Stück: Antiquariat, ZVAB oder eBay mit guten Fotos) oder "lohnt_nicht" (Flohmarkt, verschenken, spenden).
  "wo": ein Satz, wo und wie es sich am besten verkauft.
- Sammlerwert nur, wenn diese Ausgabe oder dieser Druck wirklich gesucht ist (bekannte Erstausgaben, Erstdrucke, signierte
  Exemplare bekannter Autoren, gesuchte Fehldrucke). Sag dann in "erstausgabe_merkmale", woran man den wertvollen Druck erkennt
  (Impressum, Zahlenreihe, Preis auf dem Umschlag, bekannte Fehler) – nur, wenn du es sicher weißt, sonst leer lassen.
- Ist unbekannt, ob es der 1. Druck ist, und hängt der Wert davon ab: nenne in "begruendung" beide Fälle und gib als Wert den häufigeren.
- Fehlender Schutzumschlag senkt den Wert gebundener Sammlerausgaben stark; bei Massenware spielt er kaum eine Rolle.
- Erfinde keine Preise. Bist du unsicher, "sicherheit": "niedrig" und eine breitere Spanne.
- Kannst du im Web suchen, sieh dir verkaufte Angebote an (eBay „Verkaufte Artikel“, ZVAB, booklooker).
- Kurz und auf Deutsch, du-Form.

Antworte nur mit JSON, ohne Erklärung davor oder danach:
{{"privat_min": 0, "privat_max": 0, "privat_typisch": 0, "ankauf": 0, "empfehlung": "privat|ankauf|sammler|lohnt_nicht",
"wo": "ein Satz", "sicherheit": "hoch|mittel|niedrig", "sammlerstueck": false, "begruendung": "2–3 kurze Sätze",
"erstausgabe_merkmale": "", "wert_treiber": ["höchstens 4 kurze Punkte"]}}"""


def _fmt_book(b: dict) -> str:
    rows = [("Titel", b["title"] + (f" – {b['subtitle']}" if b.get("subtitle") else "")), ("Autor", b.get("author")),
            ("Verlag", ", ".join(x for x in (b.get("publisher"), b.get("place")) if x)), ("Jahr", b.get("year")),
            ("Ausgabe-Vermerk", b.get("edition")), ("Einband", b.get("binding")), ("Umfang", b.get("pages")),
            ("Reihe", b.get("series")), ("Original", b.get("original_title")), ("Werk zuerst erschienen", b.get("first_year")),
            ("Neupreis damals", f"{b['price']['amount']:.2f} {b['price']['currency']}" if b.get("price") else ""),
            ("ISBN", b.get("isbn") or "keine (vor Einführung der ISBN oder nicht vergeben)")]
    return "\n".join(f"- {k}: {v}" for k, v in rows if v)


def _fmt_market(m: dict | None) -> str:
    if m is None:
        return "keine Daten (eBay nicht eingerichtet)"
    if m.get("err"):
        return f"keine Daten ({m['err']})"
    if not m["items"]:
        return "keine Angebote"
    lines = [f"{m['total']} Treffer, davon {m['lots']} Sammelangebote/Medien ausgelassen."]
    for k, label in (("normal", "ohne Besonderheit"), ("erst", "mit „Erstausgabe/1. Auflage“ im Titel"), ("sign", "signiert")):
        g = m["groups"].get(k, {})
        if g.get("n"):
            lines.append(f"- {label}: {g['n']} Angebote, {g['lo']:.2f}–{g['hi']:.2f} €, Median {g['med']:.2f} €")
    lines += [f"  · {x['price']:.2f} € {'(Auktion) ' if x['auction'] else ''}{x['condition']}: {x['title']}" for x in m["items"][:8]]
    return "\n".join(lines)


def _fmt_ex(ex: dict) -> str:
    rows = [("Zustand", LEVELS[ex["zustand"]]), ("1. Auflage / 1. Druck", FIRST[ex["erst"]]),
            ("Schutzumschlag vorhanden", JACKET[ex["umschlag"]]), ("Signatur", SIGNED[ex["sign"]]), ("Notiz", ex["notiz"])]
    return "\n".join(f"- {k}: {v}" for k, v in rows if v)


def parse_estimate(answer) -> dict:
    """Antwort der KI → geprüfte Schätzung. Wirft ValueError, wenn sie unbrauchbar ist."""
    if isinstance(answer, str):
        m = re.search(r"\{.*\}", answer, re.S)
        if not m:
            raise ValueError("keine JSON-Antwort")
        data = json.loads(m.group(0))
    else:
        data = answer
    if not isinstance(data, dict):
        raise ValueError("keine JSON-Antwort")

    def num(*keys):
        for k in keys:
            try:
                v = float(str(data.get(k)).replace(",", "."))
            except (TypeError, ValueError):
                continue
            if 0 <= v <= 100000:
                return v
        return None
    vals = [v for v in (num("privat_min", "wert_min"), num("privat_typisch", "wert_typisch"), num("privat_max", "wert_max"))
            if v is not None]
    if not vals:
        raise ValueError("kein Wert in der Antwort")
    lo, hi = min(vals), max(vals)
    typ = num("privat_typisch", "wert_typisch")
    typ = typ if typ is not None and lo <= typ <= hi else round((lo + hi) / 2, 2)
    buy = num("ankauf")
    text = lambda k, n: re.sub(r"\s+", " ", str(data.get(k) or "")).strip()[:n]  # noqa: E731
    drivers = data.get("wert_treiber") if isinstance(data.get("wert_treiber"), list) else []
    return {"lo": round(lo, 2), "hi": round(hi, 2), "typ": round(typ, 2), "buy": round(min(buy, hi), 2) if buy is not None else None,
            "verdict": data.get("empfehlung") if data.get("empfehlung") in VERDICTS else "",
            "sure": data.get("sicherheit") if data.get("sicherheit") in SURE else "niedrig",
            "collect": data.get("sammlerstueck") is True, "why": text("begruendung", 700), "marks": text("erstausgabe_merkmale", 500),
            "drivers": [re.sub(r"\s+", " ", str(d)).strip()[:140] for d in drivers if str(d).strip()][:4],
            "tip": text("wo", 240) or text("verkaufstipp", 240)}


def _value_of(est: dict) -> dict:
    return {"lo": est["lo"], "hi": est["hi"], "typ": est["typ"], "src": "ki"}


def known_estimate(ref: str, ex: dict) -> dict | None:
    """Gemerkte Schätzung für genau dieses Buch mit genau diesen Angaben."""
    key = _ex_key(ref, ex)
    hit = next((h for h in state()["history"] if _ref_of(h) == ref), {})
    for est in [hit.get("est")] + hit.get("older", []):
        if est and est.get("key") == key and time.time() - est.get("at", 0) < AI_KEEP:
            return est
    return None


def run_estimate(ref: str, ex: dict, force: bool = False) -> dict:
    """KI-Schätzung (gemerkt je Buch und Angaben). Blockiert bis zu zwei Minuten – nur im Hintergrund aufrufen
    (request_estimate). Wirft IntegrationError/ValueError."""
    entity = ki_entity()
    if not entity:
        raise IntegrationError("Keine KI eingerichtet (Bücher → Einrichten).")
    key = _ex_key(ref, ex)
    if not force and (hit := known_estimate(ref, ex)):
        return hit
    meta = _meta(ref)
    book = meta["book"]
    if not book:
        raise IntegrationError("Zu diesem Buch gibt es keine Daten – eine Schätzung wäre geraten.")
    day = time.strftime("%Y-%m-%d")
    with storage.locked(STORE, DEFAULTS) as s:
        calls = s["calls"] if s["calls"].get("day") == day else {"day": day, "n": 0}
        if calls["n"] >= AI_DAY_MAX:
            raise IntegrationError(f"Heute schon {AI_DAY_MAX} Schätzungen – morgen wieder.")
        s["calls"] = {"day": day, "n": calls["n"] + 1}
    fe = first_edition(book, meta["earlier"])
    earlier = "; ".join(f"{e['year']} {e['publisher']} {e['binding']} {e['edition']}".strip() for e in meta["earlier"][:6]) or "keine"
    m = market(ref, book)
    what = "zu Titel und Autor (auch andere Ausgaben)" if m and m.get("by") == "titel" else "zu dieser ISBN"
    prompt = PROMPT.format(book=_fmt_book(book), first=fe["text"], earlier=earlier, ex=_fmt_ex(ex), market=_fmt_market(m),
                           market_what=what)
    t0 = time.time()
    answer = integrations.homeassistant().ai_generate(entity, "Buchwert schätzen", prompt, timeout=120)
    est = parse_estimate(answer)
    est.update(key=key, at=int(time.time()), secs=round(time.time() - t0, 1))
    with storage.locked(STORE, DEFAULTS) as s:
        for h in s["history"]:
            if _ref_of(h) == ref:
                old = [e for e in [h.get("est")] + h.get("older", []) if e and e.get("key") != key]
                h.update(est=est, older=old[:3], ex=ex, value=_value_of(est))
    return est


def _work() -> None:
    while True:
        key, ref, ex, force = _queue.get()
        try:
            est = run_estimate(ref, ex, force)
            done = {"state": "done", "est": est}
        except (IntegrationError, ValueError) as e:
            log.warning("Bücher/KI: %s", e)
            done = {"state": "error", "error": str(e) if isinstance(e, IntegrationError) else
                    "Die KI hat keine brauchbare Schätzung geliefert – noch einmal versuchen."}
        except Exception as e:  # der Auftrag darf den Arbeiter nie beenden
            log.exception("Bücher/KI")
            done = {"state": "error", "error": f"Fehler: {type(e).__name__}"}
        with _jobs_lock:
            _jobs[key] = {**done, "at": time.time()}


def request_estimate(ref: str, ex: dict, force: bool = False) -> dict:
    """Startet die Schätzung im Hintergrund (ein Arbeiter, eine Anfrage nach der anderen) oder liefert die gemerkte.
    {state: running|done|error, key, est?, error?}"""
    key = _ex_key(ref, ex)
    if not force and (hit := known_estimate(ref, ex)):
        return {"state": "done", "key": key, "est": hit}
    if not ki_entity():
        return {"state": "error", "key": key, "error": "Keine KI eingerichtet."}
    now = time.time()
    with _jobs_lock:
        for k in [k for k, j in _jobs.items() if j["state"] != "running" and now - j["at"] > JOB_KEEP]:
            del _jobs[k]
        if _jobs.get(key, {}).get("state") == "running":
            return {"state": "running", "key": key}
        if sum(j["state"] == "running" for j in _jobs.values()) >= JOBS_MAX:
            return {"state": "error", "key": key, "error": "Gerade warten schon viele Schätzungen – gleich noch einmal."}
        _jobs[key] = {"state": "running", "at": now}
        if not _worker or not _worker[0].is_alive():
            _worker[:] = [threading.Thread(target=_work, name="buecher-ki", daemon=True)]
            _worker[0].start()
    _queue.put((key, ref, ex, force))
    return {"state": "running", "key": key}


def job_state(key: str) -> dict:
    with _jobs_lock:
        j = dict(_jobs.get(key) or {"state": "error", "error": "Diese Schätzung gibt es nicht mehr – noch einmal schätzen."})
    j.pop("at", None)
    return {**j, "key": key}


# --- Verlauf ------------------------------------------------------------------------------------

def _remember(ref: str, book: dict, ex: dict, value: dict | None) -> None:
    """Oben in den Verlauf. Frühere Schätzungen bleiben (für andere Angaben) gemerkt; als Wert gilt die passende,
    sonst die Spanne aus den Angeboten."""
    key = _ex_key(ref, ex)
    with storage.locked(STORE, DEFAULTS) as s:
        old = next((h for h in s["history"] if _ref_of(h) == ref), {})
        ests = [e for e in [old.get("est")] + old.get("older", []) if e]
        match = next((e for e in ests if e.get("key") == key), None)
        entry = {"ref": ref, "isbn": book.get("isbn", ""), "title": book.get("title") or old.get("title") or "",
                 "author": book.get("author", ""), "year": book.get("year"), "at": int(time.time()), "ex": ex}
        if match:
            entry.update(est=match, older=[e for e in ests if e is not match][:3], value=_value_of(match))
        else:
            entry.update(older=ests[1:4], value=value)
            if ests:
                entry["est"] = ests[0]
        s["history"] = [entry] + [h for h in s["history"] if _ref_of(h) != ref][:HISTORY_MAX - 1]


def history_view() -> dict:
    items = [{"ref": _ref_of(h), "isbn": h.get("isbn", ""), "title": h["title"] or _ref_of(h), "author": h.get("author", ""),
              "year": h.get("year"), "value": h.get("value"), "at": h["at"], "ex": h.get("ex") or exemplar({})}
             for h in state()["history"]]
    total = sum(v.get("typ") or (v["lo"] + v["hi"]) / 2 for v in (h["value"] for h in items if h["value"]))
    return {"items": items, "total": round(total, 2), "valued": sum(1 for h in items if h["value"])}


# --- Seiten ----------------------------------------------------------------------------------

def _json():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _ref_or_400(data: dict) -> str:
    ref = parse_ref(data.get("ref") or data.get("isbn"))
    if not ref:
        abort(400, "Das ist keine gültige ISBN (10 oder 13 Ziffern, Prüfziffer stimmt nicht).")
    return ref


@bp.errorhandler(400)
def _bad(e):
    if request.method == "POST" and request.endpoint != "buecher.save_settings":
        return jsonify({"error": e.description}), 400
    return e


@bp.route("/")
def index():
    from ..einkauf import look
    return render_template("buecher/index.html", look=look(), history=history_view(), ki=bool(ki_entity()),
                           ebay=integrations.configured("ebay"),
                           choices={k: list(v.items()) for k, v in (("levels", LEVELS), ("first", FIRST), ("jacket", JACKET),
                                                                     ("signed", SIGNED))},
                           ref=parse_ref(request.args.get("ref") or request.args.get("isbn")) or "")


@bp.route("/search", methods=["POST"], endpoint="search")
def search_route():
    data = _json()
    text = re.sub(r"\s+", " ", str(data.get("q") or "")).strip()[:120]
    if ref := parse_ref(text):
        return jsonify({"ref": ref})
    if len(re.sub(r"[^\wäöüÄÖÜß]", "", text)) < 3:
        abort(400, "Bitte mindestens drei Buchstaben – Titel, Autor oder beides.")
    try:
        found = search(text, oldest=data.get("oldest") is True)
    except IntegrationError as e:
        return jsonify({"error": str(e)}), 502
    return jsonify({**found, "q": text, "oldest": data.get("oldest") is True, "max": SEARCH_MAX})


@bp.route("/lookup", methods=["POST"])
def lookup():
    data = _json()
    ref = _ref_or_400(data)
    ex = exemplar(data.get("ex"))
    try:
        meta = _meta(ref)
    except IntegrationError as e:
        return jsonify({"error": str(e), "links": links(ref, None, ex)}), 502
    book = meta["book"]
    m = market(ref, book)
    value = rule_value(m, ex) if book else None
    if book:
        _remember(ref, book, ex, value)
    est = known_estimate(ref, ex)
    key = _ex_key(ref, ex)
    with _jobs_lock:
        running = _jobs.get(key, {}).get("state") == "running"
    return jsonify({"ref": ref, "isbn": (book or {}).get("isbn") or ("" if ref.startswith("dnb:") else ref), "ex": ex, "key": key,
                    "running": running, "book": book, "edition": first_edition(book, meta["earlier"]) if book else None,
                    "earlier": meta["earlier"], "market": m, "value": value, "est": est, "links": links(ref, book, ex),
                    "ki": bool(ki_entity()), "notes": meta["errors"], "history": history_view()})


@bp.route("/estimate", methods=["POST"])
def estimate():
    """Schätzung anstoßen; die Seite fragt danach alle 2 s bei estimate_status nach."""
    data = _json()
    ref = _ref_or_400(data)
    return jsonify({**request_estimate(ref, exemplar(data.get("ex")), force=data.get("force") is True), "history": history_view()})


@bp.route("/estimate.json")
def estimate_status():
    key = request.args.get("key", "")
    if not re.fullmatch(r"[0-9a-f]{16}", key):
        abort(400, "Ungültige Anfrage.")
    j = job_state(key)
    if j["state"] != "running":
        j["history"] = history_view()
    resp = jsonify(j)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.route("/forget", methods=["POST"])
def forget():
    data = _json()
    ref = parse_ref(data.get("ref") or data.get("isbn"))
    with storage.locked(STORE, DEFAULTS) as s:
        if data.get("all") is True and auth.is_admin():
            s["history"] = []
        elif ref:
            s["history"] = [h for h in s["history"] if _ref_of(h) != ref]
    return jsonify({"history": history_view()})


# --- Einrichtung (nur Admin) ----------------------------------------------------------------------

@bp.route("/settings")
def settings():
    s = state()
    ai, error = [], None
    current = ki_entity()
    if integrations.configured("homeassistant"):
        try:
            ai = integrations.homeassistant().ai_tasks()
        except IntegrationError as e:
            error = str(e)
    if current and current not in {a["id"] for a in ai}:
        ai.append({"id": current, "name": current + " (nicht gefunden)"})
    return render_template("buecher/settings.html", s=s, ai=ai, current=current, inherited=not s["ki"].get("set"), error=error,
                           ha_ok=integrations.configured("homeassistant"), ebay_ok=integrations.configured("ebay"),
                           history=history_view(), day_max=AI_DAY_MAX, today=time.strftime("%Y-%m-%d"))


@bp.route("/settings", methods=["POST"])
def save_settings():
    f = request.form
    if f.get("act") == "clear":
        with storage.locked(STORE, DEFAULTS) as s:
            s["history"] = []
        flash("Verlauf gelöscht.", "ok")
        return redirect(url_for(".settings"))
    want = f.get("ki_entity", "")
    if want:
        try:
            if want not in {a["id"] for a in integrations.homeassistant().ai_tasks()}:
                want = ""
        except IntegrationError as e:
            flash(f"Home Assistant: {e}", "error")
            return redirect(url_for(".settings"))
    with storage.locked(STORE, DEFAULTS) as s:
        s["ki"] = {"entity": want, "set": True}
    flash("Gespeichert.", "ok")
    return redirect(url_for(".settings"))


def summary() -> str:
    h = history_view()
    if not h["items"]:
        return "ISBN scannen oder Titel suchen"
    total = f" · zusammen ca. {h['total']:.0f} €" if h["valued"] else ""
    return f"{len(h['items'])} Bücher geprüft{total}"


TOOL = Tool(
    slug="buecher", name="Bücher", icon="📚", blueprint=bp, endpoint="buecher.index", summary=summary,
    description="Was bringt ein Buch beim Weiterverkaufen? ISBN scannen oder Titel suchen: Ausgabe, Erstausgabe, Preise, Schätzung.",
    about="Was bringt ein Buch beim Weiterverkaufen? Strichcode mit dem Handy scannen oder Titel suchen: Das Tool zeigt Ausgabe, "
          "Erstausgabe oder nicht, aktuelle Angebote und eine Schätzung für Privatverkauf und Ankauf. Praktisch beim Ausmisten "
          "des Regals. Läuft ohne Zugangsdaten; mit eBay und einer KI werden die Preise genauer.",
    optional=["ebay", "homeassistant"],
    more=("buecher.settings", "Bücher → Einrichten: KI wählen"),
)
