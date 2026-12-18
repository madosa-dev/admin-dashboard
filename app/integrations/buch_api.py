"""Bücher per ISBN nachschlagen – ohne Zugangsdaten.

- Deutsche Nationalbibliothek (SRU-Schnittstelle, MARC21): Titel, Verlag, Jahr, Ausgabe-Vermerk („1. Auflage“,
  „Lizenzausg.“), Einband und Originalpreis aus Feld 020 („Pp. : DM 26.00“). Dazu alle früheren Ausgaben desselben
  Titels (gleicher Titel und Name, Erscheinungsjahr davor) – daran sieht man, ob diese ISBN die Erstausgabe ist.
- Open Library: Bücher, die die DNB nicht hat (z. B. englische), und das Jahr der Ersterscheinung des Werks
  (bei Übersetzungen das Original).

Beide liefern keine Preise; die kommen aus ebay_api.py oder von der KI.
"""

from __future__ import annotations

import os
import re
import urllib.parse
import xml.etree.ElementTree as ET

from . import IntegrationError
from .http import request

DNB_SRU = os.environ.get("DNB_SRU_URL", "https://services.dnb.de/sru/dnb")
OPENLIBRARY = os.environ.get("OPENLIBRARY_URL", "https://openlibrary.org").rstrip("/")
NS = {"s": "http://www.loc.gov/zing/srw/", "m": "http://www.loc.gov/MARC21/slim"}
DM_PER_EUR = 1.95583

# Einband-Kürzel der DNB (Feld 020 $c) → (Anzeige, fest?)
BINDINGS = [
    (r"\bpp\b|pappband|pappbd", "Pappband", True), (r"\bgb\b|gebunden|geb\b", "gebunden", True),
    (r"\bln\b|\blw\b|leinen", "Leinen", True), (r"hldr|halbleder|\bldr\b|leder", "Leder", True),
    (r"hlw|halbleinen", "Halbleinen", True), (r"gewebe", "Gewebe", True), (r"festeinband|hardcover", "Hardcover", True),
    (r"\bkart\b|\bkt\b|kartoniert", "kartoniert", False), (r"broschur|brosch|\bbr\b|\bgeh\b|geheftet", "Broschur", False),
    (r"taschenbuch|\btb\b|paperback|softcover", "Taschenbuch", False),
]
# Woran man Buchclub- und Lizenzausgaben erkennt (die sind meist weniger wert als die Verlagsausgabe)
LICENSE = re.compile(r"lizenz|buchclub|bertelsmann|club|bücherbund|buchgemeinschaft|donauland|rm-buch|weltbild|"
                     r"gutenberg|deutscher bücherbund|europäische bildungsgemeinschaft", re.I)


class BookError(IntegrationError):
    pass


# --- ISBN ------------------------------------------------------------------------

def isbn_clean(raw: str) -> str:
    return re.sub(r"[^0-9Xx]", "", raw or "").upper()


def _isbn10_ok(s: str) -> bool:
    if not re.fullmatch(r"\d{9}[\dX]", s):
        return False
    total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(s))
    return total % 11 == 0


def _isbn13_check(first12: str) -> str:
    return str((10 - sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(first12)) % 10) % 10)


def isbn13(raw: str) -> str | None:
    """ISBN-10 oder -13 (mit/ohne Striche, auch der Strichcode 978…/979…) → ISBN-13, sonst None."""
    s = isbn_clean(raw)
    if len(s) == 10 and _isbn10_ok(s):
        core = "978" + s[:9]
        return core + _isbn13_check(core)
    if len(s) == 13 and s.isdigit() and s[:3] in ("978", "979") and _isbn13_check(s[:12]) == s[12]:
        return s
    return None


def isbn10(i13: str) -> str:
    """ISBN-13 mit 978 → ISBN-10 (979er haben keine)."""
    if not i13.startswith("978"):
        return ""
    core = i13[3:12]
    total = sum((10 - i) * int(c) for i, c in enumerate(core))
    check = (11 - total % 11) % 11
    return core + ("X" if check == 10 else str(check))


# --- Deutsche Nationalbibliothek ---------------------------------------------------

