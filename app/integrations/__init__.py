"""Zentrale Zugangsdaten für alle Tools (Seite „Einstellungen“).

Gespeichert in /var/lib/admin-dashboard/integrations.json (nur für den
Dienstbenutzer lesbar). Tools holen sich fertige Clients über ionos(),
fritzbox(), proxmox(), npm(), immich(), caldav(), battlenet(), homeassistant(), ebay(), bambu(host)
und für die Medien-Apps arr("radarr"|"sonarr"|"prowlarr"), sabnzbd(), qbittorrent(), seerr(), jellyfin(), recyclarr().
"""

from __future__ import annotations

import copy

from .. import storage

STORE = "integrations"
# Vorgaben: Adressen im Heimnetz sind bei jedem anders und deshalb leer (die Formulare zeigen Beispiele als Platzhalter)
DEFAULTS: dict[str, dict] = {
    "ionos": {"api_key": ""},
    "fritzbox": {"host": "fritz.box", "user": "", "password": ""},
    "proxmox": {"host": "", "port": 8006, "token_id": "", "secret": "", "verify_ssl": False},
    "npm": {"url": "", "email": "", "password": ""},
    "notify": {"ntfy_url": "https://ntfy.sh", "ntfy_topic": "", "ntfy_token": "", "webhook_url": ""},
    "immich": {"url": "", "api_key": ""},
    "caldav": {"url": "https://caldav.icloud.com", "user": "", "password": ""},
    "battlenet": {"region": "eu", "client_id": "", "client_secret": ""},
    "homeassistant": {"url": "", "token": "", "verify_ssl": True},
    "ebay": {"client_id": "", "client_secret": ""},
    # 3D-Drucker (Bambu Lab): Status kommt aus Home Assistant, die Druckdatei für die 3D-Ansicht per FTPS vom Drucker.
    # Adresse leer = die IP, die Home Assistant meldet.
    "bambu": {"host": "", "access_code": ""},
    # Medien-Apps (Tool „Arr“): je App Adresse + Schlüssel, qBittorrent mit Benutzer/Passwort
    "arr": {"radarr_url": "", "radarr_key": "",
            "sonarr_url": "", "sonarr_key": "",
            "prowlarr_url": "", "prowlarr_key": "",
            "sabnzbd_url": "", "sabnzbd_key": "",
            "qbit_url": "", "qbit_user": "", "qbit_password": "",
            "seerr_url": "", "seerr_key": "",
            "jellyfin_url": "", "jellyfin_key": "",
            "recyclarr_url": "", "recyclarr_key": ""},
}
# Medien-Apps: Schlüssel → Anzeigename (Reihenfolge = Anzeige im Tool „Arr“)
ARR_APPS = {"radarr": "Radarr", "sonarr": "Sonarr", "prowlarr": "Prowlarr", "sabnzbd": "SABnzbd",
            "qbit": "qBittorrent", "seerr": "Seerr", "jellyfin": "Jellyfin", "recyclarr": "Recyclarr"}
# Felder, die nie im Klartext an die Oberfläche gehen
SECRETS = {"api_key", "password", "secret", "ntfy_token", "client_secret", "token", "qbit_password", "access_code",
           *(f"{a}_key" for a in ("radarr", "sonarr", "prowlarr", "sabnzbd", "seerr", "jellyfin", "recyclarr"))}


class IntegrationError(Exception):
    """Basisklasse für alle Fehler externer Systeme – Tools fangen nur diese."""


class NotConfigured(IntegrationError):
    def __init__(self, name: str):
        labels = {"ionos": "IONOS", "fritzbox": "FRITZ!Box", "proxmox": "Proxmox",
                  "npm": "Nginx Proxy Manager", "notify": "Benachrichtigungen", "immich": "Immich",
                  "caldav": "iCloud-Kalender (CalDAV)", "battlenet": "Battle.net",
                  "homeassistant": "Home Assistant", "ebay": "eBay", "arr": "Medien-Apps (Arr)",
                  "bambu": "3D-Drucker (Zugangscode)", **{f"arr:{k}": v for k, v in ARR_APPS.items()}}
        super().__init__(f"{labels.get(name, name)} ist noch nicht eingerichtet (→ Einstellungen).")
        self.name = name


def config() -> dict:
    data = storage.load(STORE)
    cfg = copy.deepcopy(DEFAULTS)
    for sec, vals in data.items():
        cfg.setdefault(sec, {}).update(vals)
    if not data:
        _migrate(cfg)
    return cfg


def _migrate(cfg: dict) -> None:
    """Zugangsdaten aus Version 0.2 (dyndns.json) übernehmen."""
    old = storage.load("dyndns")
    if not old:
        return
    cfg["ionos"]["api_key"] = old.get("api_key", "")
    for k in ("host", "user", "password"):
        if old.get(f"fritz_{k}"):
            cfg["fritzbox"][k] = old[f"fritz_{k}"]
    storage.save(STORE, cfg)


def section(name: str) -> dict:
    return config()[name]


def save_section(name: str, values: dict) -> None:
    cfg = config()
    cfg[name].update(values)
    storage.save(STORE, cfg)


