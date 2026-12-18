"""Alter zu den Geburtstagen aus dem Kalender: Das Geburtsjahr kommt aus dem Adressbuch (CardDAV, z. B. iCloud-Kontakte).

Ein Alter erscheint nur, wenn Tag und Name zusammenpassen – lieber kein Alter als ein falsches."""

from __future__ import annotations

import re
import unicodedata
from datetime import date

from ... import cache, integrations

SPLIT_PEOPLE = re.compile(r"\s*(?:\+|&|/|,|\bund\b|\band\b)\s*", re.I)


def contact_birthdays() -> list[dict]:
    """Kontakte mit Geburtstag (Name, Jahr, Monat, Tag) – sechs Stunden gemerkt."""
    return cache.cached("family:contact-birthdays", 6 * 3600, lambda: integrations.carddav().birthdays())


def _tokens(name: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", name.casefold()).encode("ascii", "ignore").decode()
    return [t for t in re.split(r"[^a-z0-9]+", plain) if len(t) > 1]


def _same_day(c: dict, day: date) -> bool:
    if (c["month"], c["day"]) == (day.month, day.day):
        return True
    # 29. Februar: in Jahren ohne Schalttag feiert der Kalender am 28.2. oder 1.3.
    return (c["month"], c["day"]) == (2, 29) and (day.month, day.day) in ((2, 28), (3, 1))


def birth_year(name: str, day: date, contacts: list[dict]) -> int | None:
    """Geburtsjahr der Person, die an diesem Tag Geburtstag hat – nur bei passendem Namen.
    Stimmt allein der Nachname (letztes Wort beider Namen), reicht das nicht: das wäre auch der Bruder."""
    mine = _tokens(name)
    best, best_score, tie = None, 0, False
    for c in contacts:
        if not _same_day(c, day):
            continue
        theirs = _tokens(c["name"])
        shared = set(mine) & set(theirs)
        if not shared:
            continue
        if len(shared) == 1 and len(mine) > 1 and len(theirs) > 1 and mine[-1] == theirs[-1] and mine[-1] in shared:
            continue
        if len(shared) > best_score:
            best, best_score, tie = c, len(shared), False
        elif len(shared) == best_score and c["year"] != best["year"]:
            tie = True
    return None if best is None or tie else best["year"]


def add_ages(items: list[dict], contacts: list[dict]) -> None:
    """Ergänzt „age“ bei Geburtstagen ohne Alter. Stehen mehrere Personen in einem Eintrag („Anna + Ben“),
    erscheint das Alter nur, wenn es für alle gefunden wurde („40 und 38“)."""
    for b in items:
        if b.get("age"):
            continue
        people = [p for p in SPLIT_PEOPLE.split(b["item"]["name"]) if p.strip()]
        years = [birth_year(p, b["date"], contacts) for p in people]
        if people and all(years):
            ages = [b["date"].year - y for y in years]
            b["age"] = ages[0] if len(ages) == 1 else " und ".join(str(a) for a in ages)