def _sru(query: str, limit: int = 10, total: list | None = None) -> list[ET.Element]:
    """Datensätze zur CQL-Abfrage; ``total`` (eine leere Liste) bekommt die Gesamtzahl der Treffer."""
    q = urllib.parse.urlencode({"version": "1.1", "operation": "searchRetrieve", "query": query,
                                "recordSchema": "MARC21-xml", "maximumRecords": str(limit)})
    status, body = request("GET", f"{DNB_SRU}?{q}", timeout=15, raw=True, headers={"Accept": "application/xml"})
    if status >= 400:
        raise BookError(f"Nationalbibliothek: HTTP {status}")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise BookError("Nationalbibliothek: unerwartete Antwort.") from None
    if total is not None:
        n = root.find(".//s:numberOfRecords", NS)
        total.append(int(n.text) if n is not None and (n.text or "").isdigit() else 0)
    return root.findall(".//m:record", NS)


def _sf(rec: ET.Element, tag: str, code: str) -> list[str]:
    return [(s.text or "").strip() for d in rec.iterfind(f"m:datafield[@tag='{tag}']", NS)
            for s in d.iterfind(f"m:subfield[@code='{code}']", NS) if (s.text or "").strip()]


def _first(rec: ET.Element, tag: str, code: str) -> str:
    v = _sf(rec, tag, code)
    return v[0] if v else ""


def _control(rec: ET.Element, tag: str) -> str:
    el = rec.find(f"m:controlfield[@tag='{tag}']", NS)
    return (el.text or "") if el is not None else ""


def _clean(s: str) -> str:
    """MARC-Satzzeichen am Ende und Nichtsortierzeichen (\\x98…\\x9c) weg."""
    s = s.replace("\x98", "").replace("\x9c", "")
    return re.sub(r"\s*[/:;,=]\s*$", "", s).strip()


def _year(s: str) -> int | None:
    m = re.search(r"(1[5-9]\d\d|20\d\d)", s or "")
    return int(m.group(1)) if m else None


def _binding(text: str) -> tuple[str, bool | None]:
    low = text.lower()
    for pat, label, hard in BINDINGS:
        if re.search(pat, low):
            return label, hard
    return "", None


def _price(text: str) -> dict | None:
    """„Pp. : DM 26.00“ / „EUR 18.00 (DE), EUR 18.50 (AT)“ → {amount, currency, eur}."""
    m = re.search(r"(EUR|DM|sfr|CHF|S)\s*(\d+(?:[.,]\d+)?)", text or "")
    if not m:
        return None
    cur, amount = m.group(1), float(m.group(2).replace(",", "."))
    if cur == "EUR":
        return {"amount": amount, "currency": "€", "eur": amount}
    if cur == "DM":
        return {"amount": amount, "currency": "DM", "eur": round(amount / DM_PER_EUR, 2)}
    return None


def _physical(rec: ET.Element) -> bool:
    """Gedrucktes Buch in Schwarzschrift (kein E-Book, Hörbuch, Online-Ressource, keine Blindenschrift – die hat 007 „f…“)."""
    kind = _control(rec, "007")
    carrier = " ".join(_sf(rec, "338", "a")).lower()
    return kind.startswith("t") or (not kind and carrier == "band")


def _author(rec: ET.Element) -> tuple[str, str]:
    """(Anzeige „J. K. Rowling“, Nachname für die Suche). Lebensdaten („Mann, Thomas, 1875-1955“) fallen weg."""
    raw = _clean(_first(rec, "100", "a") or _first(rec, "700", "a") or _first(rec, "110", "a"))
    if "," in raw:
        parts = [p.strip() for p in raw.split(",")]
        last = parts[0]
        first = re.sub(r"[\d()\[\]?–-]+", " ", parts[1]).strip(" ,") if len(parts) > 1 else ""
        return re.sub(r"\s+", " ", f"{first} {last}").strip(), last
    return raw, raw.split(" ")[-1] if raw else ""


