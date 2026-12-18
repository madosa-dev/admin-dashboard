"""CalDAV – private Kalender lesen und einzelne Termine anlegen (iCloud, Nextcloud, …), ohne öffentlichen Freigabe-Link.

iCloud: Server https://caldav.icloud.com, Benutzer = Apple-ID, Passwort = app-spezifisches Passwort.
Ablauf (RFC 4791/6764): Konto (Principal) finden → Kalender-Ordner → Kalender auflisten → Termine im
Zeitraum abfragen. Geschrieben wird nur, was das Dashboard selbst anlegt: ein Termin = eine Datei
<UID>.ics im Kalender (PUT), löschen lässt sich nur wieder genau so eine Datei (DELETE).
"""

from __future__ import annotations

import base64
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from . import IntegrationError
from .http import request

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "a": "http://apple.com/ns/ical/"}
D, C, A = "{DAV:}", "{urn:ietf:params:xml:ns:caldav}", "{http://apple.com/ns/ical/}"
_XML = '<?xml version="1.0" encoding="utf-8"?>'
_NSDECL = 'xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:a="http://apple.com/ns/ical/"'
FIND_PRINCIPAL = f"{_XML}<d:propfind {_NSDECL}><d:prop><d:current-user-principal/></d:prop></d:propfind>"
FIND_HOME = f"{_XML}<d:propfind {_NSDECL}><d:prop><c:calendar-home-set/></d:prop></d:propfind>"
LIST_CALENDARS = (f"{_XML}<d:propfind {_NSDECL}><d:prop><d:resourcetype/><d:displayname/>"
                  "<c:supported-calendar-component-set/><a:calendar-color/><a:calendar-order/>"
                  "<d:current-user-privilege-set/></d:prop></d:propfind>")
FIND_CTAG = (f'{_XML}<d:propfind {_NSDECL} xmlns:cs="http://calendarserver.org/ns/"><d:prop><cs:getctag/><d:sync-token/>'
             "</d:prop></d:propfind>")
WRITE_PRIVILEGES = {"all", "write", "write-content", "bind"}
# Kennung der Termine, die das Dashboard anlegt – nur solche Dateien fasst es wieder an
OWN_UID = re.compile(r"^dash-[0-9a-f]{16}$")
QUERY_EVENTS = (f"{_XML}<c:calendar-query {_NSDECL}><d:prop><c:calendar-data/></d:prop>"
                '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
                '<c:time-range start="{start}" end="{end}"/></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')


class CalDAVError(IntegrationError):
    pass


def _responses(root: ET.Element, base: str) -> list[tuple[str, dict[str, ET.Element]]]:
    """Multistatus zerlegen: [(absolute Adresse, {Tag: Element})] – nur Eigenschaften mit Status 200."""
    out = []
    for r in root.findall("d:response", NS):
        href = (r.findtext("d:href", "", NS) or "").strip()
        props: dict[str, ET.Element] = {}
        for ps in r.findall("d:propstat", NS):
            prop = ps.find("d:prop", NS)
            if prop is None or " 200" not in (ps.findtext("d:status", "", NS) or ""):
                continue
            for p in prop:
                props[p.tag] = p
        out.append((urllib.parse.urljoin(base, href), props))
    return out


def _href(el: ET.Element | None) -> str:
    return ((el.findtext("d:href", "", NS) if el is not None else "") or "").strip()


