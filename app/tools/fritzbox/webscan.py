"""Sucht auf den Geräten im Heimnetz nach Weboberflächen (Router, NAS, Drucker, Home Assistant, ESP-Geräte …).

Für jedes Gerät, das online ist, werden die üblichen Web-Ports per TCP angeklopft. Ist einer offen,
fragt eine kurze GET-Anfrage auf „/“, ob dort wirklich HTTP oder HTTPS spricht, und liest den Seitentitel für den Link.
Gäste-Geräte bleiben außen vor: Das Gästenetz ist vom Heimnetz getrennt, dort käme ohnehin nichts an.

Online: Die FRITZ!Box führt Geräte hinter einem Switch oder der Proxmox-Bridge oft als offline, wenn sie länger nicht mit ihr
reden (Proxmox, LXC-Container). Darum werden „offline“ gemeldete Geräte kurz angeklopft: Antworten sie sofort (Port offen
oder abgelehnt) und passt die MAC in der ARP-Tabelle, gelten sie als online („seen“).

Vollscan (full_scan): Server – Proxmox-Container/VMs und Geräte am Kabel – werden auf allen 65 535 Ports abgeklopft
(asyncio, ein paar hundert Verbindungen gleichzeitig). Geräte mit Firewall, die geschlossene Ports stumm verwerfen, bleiben
außen vor (das dauerte Minuten je Gerät). Gefundene Weboberflächen prüft die schnelle Suche danach immer mit.

Nie angefragt werden Ports, die kein HTTP sprechen (SSH, Datenbanken, MQTT …) und Druckerports (9100: ein GET würde
gedruckt), außerdem Dienste, die sich von selbst zuerst melden (SSH, FTP, SMTP, MySQL – HTTP-Server tun das nie).
"""

from __future__ import annotations

import asyncio
import html
import http.client
import ipaddress
import re
import resource
import socket
import ssl
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from ... import storage

STORE = "fritzbox_web"
DEFAULTS: dict = {"hosts": {}, "last_run": 0, "duration": 0.0,
                  "full": {}, "full_last_run": 0, "full_duration": 0.0, "full_checked": 0, "full_skipped": 0}

# Übliche Ports von Weboberflächen: Port -> Name, falls die Seite keinen brauchbaren Titel hat. Dazu kommen je Gerät die
# Ports, auf die der Proxy Manager weiterleitet (scan(extra=…)) – so werden auch eigene Ports gefunden.
PORTS: dict[int, str] = {
    80: "", 443: "", 81: "Proxy Manager", 631: "Drucker (CUPS)", 1880: "Node-RED", 2283: "Immich", 2342: "PhotoPrism",
    3000: "", 3001: "Uptime Kuma", 4000: "", 4533: "Navidrome", 5000: "", 5001: "", 5050: "pgAdmin",
    5055: "Overseerr/Jellyseerr", 5678: "n8n", 6767: "Bazarr", 7575: "Homarr", 7878: "Radarr", 8000: "", 8001: "",
    8006: "Proxmox", 8008: "", 8065: "Mattermost", 8080: "", 8081: "", 8082: "", 8083: "", 8085: "", 8086: "InfluxDB",
    8090: "", 8096: "Jellyfin", 8112: "Deluge", 8123: "Home Assistant", 8181: "Tautulli", 8200: "Duplicati",
    8384: "Syncthing", 8443: "", 8686: "Lidarr", 8880: "", 8888: "", 8989: "Sonarr", 9000: "", 9001: "MinIO",
    9080: "", 9090: "Cockpit", 9091: "Transmission", 9443: "Portainer", 9696: "Prowlarr", 9925: "Mealie",
    10000: "Webmin", 19999: "Netdata", 32400: "Plex", 61208: "Glances",
}
TLS_FIRST = {443, 5001, 8006, 8443, 9443, 10000}       # hier erst HTTPS versuchen
# Kein HTTP – hier wird nie ein GET geschickt (9100–9102/515: Drucker würden die Anfrage ausdrucken)
NO_HTTP = {21, 22, 23, 25, 53, 110, 111, 135, 139, 143, 445, 465, 515, 587, 993, 995, 1883, 2049, 3306, 3389, 5353, 5432,
           5900, 6379, 8883, 9100, 9101, 9102, 11211, 27017}