def configured(name: str) -> bool:
    c = section(name)
    required = {"ionos": ["api_key"], "fritzbox": ["host", "user", "password"],
                "proxmox": ["host", "token_id", "secret"], "npm": ["url", "email", "password"], "immich": ["url", "api_key"],
                "caldav": ["url", "user", "password"], "battlenet": ["client_id", "client_secret"], "homeassistant": ["url", "token"],
                "ebay": ["client_id", "client_secret"], "bambu": ["access_code"], "notify": [], "arr": []}[name]
    if name == "arr":
        return any(arr_configured(a) for a in ARR_APPS)
    if name == "notify":
        return bool(c.get("ntfy_topic") or c.get("webhook_url"))
    return all(c.get(k) for k in required)


# --- Client-Fabriken ---------------------------------------------------------

def ionos():
    from .ionos_api import IonosClient
    if not configured("ionos"):
        raise NotConfigured("ionos")
    return IonosClient(section("ionos")["api_key"])


def fritzbox():
    from .fritzbox_api import FritzBox
    if not configured("fritzbox"):
        raise NotConfigured("fritzbox")
    c = section("fritzbox")
    return FritzBox(c["host"], c["user"], c["password"])


def proxmox():
    from .proxmox_api import Proxmox
    if not configured("proxmox"):
        raise NotConfigured("proxmox")
    c = section("proxmox")
    return Proxmox(c["host"], int(c.get("port") or 8006), c["token_id"], c["secret"], bool(c.get("verify_ssl")))


def npm():
    from .npm_api import NPM
    if not configured("npm"):
        raise NotConfigured("npm")
    c = section("npm")
    return NPM(c["url"], c["email"], c["password"])


def immich():
    from .immich_api import Immich
    if not configured("immich"):
        raise NotConfigured("immich")
    c = section("immich")
    return Immich(c["url"], c["api_key"])


def caldav():
    from .caldav_api import CalDAV
    if not configured("caldav"):
        raise NotConfigured("caldav")
    c = section("caldav")
    return CalDAV(c["url"], c["user"], c["password"])


def battlenet():
    from .battlenet_api import BattleNet
    if not configured("battlenet"):
        raise NotConfigured("battlenet")
    c = section("battlenet")
    return BattleNet(c["client_id"], c["client_secret"], c.get("region") or "eu")


def homeassistant():
    from .homeassistant_api import HomeAssistant
    if not configured("homeassistant"):
        raise NotConfigured("homeassistant")
    c = section("homeassistant")
    return HomeAssistant(c["url"], c["token"], bool(c.get("verify_ssl", True)))


def ebay():
    """eBay Browse-API (nur öffentliche Angebote) – für den Marktwert im Tool „Bücher“."""
    from .ebay_api import Ebay
    if not configured("ebay"):
        raise NotConfigured("ebay")
    c = section("ebay")
    return Ebay(c["client_id"], c["client_secret"])


def bambu(host: str = ""):
    """Dateien auf der SD-Karte des 3D-Druckers (nur lesen). ``host``: IP aus Home Assistant, wenn keine eingetragen ist."""
    from .bambu_ftp import BambuFTP
    if not configured("bambu"):
        raise NotConfigured("bambu")
    c = section("bambu")
    return BambuFTP(c.get("host") or host, c["access_code"])


def carddav():
    """Adressbuch zum Kalender-Konto (gleiche Zugangsdaten) – für die Geburtsjahre."""
    from .carddav_api import CardDAV
    if not configured("caldav"):
        raise NotConfigured("caldav")
    c = section("caldav")
    return CardDAV(c["url"], c["user"], c["password"])


# --- Medien-Apps (Tool „Arr“) ------------------------------------------------------------------

def arr_configured(app: str) -> bool:
    c = section("arr")
    if app == "qbit":
        return bool(c.get("qbit_url") and c.get("qbit_user") and c.get("qbit_password"))
    return bool(c.get(f"{app}_url") and c.get(f"{app}_key"))


def _arr_need(app: str) -> dict:
    if not arr_configured(app):
        raise NotConfigured(f"arr:{app}")
    return section("arr")


def arr(kind: str):
    """Radarr, Sonarr oder Prowlarr."""
    from .arr_api import Starr
    c = _arr_need(kind)
    return Starr(kind, c[f"{kind}_url"], c[f"{kind}_key"])


def sabnzbd():
    from .arr_api import Sabnzbd
    c = _arr_need("sabnzbd")
    return Sabnzbd(c["sabnzbd_url"], c["sabnzbd_key"])


def qbittorrent():
    from .arr_api import QBittorrent
    c = _arr_need("qbit")
    return QBittorrent(c["qbit_url"], c["qbit_user"], c["qbit_password"])


def seerr():
    from .arr_api import Seerr
    c = _arr_need("seerr")
    return Seerr(c["seerr_url"], c["seerr_key"])


def recyclarr():
    from .arr_api import Recyclarr
    c = _arr_need("recyclarr")
    return Recyclarr(c["recyclarr_url"], c["recyclarr_key"])


def jellyfin():
    from .arr_api import Jellyfin
    c = _arr_need("jellyfin")
    return Jellyfin(c["jellyfin_url"], c["jellyfin_key"])
