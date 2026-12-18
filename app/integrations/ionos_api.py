"""Minimaler Client für die IONOS-DNS-API (nur was das DynDNS-Tool braucht)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

API_BASE = os.environ.get("IONOS_API_BASE", "https://api.hosting.ionos.com/dns/v1")


from . import IntegrationError


class IonosError(IntegrationError):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status = status


class IonosClient:
    def __init__(self, api_key: str):
        if not api_key:
            raise IonosError(0, "Kein IONOS-API-Key hinterlegt.")
        self.api_key = api_key

    def _req(self, method: str, path: str, body: dict | list | None = None):
        req = urllib.request.Request(
            API_BASE + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "X-API-Key": self.api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "admin-dashboard-dyndns/0.1",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode()
                return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as e:
            raise IonosError(e.code, _error_text(e.read().decode(errors="replace"))) from None
        except urllib.error.URLError as e:
            raise IonosError(0, f"IONOS-API nicht erreichbar: {e.reason}") from None

    # --- Zonen & Records -------------------------------------------------
    def zones(self) -> list[dict]:
        return self._req("GET", "/zones") or []

    def records(self, zone_id: str, types: str = "A,AAAA") -> list[dict]:
        zone = self._req("GET", f"/zones/{zone_id}?recordType={types}") or {}
        return zone.get("records", [])

    def address_records(self) -> dict[str, dict[str, list[str]]]:
        """{name: {"A": [...], "AAAA": [...]}} über alle Zonen."""
        out: dict[str, dict[str, list[str]]] = {}
        for z in self.zones():
            for r in self.records(z["id"]):
                if r.get("type") in ("A", "AAAA"):
                    entry = out.setdefault(r["name"].lower(), {"A": [], "AAAA": []})
                    entry[r["type"]].append(r.get("content", ""))
        return out

    def create_a_record(self, zone_id: str, name: str, ip: str, ttl: int = 60) -> None:
        self._req("POST", f"/zones/{zone_id}/records", [{
            "name": name, "type": "A", "content": ip, "ttl": ttl, "prio": 0, "disabled": False,
        }])

    # --- DynDNS ----------------------------------------------------------
    def trigger_update(self, update_url: str) -> None:
        """Ruft die Update-URL selbst auf. Der Container sitzt hinter derselben
        FRITZ!Box – IONOS übernimmt also sofort die aktuelle öffentliche IPv4."""
        req = urllib.request.Request(update_url, headers={"User-Agent": "admin-dashboard-dyndns/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            raise IonosError(e.code, _error_text(e.read().decode(errors="replace"))) from None
        except urllib.error.URLError as e:
            raise IonosError(0, f"Update-URL nicht erreichbar: {e.reason}") from None

    def create_dyndns(self, domains: list[str], description: str) -> dict:
        return self._req("POST", "/dyndns", {"domains": domains, "description": description})

    def delete_dyndns(self, bulk_id: str) -> None:
        self._req("DELETE", f"/dyndns/{bulk_id}")

    def delete_all_dyndns(self) -> None:
        self._req("DELETE", "/dyndns")


def _error_text(raw: str) -> str:
    """IONOS liefert Fehler meist als [{"code": ..., "message": ...}]."""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw[:300]
    items = data if isinstance(data, list) else [data]
    parts = []
    for it in items:
        if isinstance(it, dict):
            parts.append(" – ".join(str(it[k]) for k in ("code", "message") if it.get(k)))
    return "; ".join(p for p in parts if p) or raw[:300]