FULL_PORTS = range(1, 65536)
FULL_TIMEOUT = 0.5
FULL_PARALLEL = 400                    # Verbindungen gleichzeitig je Gerät (begrenzt durch die erlaubten offenen Dateien)
PROXMOX_MAC = "BC:24:11"               # MAC-Präfix der Proxmox-Container und -VMs
BANNER_WAIT = 0.3
CONNECT_TIMEOUT = 0.6
HTTP_TIMEOUT = 3.0
WORKERS = 96
UA = "admin-dashboard (Weboberflächen im Heimnetz)"
GENERIC_TITLES = {"", "index", "home", "login", "log in", "anmelden", "welcome", "untitled", "document", "loading...",
                  "loading", "redirect", "redirecting", "302 found", "301 moved permanently", "index of /"}
_run_lock = threading.Lock()
_full_lock = threading.Lock()
_full_started = 0.0                    # > 0, solange ein Vollscan läuft


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def _tls() -> ssl.SSLContext:
    """Ohne Zertifikatsprüfung (im Heimnetz meist selbst signiert) und nachsichtig mit alten Geräten (Drucker, NAS):
    gelesen wird nur der Seitentitel, gesendet wird nichts."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError):
        pass
    return ctx


_CTX = _tls()


def _knock(ip: str, port: int) -> str:
    """„closed“, „banner“ (der Dienst meldet sich von selbst – kein HTTP) oder „open“."""
    try:
        sock = socket.create_connection((ip, port), timeout=CONNECT_TIMEOUT)
    except OSError:
        return "closed"
    with sock:
        sock.settimeout(BANNER_WAIT)
        try:
            return "banner" if sock.recv(1, socket.MSG_PEEK) else "open"
        except OSError:                                     # nichts gesendet (Zeitüberschreitung) – wie bei HTTP
            return "open"


def _get(scheme: str, ip: str, port: int, path: str = "/") -> tuple[int, dict[str, str], str] | None:
    """GET auf eine Seite; None, wenn dort kein HTTP bzw. HTTPS spricht."""
    if scheme == "https":
        conn = http.client.HTTPSConnection(ip, port, timeout=HTTP_TIMEOUT, context=_CTX)
    else:
        conn = http.client.HTTPConnection(ip, port, timeout=HTTP_TIMEOUT)
    try:
        conn.request("GET", path, headers={"User-Agent": UA, "Accept": "text/html,*/*"})
        resp = conn.getresponse()
        raw = resp.read(65536)
        try:
            body = raw.decode(resp.headers.get_content_charset() or "utf-8", errors="replace")
        except LookupError:                                 # unbekannter Zeichensatz im Header
            body = raw.decode("utf-8", errors="replace")
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        conn.close()


def _title(body: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", body, re.I | re.S)
    t = re.sub(r"\s+", " ", html.unescape(m.group(1))).strip() if m else ""
    return t[:60] + "…" if len(t) > 61 else t


def _name(body: str) -> str:
    """Seitentitel, wenn er etwas sagt („Redirecting...“, „Login“ o. Ä. nicht)."""
    t = _title(body)
    return "" if t.lower().rstrip(" .…") in GENERIC_TITLES else t


def _wants_https(status: int, body: str) -> bool:
    """HTTP-Anfrage an einen HTTPS-Port (nginx & Co. antworten mit 400 und einem Hinweis)."""
    return status in (400, 497) and "https" in body.lower()


def probe(ip: str, port: int) -> dict | None:
    """Prüft einen offenen Port: spricht dort HTTP oder HTTPS? Liefert Link-Angaben oder None."""
    if port in NO_HTTP or _knock(ip, port) != "open":
        return None
    order = ("https", "http") if port in TLS_FIRST else ("http", "https")
    for scheme in order:
        r = _get(scheme, ip, port)
        if r is None:
            continue
        status, headers, body = r
        if scheme == "http" and _wants_https(status, body):
            continue
        # Keine Oberfläche: Fehlerseiten (404 vom Proxy ohne passenden Host, 403/405/501 interner Dienste, leere Absage
        # von AirPlay-Empfängern) und Antworten ohne HTML (JSON-APIs, Klartext) – außer auf Ports mit bekanntem Namen.
        # 401 bleibt: Anmeldung per Browser-Dialog (Drucker, alte Router). Weiterleitungen bleiben (Ziel meist /login).
        html_page = "html" in headers.get("content-type", "") or body.lstrip()[:1] == "<"
        if (status >= 400 and status != 401) or headers.get("server", "").startswith(("AirTunes", "AirPlay")) \
                or (200 <= status < 300 and not html_page and not PORTS.get(port)):
            return None
        name, redirect = _name(body), ""
        page = (scheme, port, headers, status)
        for hop in range(3):                                 # Titel steht oft erst auf der Zielseite (/login, /ui …)
            loc = page[2].get("location", "")
            if not (300 <= page[3] < 400 and loc):
                break
            base = f"{page[0]}://{ip}:{page[1]}/" if hop else f"{scheme}://{ip}:{port}/"
            target = urllib.parse.urlsplit(urllib.parse.urljoin(base, loc))
            tport = target.port or (443 if target.scheme == "https" else 80)
            if not hop:
                redirect = f"{target.scheme}://{target.hostname}:{tport}"
            if target.hostname != ip or name or target.scheme not in ("http", "https"):
                break
            t = _get(target.scheme, ip, tport, (target.path or "/") + (f"?{target.query}" if target.query else ""))
            if not t:
                break
            name, page = _name(t[2]), (target.scheme, tport, t[1], t[0])
        fallback = PORTS.get(port) or headers.get("server", "")[:40]
        default = 443 if scheme == "https" else 80
        return {"port": port, "scheme": scheme, "title": name or fallback, "named": bool(name), "status": status,
                "redirect": redirect, "url": f"{scheme}://{ip}/" if port == default else f"{scheme}://{ip}:{port}/"}
    return None


def _tidy(ip: str, found: list[dict]) -> list[dict]:
    """Doppelte raus: http://ip, das nur auf https://ip weiterleitet, braucht keinen eigenen Link. Zeigen mehrere Ports
    dieselbe Seite (gleicher Seitentitel, z. B. FRITZ!Box auf 80 und 443, Proxmox auf 443 und 8006), bleibt einer:
    lieber ohne Portnummer, lieber http – im Heimnetz ohne Warnung zum Zertifikat."""
    have = {f"{s['scheme']}://{ip}:{s['port']}" for s in found}
    out = [s for s in found if not (s["redirect"] and s["redirect"] != f"{s['scheme']}://{ip}:{s['port']}"
                                    and s["redirect"] in have)]
    out.sort(key=lambda s: (s["port"] not in (80, 443), s["scheme"] == "https", s["port"]))
    seen: set[str] = set()
    keep = []
    for s in out:
        if s.get("named"):
            if s["title"] in seen:
                continue
            seen.add(s["title"])
        keep.append(s)
    return keep


def _lan(h: dict) -> bool:
    try:
        ip = ipaddress.IPv4Address(h.get("IPAddress") or "")
    except ValueError:
        return False
    return h.get("X_AVM-DE_Guest") != "1" and ip.is_private


def _answers(ip: str) -> bool:
    """Antwortet das Gerät sofort (Port offen oder abgelehnt)? Ausgeschaltete Geräte und solche mit Firewall schweigen."""
    for port in (1, 80, 443):
        try:
            with socket.create_connection((ip, port), timeout=0.4):
                return True
        except ConnectionRefusedError:
            return True
        except OSError:
            continue
    return False


def _arp() -> dict[str, str] | None:
    """IP -> MAC aus der ARP-Tabelle (nur Linux); None, wenn es keine gibt."""
    try:
        with open("/proc/net/arp") as f:
            rows = [line.split() for line in f.readlines()[1:]]
    except OSError:
        return None
    return {r[0]: r[3].upper() for r in rows if len(r) >= 4 and r[2] != "0x0" and r[3] != "00:00:00:00:00:00"}


def scannable(hosts: list[dict]) -> list[dict]:
    """Geräte im Heimnetz (nicht Gast, private IPv4), die online sind – laut FRITZ!Box oder weil sie sofort antworten.
    Letztere bekommen „Seen“ = "1" (Kopie, die Liste der FRITZ!Box bleibt unverändert)."""
    lan = [h for h in hosts if _lan(h)]
    out = [h for h in lan if h.get("Active") == "1"]
    taken = {h["IPAddress"] for h in out}
    rest: dict[str, list[dict]] = {}
    for h in lan:
        if h.get("Active") != "1" and h["IPAddress"] not in taken:
            rest.setdefault(h["IPAddress"], []).append(h)
    if rest:
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            alive = [ip for ip, ok in zip(rest, ex.map(_answers, rest)) if ok]
        arp = _arp()
        for ip in alive:
            mac = (arp or {}).get(ip)
            # Gleiche IP, anderes Gerät (neue Vergabe)? Mit ARP-Tabelle muss die MAC passen, sonst der einzige Eintrag.
            h = next((e for e in rest[ip] if (e.get("MACAddress") or "").upper() == mac), None) if mac \
                else (rest[ip][0] if len(rest[ip]) == 1 else None)
            if h:
                out.append({**h, "Seen": "1"})
    return out


def scan(hosts: list[dict], extra: dict[str, set[int]] | None = None) -> dict:
    """Prüft alle Web-Ports aller Geräte parallel und speichert das Ergebnis (je IP, mit MAC zur Kontrolle).
    ``extra``: weitere Ports je IP (z. B. Weiterleitungsziele aus dem Proxy Manager)."""
    with _run_lock:
        start = time.time()
        todo = scannable(hosts)
        full = state()["full"]

        def ports(h: dict) -> list[int]:
            ip, more = h["IPAddress"], set((extra or {}).get(h["IPAddress"], ()))
            if full.get(ip, {}).get("mac") == (h.get("MACAddress") or "").upper():
                more |= set(full[ip]["ports"])            # Weboberflächen aus dem letzten Vollscan
            return sorted(set(PORTS) | {x for x in more if 0 < x < 65536})
        jobs = [(h["IPAddress"], p) for h in todo for p in ports(h)]
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            results = list(ex.map(lambda a: probe(*a), jobs))
        found: dict[str, list[dict]] = {}
        for (ip, _), r in zip(jobs, results):
            if r:
                found.setdefault(ip, []).append(r)
        out = {h["IPAddress"]: {"mac": (h.get("MACAddress") or "").upper(), "name": h.get("HostName", ""),
                                "seen": h.get("Seen") == "1",
                                "services": _tidy(h["IPAddress"], found.get(h["IPAddress"], []))} for h in todo}
        with storage.locked(STORE, DEFAULTS) as s:
            s["hosts"], s["last_run"], s["duration"] = out, int(time.time()), round(time.time() - start, 1)
        return out


def seen_online(s: dict, host: dict, max_age: int = 1800) -> bool:
    """Von der FRITZ!Box als offline geführt, hat bei der letzten Suche (höchstens 30 Min her) aber geantwortet."""
    hit = s["hosts"].get(host.get("IPAddress") or "")
    return bool(hit and hit.get("seen") and hit["mac"] == (host.get("MACAddress") or "").upper()
                and time.time() - s["last_run"] < max_age)


def services_for(s: dict, host: dict) -> list[dict] | None:
    """Gefundene Weboberflächen eines Geräts; None = noch nicht geprüft (oder IP gehört inzwischen einem anderen Gerät)."""
    hit = s["hosts"].get(host.get("IPAddress") or "")
    if not hit or hit["mac"] != (host.get("MACAddress") or "").upper():
        return None
    return hit["services"]


# --- Vollscan ------------------------------------------------------------------

def full_candidates(hosts: list[dict]) -> list[dict]:
    """Server: Proxmox-Container/VMs (MAC-Präfix), Geräte am Kabel und solche, die nur wir als online sehen (WLAN-Geräte
    kennt die FRITZ!Box immer – wer ihr „offline“ ist und trotzdem antwortet, hängt am Kabel). Nicht Handys und WLAN-Kleinkram."""
    return [h for h in scannable(hosts)
            if (h.get("MACAddress") or "").upper().startswith(PROXMOX_MAC) or h.get("InterfaceType") == "Ethernet"
            or h.get("Seen") == "1"]


def _refuses(ip: str) -> bool:
    """Lehnt das Gerät geschlossene Ports sofort ab? Sonst (Firewall verwirft stumm) dauerte der Vollscan Minuten."""
    for port in (1, 47, 61713):
        try:
            with socket.create_connection((ip, port), timeout=FULL_TIMEOUT):
                return True                                  # offen ist auch eine schnelle Antwort
        except ConnectionRefusedError:
            return True
        except OSError:
            continue
    return False


def _parallel() -> int:
    """Gleichzeitige Verbindungen: unter der Grenze für offene Dateien bleiben (macOS: 256, systemd: 1024)."""
    try:
        soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    except (OSError, ValueError):
        soft = 1024
    return max(16, min(FULL_PARALLEL, soft - 128))


async def _open_ports(ip: str, ports, parallel: int) -> list[int]:
    found: list[int] = []
    todo = iter(ports)

    async def worker():
        for port in todo:                                    # alle Arbeiter teilen sich den Iterator
            try:
                _, w = await asyncio.wait_for(asyncio.open_connection(ip, port), FULL_TIMEOUT)
            except (OSError, asyncio.TimeoutError):
                continue
            found.append(port)
            w.close()
    await asyncio.gather(*(worker() for _ in range(parallel)))
    return sorted(found)


def full_running() -> float:
    """Startzeit des laufenden Vollscans, sonst 0."""
    return _full_started


def full_scan(hosts: list[dict]) -> dict:
    """Alle Ports der Server abklopfen und die offenen auf HTTP prüfen. Gespeichert werden je IP nur die Ports mit
    Weboberfläche – die schnelle Suche fragt dann nicht alle 10 Minuten bei SSH & Co. an."""
    global _full_started
    if not _full_lock.acquire(blocking=False):
        return {}                                            # läuft schon
    try:
        _full_started = start = time.time()
        parallel, out, skipped = _parallel(), {}, 0
        for h in full_candidates(hosts):
            ip = h["IPAddress"]
            if not _refuses(ip):
                skipped += 1
                continue
            open_ports = asyncio.run(_open_ports(ip, FULL_PORTS, parallel))
            with ThreadPoolExecutor(max_workers=16) as ex:
                web = [p for p, r in zip(open_ports, ex.map(lambda p: probe(ip, p), open_ports)) if r]
            out[ip] = {"mac": (h.get("MACAddress") or "").upper(), "name": h.get("HostName", ""), "ports": web,
                       "open": len(open_ports)}
        with storage.locked(STORE, DEFAULTS) as s:
            s.update(full=out, full_last_run=int(time.time()), full_duration=round(time.time() - start, 1),
                     full_checked=len(out), full_skipped=skipped)
        return out
    finally:
        _full_started = 0.0
        _full_lock.release()
