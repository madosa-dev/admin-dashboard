"""Battle.net Game-Data-API – Status der Regelsets von „World of Warcraft: Forever“.

WoW Forever hat keine Realms mehr, sondern Regelsets (Normal, PvP, Rollenspiel …) je Region.
Endpunkte (Namespace ``dynamic-forever-<region>``):
  /data/wow/ruleset/index   → {"rulesets": [{"id", "name", "key": {"href"}}]}
  /data/wow/ruleset/{id}    → {"id", "name", "status": {"type": "UP", "name": "…"}, …}

Zugang: kostenloser API-Client unter develop.battle.net (Client-ID + Secret, OAuth Client Credentials).
"""

from __future__ import annotations

import base64
import hashlib
import os
import threading
import time
import urllib.parse

from . import IntegrationError
from .http import request

OAUTH_URL = os.environ.get("BATTLENET_OAUTH_URL", "https://oauth.battle.net/token")
API_BASE = os.environ.get("BATTLENET_API_BASE", "https://{region}.api.blizzard.com")
REGIONS = {"eu": "Europa", "us": "Amerika", "kr": "Korea", "tw": "Taiwan"}
# Original-Spielicons, direkt von Blizzards Bild-Server geladen (nicht im Repo abgelegt)
ICON_URL = "https://render.worldofwarcraft.com/{region}/icons/56/{name}.jpg"
RULESET_ICONS = {1: "ability_dualwield", 2: "inv_shield_06", 3: "inv_scroll_03", 15: "inv_misc_tournaments_banner_human"}
HEADER_ICON = "inv_sword_04"


def icon_url(name: str, region: str = "eu") -> str:
    return ICON_URL.format(region=region if region in REGIONS else "eu", name=name)


def ruleset_icon(ruleset_id: int, name: str) -> str:
    """Passendes Spielicon: erst nach bekannter ID, sonst nach Name."""
    if ruleset_id in RULESET_ICONS:
        return RULESET_ICONS[ruleset_id]
    low = name.lower()
    if "hardcore" in low:
        return "inv_misc_bone_humanskull_01"
    if ("rollenspiel" in low or "roleplay" in low or "rp" in low.split()) and "pvp" in low:
        return RULESET_ICONS[15]
    if "pvp" in low:
        return RULESET_ICONS[1]
    if "rollenspiel" in low or "roleplay" in low:
        return RULESET_ICONS[3]
    return RULESET_ICONS[2]

_tokens: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


class BattleNetError(IntegrationError):
    pass


class BattleNet:
    def __init__(self, client_id: str, client_secret: str, region: str = "eu"):
        self.client_id, self.client_secret = client_id, client_secret
        self.region = region if region in REGIONS else "eu"
        self.base = API_BASE.format(region=self.region).rstrip("/")
        # Secret gehört in den Cache-Schlüssel: nach einer Änderung kein altes Token weiterverwenden
        self._key = f"{client_id}|{hashlib.sha256(client_secret.encode()).hexdigest()[:16]}"

    def _token(self) -> str:
        with _lock:
            hit = _tokens.get(self._key)
            if hit and hit[0] > time.time() + 60:
                return hit[1]
        auth = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        status, data = request("POST", OAUTH_URL, body="grant_type=client_credentials", timeout=15,
                               headers={"Authorization": f"Basic {auth}",
                                        "Content-Type": "application/x-www-form-urlencoded"})
        if status in (400, 401) or not isinstance(data, dict) or "access_token" not in data:
            raise BattleNetError("Battle.net: Client-ID oder Secret ungültig." if status in (400, 401)
                                 else f"Battle.net: Anmeldung fehlgeschlagen (HTTP {status}).")
        with _lock:
            _tokens[self._key] = (time.time() + int(data.get("expires_in", 3600)), data["access_token"])
        return data["access_token"]

    def _get(self, path: str):
        q = urllib.parse.urlencode({"namespace": f"dynamic-forever-{self.region}", "locale": "de_DE"})
        status, data = request("GET", f"{self.base}{path}?{q}", timeout=15,
                               headers={"Authorization": f"Bearer {self._token()}"})
        if status == 401:
            with _lock:
                _tokens.pop(self._key, None)
            raise BattleNetError("Battle.net: Zugriff abgelehnt (Token ungültig).")
        if status == 403:
            raise BattleNetError("Battle.net: Für WoW Forever in dieser Region gesperrt (HTTP 403).")
        if status == 404:
            raise BattleNetError("Battle.net: WoW-Forever-Daten in dieser Region nicht gefunden (HTTP 404).")
        if status >= 400 or not isinstance(data, dict):
            raise BattleNetError(f"Battle.net: HTTP {status}")
        return data

    def rulesets(self) -> list[dict]:
        """Alle Regelsets der Region: [{id, name}]."""
        return [{"id": int(r["id"]), "name": _text(r.get("name")) or f"Regelset {r['id']}"}
                for r in self._get("/data/wow/ruleset/index").get("rulesets", []) if "id" in r]

    def ruleset_status(self, ruleset_id: int) -> dict:
        """Ein Regelset mit Status: {id, name, up, status, population}."""
        d = self._get(f"/data/wow/ruleset/{int(ruleset_id)}")
        st = d.get("status")
        kind = (st.get("type") if isinstance(st, dict) else st) or ""
        label = _text(st.get("name")) if isinstance(st, dict) else ""
        pop = d.get("population")
        rid, name = int(d.get("id", ruleset_id)), _text(d.get("name")) or f"Regelset {ruleset_id}"
        return {"id": rid, "name": name, "icon": icon_url(ruleset_icon(rid, name), self.region),
                "up": str(kind).upper() in ("UP", "ONLINE", "OPEN"), "status": label or str(kind).title() or "unbekannt",
                "population": (_text(pop.get("name")) if isinstance(pop, dict) else _text(pop)) or ""}


def _text(v) -> str:
    """Blizzard liefert Namen je nach Parameter als Text oder als {de_DE: …, en_US: …}."""
    if isinstance(v, dict):
        return str(v.get("de_DE") or v.get("en_GB") or v.get("en_US") or next(iter(v.values()), ""))
    return str(v or "")
