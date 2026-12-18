"""CardDAV – Geburtstage aus dem Adressbuch lesen (iCloud-Kontakte, Nextcloud …).

Gleiche Zugangsdaten wie der Kalender (bei iCloud: Apple-ID + app-spezifisches Passwort, Server contacts.icloud.com).
Es wird nur gelesen, und nur Name und Geburtstag jeder Karte, die einen Geburtstag hat.
"""

from __future__ import annotations

import re
import urllib.parse

from .caldav_api import _NSDECL, _XML, CalDAV, CalDAVError, D, _href, _responses

CARD = "{urn:ietf:params:xml:ns:carddav}"
_NS = _NSDECL + ' xmlns:card="urn:ietf:params:xml:ns:carddav"'
FIND_BOOK_HOME = f"{_XML}<d:propfind {_NS}><d:prop><card:addressbook-home-set/></d:prop></d:propfind>"
LIST_BOOKS = f"{_XML}<d:propfind {_NS}><d:prop><d:resourcetype/></d:prop></d:propfind>"
QUERY_BIRTHDAYS = (f'{_XML}<card:addressbook-query {_NS}><d:prop><card:address-data><card:prop name="FN"/><card:prop name="BDAY"/>'
                   '</card:address-data></d:prop><card:filter><card:prop-filter name="BDAY"/></card:filter></card:addressbook-query>')


def parse_bday(line: str) -> tuple[int | None, int, int] | None:
    """BDAY-Zeile einer vCard → (Jahr oder None, Monat, Tag).
    Kennt 1985-03-12, 19850312, --0312 (ohne Jahr) und Apples Platzhalterjahr 1604 für „Jahr unbekannt“."""
    params, _, value = line.partition(":")
    m = re.match(r"^\s*(?:(\d{4})-?|--)(\d{2})-?(\d{2})", value)
    if not m:
        return None
    year = int(m.group(1)) if m.group(1) else None
    month, day = int(m.group(2)), int(m.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    if year is not None and (year < 1800 or "OMIT-YEAR" in params.upper()):
        year = None
    return year, month, day


def parse_vcard(text: str) -> dict | None:
    """{name, year, month, day} aus einer vCard oder None, wenn Name oder Geburtstag fehlen."""
    text = re.sub(r"\r?\n[ \t]", "", text)               # umbrochene Zeilen zusammenfügen
    name, bday = "", None
    for line in text.splitlines():
        key = line.split(":", 1)[0].split(";", 1)[0].split(".")[-1].upper()      # „item1.BDAY;value=date“ → BDAY
        if key == "FN" and ":" in line:
            name = re.sub(r"\\([,;\\])", r"\1", line.split(":", 1)[1]).replace("\\n", " ").strip()
        elif key == "BDAY":
            bday = parse_bday(line)
    if not name or not bday:
        return None
    return {"name": name, "year": bday[0], "month": bday[1], "day": bday[2]}


class CardDAV(CalDAV):
    WELL_KNOWN = "/.well-known/carddav"

    def __init__(self, url: str, user: str, password: str):
        if "caldav.icloud.com" in url:                   # iCloud: Kontakte liegen auf einem eigenen Server
            url = "https://contacts.icloud.com/"
        super().__init__(url, user, password)
        self.label = "iCloud-Kontakte" if "icloud.com" in self.url else "Kontakte (CardDAV)"

    def birthdays(self) -> list[dict]:
        """Alle Kontakte mit Geburtstag: [{name, year (oder None), month, day}]."""
        principal = self._principal()
        _, root, final = self._dav("PROPFIND", principal, FIND_BOOK_HOME, 0)
        home = next((urllib.parse.urljoin(final, _href(p.get(CARD + "addressbook-home-set")))
                     for _, p in (_responses(root, final) if root is not None else []) if _href(p.get(CARD + "addressbook-home-set"))), "")
        if not home:
            raise CalDAVError(f"{self.label}: kein Adressbuch gefunden.")
        status, root, final = self._dav("PROPFIND", home, LIST_BOOKS, 1)
        if root is None:
            raise CalDAVError(f"{self.label}: Adressbücher nicht abrufbar (HTTP {status}).")
        books = [h for h, p in _responses(root, final)
                 if p.get(D + "resourcetype") is not None and p[D + "resourcetype"].find(CARD + "addressbook") is not None]
        out = []
        for book in books:
            status, root, final = self._dav("REPORT", book, QUERY_BIRTHDAYS, 1)
            if root is None:
                raise CalDAVError(f"{self.label}: Kontakte nicht abrufbar (HTTP {status}).")
            for _, props in _responses(root, final):
                el = props.get(CARD + "address-data")
                card = parse_vcard(el.text or "") if el is not None else None
                if card:
                    out.append(card)
        return out
