"""Zusammenführen der Einträge aus mehreren Listen (Bring!, Cookidoo …) zu Zeilen – ohne Netz, gut testbar.

- Gleicher Name (normalisiert) = eine Zeile. Eine kleine Synonymliste regelt Einzahl/Mehrzahl und echte
  Synonyme (Zwiebel/Zwiebeln, Möhre/Karotte). Im Zweifel bleiben es zwei Zeilen – lieber doppelt als falsch.
- Mengen werden nur bei gleicher Einheit addiert („2“ + „1 Stück“ = „3“, „500 g“ + „200 g“ = „700 g“),
  sonst stehen sie nebeneinander („500 g + 1 Pck.“).
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from fractions import Fraction

# Mehrzahl oder anderes Wort → gemeinsamer Schlüssel. Nur sichere Fälle.
SYNONYMS = {
    "zwiebeln": "zwiebel", "rote zwiebeln": "rote zwiebel", "frühlingszwiebeln": "frühlingszwiebel",
    "lauchzwiebel": "frühlingszwiebel", "lauchzwiebeln": "frühlingszwiebel", "schalotten": "schalotte",
    "tomaten": "tomate", "kirschtomaten": "kirschtomate", "cocktailtomaten": "kirschtomate", "cherrytomaten": "kirschtomate",
    "kartoffeln": "kartoffel", "süßkartoffeln": "süßkartoffel", "eier": "ei",
    "karotten": "karotte", "möhre": "karotte", "möhren": "karotte", "mohrrübe": "karotte", "mohrrüben": "karotte",
    "äpfel": "apfel", "birnen": "birne", "bananen": "banane", "orangen": "orange", "zitronen": "zitrone",
    "limetten": "limette", "avocados": "avocado", "gurken": "gurke", "salatgurken": "salatgurke",
    "zucchinis": "zucchini", "auberginen": "aubergine", "paprikaschoten": "paprika", "champignons": "champignon",
    "pilze": "pilz", "knoblauchzehe": "knoblauch", "knoblauchzehen": "knoblauch", "chilischoten": "chili",
    "semmeln": "brötchen", "semmel": "brötchen", "schrippen": "brötchen", "weckle": "brötchen",
}

# Einheiten: Schreibweisen → Schlüssel; Schlüssel → Anzeige
UNITS = {
    "": "", "stück": "", "stk": "", "st": "", "x": "", "stck": "",
    "g": "g", "gr": "g", "gramm": "g", "kg": "kg", "kilo": "kg",
    "ml": "ml", "l": "l", "liter": "l", "ltr": "l",
    "pck": "pck", "pckg": "pck", "pkg": "pck", "packung": "pck", "packungen": "pck", "päckchen": "pck", "pack": "pck",
    "el": "el", "esslöffel": "el", "tl": "tl", "teelöffel": "tl",
    "dose": "dose", "dosen": "dose", "becher": "becher", "bund": "bund", "flasche": "flasche", "flaschen": "flasche",
    "zehe": "zehe", "zehen": "zehe", "prise": "prise", "prisen": "prise", "glas": "glas", "gläser": "glas",
}
UNIT_LABEL = {"pck": "Pck.", "el": "EL", "tl": "TL", "dose": "Dose", "becher": "Becher", "bund": "Bund",
              "flasche": "Flasche", "zehe": "Zehe", "prise": "Prise", "glas": "Glas"}
FRACTIONS = {"½": Fraction(1, 2), "¼": Fraction(1, 4), "¾": Fraction(3, 4), "⅓": Fraction(1, 3), "⅔": Fraction(2, 3)}
_QTY = re.compile(r"^\s*(\d+(?:[.,]\d+)?|\d+/\d+|[½¼¾⅓⅔])\s*([^\d\s][^\d]*)?$")


def norm(name: str) -> str:
    """Schlüssel zum Vergleichen: klein, ohne doppelte Leerzeichen und Satzzeichen am Rand, Synonyme aufgelöst."""
    s = unicodedata.normalize("NFC", name).lower()          # nicht casefold(): das macht aus „ß“ ein „ss“
    s = " ".join(s.split()).strip(" .,;:!-–")
    return SYNONYMS.get(s, s)


def row_id(key: str) -> str:
    return hashlib.sha1(key.encode()).hexdigest()[:10]


def parse_qty(text: str) -> tuple[Fraction, str] | None:
    """„500 g“ → (500, "g"), „2“ → (2, ""), „1,5 kg“ → (1.5, "kg"), „½ Bund“ → (1/2, "bund"); sonst None (freier Text)."""
    m = _QTY.match(text or "")
    if not m:
        return None
    num, unit = m.group(1), (m.group(2) or "").strip().rstrip(".").lower()
    if num in FRACTIONS:
        n = FRACTIONS[num]
    elif "/" in num:
        a, b = num.split("/")
        if int(b) == 0:
            return None
        n = Fraction(int(a), int(b))
    else:
        n = Fraction(num.replace(",", "."))
    return n, UNITS.get(unit, unit)


def _fmt_num(n: Fraction) -> str:
    for sym, val in FRACTIONS.items():
        if n == val:
            return sym
    if n.denominator == 1:
        return str(n.numerator)
    return f"{float(n):.2f}".rstrip("0").rstrip(".").replace(".", ",")


def _fmt(n: Fraction, unit: str) -> str:
    label = UNIT_LABEL.get(unit, unit)
    return f"{_fmt_num(n)} {label}".strip()


def merge_qty(descs: list[str]) -> str:
    """Mengen mehrerer Einträge: gleiche Einheit wird addiert, Verschiedenes steht nebeneinander."""
    sums: dict[str, Fraction] = {}
    order: list[str] = []
    free: list[str] = []
    for d in descs:
        d = (d or "").strip()
        if not d:
            continue
        q = parse_qty(d)
        if q is None:
            if d.lower() not in {f.lower() for f in free}:
                free.append(d)
            continue
        n, unit = q
        if unit not in sums:
            sums[unit] = Fraction(0)
            order.append(unit)
        sums[unit] += n
    amounts = " + ".join(_fmt(sums[u], u) for u in order)
    return " · ".join(([amounts] if amounts else []) + free)


def split_parts(text: str) -> list[str]:
    """Mehrere Einträge in einer Eingabe: „Milch, 2 Eier“ → zwei. Ein Komma zwischen Ziffern trennt nicht („1,5 kg Mehl“)."""
    return [t.strip() for t in re.split(r"(?<!\d),|,(?!\d)", text) if t.strip()]


def split_input(text: str) -> tuple[str, str]:
    """Eingabe „500 g Hack“ oder „3 Zwiebeln“ → (Name, Menge); sonst (Text, "")."""
    m = re.match(r"^\s*(\d+(?:[.,]\d+)?|[½¼¾])\s*(g|kg|ml|l|stk\.?|stück|x|pck\.?|packung(?:en)?|dosen?|becher|bund|flaschen?|el|tl)?\s+(\S.*)$",
                 text, re.I)
    if not m:
        return text.strip(), ""
    num, unit, name = m.group(1), (m.group(2) or "").rstrip("."), m.group(3).strip()
    counted = not unit or UNITS.get(unit.lower(), unit) == ""         # „3 Stück Zwiebeln“ → „3“
    return name, num if counted else f"{num} {unit}"


def rows(entries: dict[str, dict], visible, prefer: str = "") -> list[dict]:
    """Zeilen aus den Einträgen. ``visible(e)`` entscheidet, ob ein Eintrag gerade zählt (offen oder frisch erledigt);
    der Name einer Zeile kommt bevorzugt aus der Liste ``prefer`` (dort, wo die Familie selbst schreibt: Bring!).

    Eintrag: {e (Liste), uid, name, desc, status, first, done_at, who, tmp?, gone?}. Zeile: {id, key, name, qty, done,
    done_at, who, first, keys (Einträge), lists (Entitäten)}. Offen ist eine Zeile, solange einer ihrer Einträge offen ist."""
    groups: dict[str, list[tuple[str, dict]]] = {}
    for k, e in entries.items():
        if visible(e):
            groups.setdefault(norm(e["name"]), []).append((k, e))
    out = []
    for key, members in groups.items():
        members.sort(key=lambda kv: (kv[1]["e"] != prefer, kv[1].get("first", 0), kv[0]))
        open_ = [e for _, e in members if e["status"] != "completed"]
        done = not open_
        shown = open_ or [e for _, e in members]            # offene Zeile: Menge nur aus dem, was noch fehlt
        last = max(members, key=lambda kv: kv[1].get("done_at", 0))[1]
        descs = [e.get("desc", "") for e in shown]
        qty = merge_qty(descs)
        if qty and qty[0] in "0123456789½¼¾⅓⅔" and any(not d.strip() for d in descs):
            qty = "+ " + qty                     # „Milch“ (ohne Menge) + „Milch 200 ml“ fürs Rezept: nicht nur 200 ml kaufen
        out.append({"id": row_id(key), "key": key, "name": shown[0]["name"], "qty": qty,
                    "done": done, "done_at": max(e.get("done_at", 0) for _, e in members) if done else 0,
                    "who": last.get("who", "") if done else "", "first": min(e.get("first", 0) for _, e in members),
                    "keys": [k for k, _ in members], "lists": list(dict.fromkeys(e["e"] for _, e in members))})
    # offene in Eingabereihenfolge, darunter die erledigten (zuletzt abgehakte zuerst)
    out.sort(key=lambda r: (r["done"], -r["done_at"] if r["done"] else r["first"], r["key"]))
    return out