def _record(rec: ET.Element) -> dict:
    title = _clean(_first(rec, "245", "a"))
    sub = re.sub(r"\s*;\s*", " · ", _clean(_first(rec, "245", "b")))
    author, last = _author(rec)
    pub_place = _clean(_first(rec, "264", "a") or _first(rec, "260", "a"))
    publisher = _clean(_first(rec, "264", "b") or _first(rec, "260", "b"))
    year_raw = _first(rec, "264", "c") or _first(rec, "260", "c")
    edition = _clean(_first(rec, "250", "a"))
    price_txt = " ".join(_sf(rec, "020", "c"))
    binding, hard = _binding(price_txt)
    pages = _clean(_first(rec, "300", "a"))
    isbns = [i for i in (isbn13(x) for x in _sf(rec, "020", "a")) if i]
    orig = _clean(next((t for t in _sf(rec, "700", "t")), "") or _first(rec, "240", "a"))
    series = _clean(_first(rec, "490", "a") or _first(rec, "830", "a"))
    lic = bool(LICENSE.search(edition) or LICENSE.search(publisher))
    return {"idn": _control(rec, "001"), "title": title, "subtitle": sub, "author": author, "author_last": last,
            "publisher": publisher, "place": pub_place, "year": _year(year_raw), "year_raw": year_raw.strip("[]() "),
            "edition": edition, "binding": binding, "hardcover": hard, "price": _price(price_txt), "pages": pages,
            "size": _clean(_first(rec, "300", "c")), "isbns": list(dict.fromkeys(isbns)), "original_title": orig,
            "series": series, "license": lic, "lang": _first(rec, "041", "a"), "orig_lang": _first(rec, "041", "h"),
            "physical": _physical(rec)}


def dnb_lookup(i13: str) -> dict | None:
    """Datensatz zur ISBN (gedruckte Ausgabe bevorzugt) oder None."""
    recs = [_record(r) for r in _sru(f"num={i13}", 5)]
    recs = [r for r in recs if r["title"]]
    if not recs:
        i10 = isbn10(i13)
        recs = [_record(r) for r in _sru(f"num={i10}", 5)] if i10 else []
        recs = [r for r in recs if r["title"]]
    if not recs:
        return None
    recs.sort(key=lambda r: (not r["physical"], i13 not in r["isbns"]))
    return recs[0]


def dnb_by_idn(idn: str) -> dict | None:
    """Datensatz über die Katalognummer der DNB (für Bücher ohne ISBN aus der Titelsuche)."""
    if not re.fullmatch(r"\d{6,12}X?", idn or ""):
        return None
    recs = [_record(r) for r in _sru(f"idn={idn}", 2)]
    return next((r for r in recs if r["title"]), None)


def dnb_search(text: str, oldest: bool = False, limit: int = 40) -> tuple[list[dict], int]:
    """Freitextsuche (Titel, Autor, Verlag … in beliebiger Reihenfolge, eine Jahreszahl grenzt auf das Jahr ein):
    (gedruckte Bücher, Trefferzahl insgesamt). Neueste zuerst, mit ``oldest`` die ältesten zuerst.
    Erst nur deutschsprachige Ausgaben (Übersetzungen ins Polnische & Co. verkauft hier keiner); gibt es keine, alle."""
    tokens = re.findall(r"[\wäöüÄÖÜß]+", text or "")
    years = [t for t in tokens if re.fullmatch(r"1[4-9]\d\d|20\d\d", t)][:1]
    words = [t for t in tokens if len(t) > 1 and t not in years][:6]
    if not words:
        return [], 0
    query = " and ".join([f'woe="{_cql(w)}"' for w in words] + [f"jhr={y}" for y in years])
    order = " sortBy jhr/sort.ascending" if oldest else ""
    for q in (query + " and spr=ger", query):
        total: list = []
        recs = [_record(x) for x in _sru(q + order, limit, total)]
        if recs:
            break
    return [r for r in recs if r["physical"] and r["title"]], (total[0] if total else len(recs))


def _norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", " ", t.lower()).strip()


def _cql(s: str) -> str:
    return re.sub(r'["\\]', " ", s).strip()[:120]


