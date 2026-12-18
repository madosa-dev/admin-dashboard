"""Nginx Proxy Manager (v2.x) – Proxy Hosts und Let's-Encrypt-Zertifikate."""

from __future__ import annotations

import hashlib
import threading
import time
from datetime import datetime, timedelta, timezone

from . import IntegrationError
from .http import request


class NPMError(IntegrationError):
    pass


_token_cache: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()


class NPM:
    def __init__(self, url: str, email: str, password: str):
        self.base = url.rstrip("/") + "/api"
        self.email, self.password = email, password

    def _token(self, force: bool = False) -> str:
        # Passwort gehört in den Schlüssel: nach einer Änderung darf kein altes Token „Test bestanden“ vortäuschen
        key = f"{self.base}|{self.email}|{hashlib.sha256(self.password.encode()).hexdigest()[:16]}"
        with _lock:
            tok = _token_cache.get(key)
            if tok and not force and tok[1] > time.time() + 60:
                return tok[0]
            status, data = request("POST", self.base + "/tokens",
                                   body={"identity": self.email, "secret": self.password})
            if status != 200 or not isinstance(data, dict) or "token" not in data:
                if isinstance(data, dict) and data.get("requires_2fa"):
                    raise NPMError("Proxy Manager: Der Benutzer hat 2FA aktiv – bitte einen Benutzer ohne 2FA verwenden.")
                raise NPMError("Proxy Manager: Anmeldung fehlgeschlagen – E-Mail oder Passwort falsch.")
            try:
                exp = datetime.fromisoformat(data["expires"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError):
                exp = time.time() + 3600
            _token_cache[key] = (data["token"], exp)
            return data["token"]

    def _req(self, method: str, path: str, body=None, timeout: int = 30):
        for attempt in (0, 1):
            status, data = request(method, self.base + path, body=body, timeout=timeout,
                                   headers={"Authorization": f"Bearer {self._token(force=attempt == 1)}"})
            if status != 401:
                break
        if status >= 400:
            msg = data.get("error", {}).get("message") if isinstance(data, dict) else data
            raise NPMError(f"Proxy Manager: {msg or f'HTTP {status}'}")
        return data

    # --- Proxy Hosts ---
    def proxy_hosts(self) -> list[dict]:
        return self._req("GET", "/nginx/proxy-hosts?expand=certificate") or []

    def create_proxy_host(self, domains: list[str], host: str, port: int, scheme: str = "http",
                          websockets: bool = True) -> dict:
        return self._req("POST", "/nginx/proxy-hosts", {
            "domain_names": domains, "forward_scheme": scheme, "forward_host": host,
            "forward_port": int(port), "certificate_id": 0, "ssl_forced": False,
            "block_exploits": True, "allow_websocket_upgrade": websockets,
            "http2_support": True, "caching_enabled": False, "access_list_id": 0,
            "advanced_config": "", "locations": [], "meta": {},
        })

    def update_host(self, host: dict, **changes) -> dict:
        """Proxy Host ändern – schickt die bestehenden Werte mit, damit nichts verloren geht."""
        body = {k: host[k] for k in (
            "domain_names", "forward_scheme", "forward_host", "forward_port", "certificate_id",
            "ssl_forced", "http2_support", "block_exploits", "allow_websocket_upgrade",
            "caching_enabled", "access_list_id", "advanced_config", "locations",
            "hsts_enabled", "hsts_subdomains") if k in host}
        body.update(changes)
        return self._req("PUT", f"/nginx/proxy-hosts/{host['id']}", body)

    def attach_certificate(self, host: dict, cert_id: int) -> dict:
        return self.update_host(host, certificate_id=cert_id, ssl_forced=True, http2_support=True)

    # --- Zugriffslisten ---
    def access_lists(self) -> list[dict]:
        return self._req("GET", "/nginx/access-lists") or []

    LAN_LIST = "Nur Heimnetz (Dashboard)"

    def _lan_list(self) -> dict | None:
        return next((a for a in self._req("GET", "/nginx/access-lists?expand=clients") or []
                     if a.get("name") == self.LAN_LIST), None)

    def lan_access_list(self, addresses: list[str]) -> int:
        """ID der Liste, die nur die genannten Adressen durchlässt (Heimnetz und eigene Internet-Adresse).
        Legt sie bei Bedarf an und gleicht die Adressen an. Der Proxy Manager hängt automatisch „deny all“ an."""
        want = [{"address": a, "directive": "allow"} for a in dict.fromkeys(addresses) if a]
        body = {"name": self.LAN_LIST, "satisfy_any": True, "pass_auth": False, "items": [], "clients": want}
        cur = self._lan_list()
        if not cur:
            return self._req("POST", "/nginx/access-lists", body)["id"]
        if {c["address"] for c in cur.get("clients", [])} != {c["address"] for c in want}:
            self._req("PUT", f"/nginx/access-lists/{cur['id']}", body)
        return cur["id"]

    def sync_lan_access_list(self, addresses: list[str]) -> bool:
        """Adressen der bestehenden Liste nachführen (z. B. neue Internet-Adresse). Legt nichts an.
        True, wenn etwas geändert wurde."""
        cur = self._lan_list()
        want = {a for a in addresses if a}
        if not cur or {c["address"] for c in cur.get("clients", [])} == want:
            return False
        self.lan_access_list(addresses)
        return True

    def set_enabled(self, host_id: int, enabled: bool) -> None:
        self._req("POST", f"/nginx/proxy-hosts/{host_id}/{'enable' if enabled else 'disable'}")

    def delete_proxy_host(self, host_id: int) -> None:
        self._req("DELETE", f"/nginx/proxy-hosts/{host_id}")

    def get_proxy_host(self, host_id: int) -> dict:
        return self._req("GET", f"/nginx/proxy-hosts/{host_id}?expand=certificate")

    # --- Zertifikate ---
    def certificates(self) -> list[dict]:
        return self._req("GET", "/nginx/certificates") or []

    def ensure_certificate(self, domains: list[str]) -> dict:
        """Vorhandenes, noch gültiges Let's-Encrypt-Zertifikat für genau diese Namen nehmen, sonst neu anfordern.
        Verhindert, dass ein zweiter Klick nach einem Fehler beim Anhängen doppelt ausstellt (Wochenlimit)."""
        want = {d.lower() for d in domains}
        for c in self.certificates():
            if {d.lower() for d in c.get("domain_names", [])} != want or c.get("provider", "letsencrypt") != "letsencrypt":
                continue
            try:
                exp = datetime.fromisoformat(str(c.get("expires_on", "")).replace("Z", "+00:00").replace(" ", "T"))
                if exp.replace(tzinfo=exp.tzinfo or timezone.utc) < datetime.now(timezone.utc) + timedelta(days=7):
                    continue
            except ValueError:
                pass
            return c
        return self.request_certificate(domains)

    def request_certificate(self, domains: list[str]) -> dict:
        """Let's Encrypt per HTTP-Challenge – braucht DNS + Portfreigabe 80 auf NPM."""
        return self._req("POST", "/nginx/certificates", {
            "provider": "letsencrypt", "domain_names": domains, "meta": {"dns_challenge": False},
        }, timeout=120)