class CalDAV:
    WELL_KNOWN = "/.well-known/caldav"

    def __init__(self, url: str, user: str, password: str):
        url = url.strip()
        if not urllib.parse.urlsplit(url).path:
            url += "/"
        self.url = url
        self.label = "iCloud" if "icloud.com" in url else "CalDAV"
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.headers = {"Authorization": f"Basic {token}", "Accept": "application/xml, text/xml",
                        "Content-Type": "application/xml; charset=utf-8"}

    def _dav(self, method: str, url: str, body: str, depth: int) -> tuple[int, ET.Element | None, str]:
        """Eine WebDAV-Anfrage → (Status, XML-Wurzel oder None, endgültige Adresse).
        Folgt Weiterleitungen selbst – urllib macht das nur für GET."""
        for _ in range(5):
            hdrs: dict = {}
            status, raw = request(method, url, headers={**self.headers, "Depth": str(depth)}, body=body,
                                  raw=True, timeout=30, resp_headers=hdrs)
            if status in (301, 302, 307, 308) and hdrs.get("location"):
                url = urllib.parse.urljoin(url, hdrs["location"])
                continue
            break
        else:
            raise CalDAVError(f"{self.label}: zu viele Weiterleitungen.")
        if status == 401:
            hint = " – nötig ist ein app-spezifisches Passwort, nicht das normale Apple-Passwort" if self.label == "iCloud" else ""
            raise CalDAVError(f"{self.label}: Anmeldung abgelehnt (Benutzer oder Passwort falsch{hint}).")
        if status == 403:
            raise CalDAVError(f"{self.label}: Zugriff verweigert.")
        if status not in (200, 207):
            return status, None, url
        try:
            return status, ET.fromstring(raw), url
        except ET.ParseError:
            raise CalDAVError(f"{self.label}: unerwartete Antwort – ist das ein CalDAV-Server?") from None

    def _principal(self) -> str:
        well_known = urllib.parse.urljoin(self.url, self.WELL_KNOWN)
        for url in dict.fromkeys([self.url, well_known]):
            _, root, final = self._dav("PROPFIND", url, FIND_PRINCIPAL, 0)
            for _, props in _responses(root, final) if root is not None else []:
                href = _href(props.get(D + "current-user-principal"))
                if href:
                    return urllib.parse.urljoin(final, href)
        raise CalDAVError(f"{self.label}: unter {self.url} kein Konto gefunden – Adresse prüfen.")

    def _home(self) -> str:
        principal = self._principal()
        _, root, final = self._dav("PROPFIND", principal, FIND_HOME, 0)
        for _, props in _responses(root, final) if root is not None else []:
            href = _href(props.get(C + "calendar-home-set"))
            if href:  # iCloud: absolute Adresse auf einem anderen Server (pXX-caldav.icloud.com)
                return urllib.parse.urljoin(final, href)
        raise CalDAVError(f"{self.label}: Kalender-Ordner nicht gefunden.")

    def calendars(self) -> list[dict]:
        """Alle Terminkalender inkl. geteilter, ohne Erinnerungslisten: [{href, name, color, writable}]."""
        home = self._home()
        status, root, final = self._dav("PROPFIND", home, LIST_CALENDARS, 1)
        if root is None:
            raise CalDAVError(f"{self.label}: Kalender nicht abrufbar (HTTP {status}).")
        out = []
        for href, props in _responses(root, final):
            rt = props.get(D + "resourcetype")
            if rt is None or rt.find("c:calendar", NS) is None:
                continue  # Ordner selbst, Posteingang, Benachrichtigungen …
            comps = props.get(C + "supported-calendar-component-set")
            if comps is not None and len(comps) and not any(c.get("name", "").upper() == "VEVENT" for c in comps):
                continue  # z. B. Erinnerungen (nur VTODO)
            color_el, order_el, name_el = (props.get(A + "calendar-color"), props.get(A + "calendar-order"),
                                           props.get(D + "displayname"))
            m = re.match(r"#[0-9a-fA-F]{6}", (color_el.text or "").strip() if color_el is not None else "")
            order = (order_el.text or "").strip() if order_el is not None else ""
            name = ((name_el.text or "") if name_el is not None else "").strip()
            privs = props.get(D + "current-user-privilege-set")
            granted = {p[0].tag.rsplit("}", 1)[-1] for p in privs if len(p)} if privs is not None else None
            out.append({"href": href, "name": name or urllib.parse.unquote(href.rstrip("/").rsplit("/", 1)[-1]),
                        "color": m.group(0) if m else "", "_order": int(order) if order.isdigit() else 999,
                        # nennt der Server keine Rechte, gilt der Kalender als beschreibbar – ein Schreibversuch zeigt es dann
                        "writable": granted is None or bool(granted & WRITE_PRIVILEGES)})
        out.sort(key=lambda c: (c["_order"], c["name"].lower()))
        return [{k: v for k, v in c.items() if k != "_order"} for c in out]

    def ctag(self, href: str) -> str:
        """Änderungsmarke eines Kalenders: ändert sich, sobald ein Termin dazukommt, geändert oder gelöscht wird.
        Eine kleine Abfrage – damit lässt sich oft nachsehen, ohne jedes Mal alle Termine zu laden. "" = Server nennt keine."""
        _, root, final = self._dav("PROPFIND", href, FIND_CTAG, 0)
        for _, props in _responses(root, final) if root is not None else []:
            for tag in ("{http://calendarserver.org/ns/}getctag", D + "sync-token"):
                el = props.get(tag)
                if el is not None and (el.text or "").strip():
                    return el.text.strip()
        return ""

    def events(self, href: str, start: datetime, end: datetime) -> list[str]:
        """Termine eines Kalenders, die den Zeitraum berühren, als ICS-Texte (je Termin ein VCALENDAR,
        Serien noch nicht aufgelöst)."""
        def fmt(d: datetime) -> str:
            return d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        status, root, final = self._dav("REPORT", href, QUERY_EVENTS.format(start=fmt(start), end=fmt(end)), 1)
        if root is None:
            hint = " – gelöscht oder nicht mehr geteilt? Unter Familie → Einrichten neu auswählen." if status == 404 else "."
            raise CalDAVError(f"{self.label}: Kalender nicht abrufbar (HTTP {status}){hint}")
        out = []
        for _, props in _responses(root, final):
            el = props.get(C + "calendar-data")
            if el is not None and (el.text or "").strip():
                out.append(el.text)
        return out

    def _write(self, method: str, url: str, body: bytes | None = None, extra: dict | None = None) -> int:
        """PUT/DELETE auf eine Termin-Datei → HTTP-Status. Folgt Weiterleitungen selbst."""
        headers = {"Authorization": self.headers["Authorization"], **(extra or {})}
        status = 0
        for _ in range(5):
            hdrs: dict = {}
            status, _ = request(method, url, headers=headers, body=body, raw=True, timeout=30, resp_headers=hdrs)
            if status in (301, 302, 307, 308) and hdrs.get("location"):
                url = urllib.parse.urljoin(url, hdrs["location"])
                continue
            break
        if status == 401:
            raise CalDAVError(f"{self.label}: Anmeldung abgelehnt.")
        if status == 403:
            raise CalDAVError(f"{self.label}: Dieser Kalender ist schreibgeschützt.")
        return status

    @staticmethod
    def _file(href: str, uid: str) -> str:
        if not OWN_UID.match(uid):
            raise CalDAVError("Ungültige Termin-Kennung.")
        return href.rstrip("/") + "/" + uid + ".ics"

    def create_event(self, href: str, uid: str, ics: bytes) -> None:
        """Neuen Termin als <uid>.ics in den Kalender legen (überschreibt nie etwas Vorhandenes)."""
        status = self._write("PUT", self._file(href, uid), ics, {"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"})
        if status not in (200, 201, 204):
            raise CalDAVError(f"{self.label}: Termin wurde nicht gespeichert (HTTP {status}).")

    def delete_event(self, href: str, uid: str) -> None:
        """Einen vom Dashboard angelegten Termin löschen (schon weg = auch gut)."""
        status = self._write("DELETE", self._file(href, uid))
        if status not in (200, 204, 404):
            raise CalDAVError(f"{self.label}: Termin wurde nicht gelöscht (HTTP {status}).")