def dnb_earlier(rec: dict) -> list[dict]:
    """Frühere gedruckte Ausgaben desselben Titels (älteste zuerst, höchstens die 50 ältesten Datensätze):
    [{year, publisher, edition, binding, isbn, license}]."""
    if not rec.get("title") or not rec.get("year") or not rec.get("author_last"):
        return []
    query = f'tit="{_cql(rec["title"])}" and per="{_cql(rec["author_last"])}" and jhr<{rec["year"]} sortBy jhr/sort.ascending'
    want = _norm_title(rec["title"])
    out, seen = [], set()
    for r in (_record(x) for x in _sru(query, 50)):
        if not r["physical"] or _norm_title(r["title"]) != want or not r["year"] or r["year"] >= rec["year"]:
            continue
        key = (r["year"], r["publisher"], tuple(r["isbns"][:1]), r["edition"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"year": r["year"], "publisher": r["publisher"], "edition": r["edition"], "binding": r["binding"],
                    "isbn": r["isbns"][0] if r["isbns"] else "", "license": r["license"]})
    out.sort(key=lambda e: (e["year"], e["license"]))
    return out[:12]


def dnb_link(idn: str) -> str:
    return f"https://d-nb.info/{idn}" if idn and idn.isdigit() else ""


# --- Open Library --------------------------------------------------------------------

def openlibrary(i13: str) -> dict | None:
    """{title, author, publisher, year, pages, format, edition, first_year, work_title} oder None."""
    status, ed = request("GET", f"{OPENLIBRARY}/isbn/{i13}.json", timeout=12)
    q = urllib.parse.urlencode({"isbn": i13, "fields": "key,title,author_name,first_publish_year,edition_count"})
    s2, found = request("GET", f"{OPENLIBRARY}/search.json?{q}", timeout=12)
    work = (found.get("docs") or [{}])[0] if s2 == 200 and isinstance(found, dict) else {}
    if status != 200 or not isinstance(ed, dict):
        if not work:
            return None
        ed = {}
    pages = ed.get("number_of_pages")
    return {"title": str(ed.get("title") or work.get("title") or "")[:200],
            "subtitle": str(ed.get("subtitle") or "")[:200],
            "author": ", ".join((work.get("author_name") or [])[:3])[:120],
            "publisher": ", ".join(str(p) for p in (ed.get("publishers") or [])[:2])[:120],
            "year": _year(str(ed.get("publish_date") or "")),
            "pages": f"{pages} S." if isinstance(pages, int) else "",
            "format": str(ed.get("physical_format") or "")[:40],
            "edition": str(ed.get("edition_name") or "")[:80],
            "first_year": work.get("first_publish_year") if isinstance(work.get("first_publish_year"), int) else None,
            "work_title": str(work.get("title") or "")[:200],
            "editions": work.get("edition_count") if isinstance(work.get("edition_count"), int) else None}


def openlibrary_search(text: str, limit: int = 10) -> list[dict]:
    """Titelsuche bei Open Library (für Bücher, die die DNB nicht kennt): [{isbn, title, author, year}] – je Werk die erste ISBN-13."""
    q = urllib.parse.urlencode({"q": text[:120], "limit": str(limit), "fields": "title,author_name,first_publish_year,isbn"})
    status, data = request("GET", f"{OPENLIBRARY}/search.json?{q}", timeout=12)
    if status != 200 or not isinstance(data, dict):
        return []
    out = []
    for d in data.get("docs") or []:
        i13 = next((isbn13(x) for x in (d.get("isbn") or []) if isbn13(x)), None)
        if i13:
            out.append({"isbn": i13, "title": str(d.get("title") or "")[:200], "author": ", ".join((d.get("author_name") or [])[:2])[:120],
                        "year": d.get("first_publish_year") if isinstance(d.get("first_publish_year"), int) else None})
    return out


def covers(i13: str) -> list[str]:
    """Mögliche Umschlagbilder (die Seite nimmt das erste, das lädt)."""
    return [f"https://portal.dnb.de/opac/mvb/cover?isbn={i13}",
            f"https://covers.openlibrary.org/b/isbn/{i13}-M.jpg?default=false"]
