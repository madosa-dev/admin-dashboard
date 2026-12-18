"""Proxmox-VE-API mit API-Token (PVEAPIToken)."""

from __future__ import annotations

import base64
import urllib.parse

from . import IntegrationError
from .http import request


class ProxmoxError(IntegrationError):
    pass


class Proxmox:
    def __init__(self, host: str, port: int, token_id: str, secret: str, verify_ssl: bool = False):
        self.base = f"https://{host}:{port}/api2/json"
        self.auth = f"PVEAPIToken={token_id}={secret}"
        self.verify = verify_ssl

    def _req(self, method: str, path: str, params: dict | None = None):
        url = self.base + path
        body = None
        if params and method == "GET":
            url += "?" + urllib.parse.urlencode(params)
        elif params:
            body = urllib.parse.urlencode(params)
        headers = {"Authorization": self.auth}
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if body is None and method == "POST":
            body = b""
        status, data = request(method, url, headers=headers, body=body, verify_ssl=self.verify)
        if status == 401:
            raise ProxmoxError("Proxmox: API-Token ungültig.")
        if status == 403:
            raise ProxmoxError("Proxmox: Dem API-Token fehlen Rechte für diese Aktion.")
        if status >= 400:
            msg = data.get("message") or data.get("errors") if isinstance(data, dict) else data
            raise ProxmoxError(f"Proxmox: HTTP {status} {msg or ''}".strip())
        return data.get("data") if isinstance(data, dict) else data

    # --- lesen ---
    def version(self) -> dict:
        return self._req("GET", "/version")

    def nodes(self) -> list[dict]:
        return self._req("GET", "/nodes") or []

    def guests(self) -> list[dict]:
        """Alle LXC und VMs clusterweit (status, cpu, mem, tags …)."""
        return [g for g in self._req("GET", "/cluster/resources", {"type": "vm"}) or []
                if g.get("type") in ("lxc", "qemu")]

    def storages(self) -> list[dict]:
        return [s for s in self._req("GET", "/cluster/resources", {"type": "storage"}) or []]

    def guest_config(self, node: str, kind: str, vmid: int) -> dict:
        return self._req("GET", f"/nodes/{node}/{kind}/{vmid}/config") or {}

    def storage_content(self, node: str, storage: str, content: str = "backup") -> list[dict]:
        return self._req("GET", f"/nodes/{node}/storage/{storage}/content", {"content": content}) or []

    def backup_jobs(self) -> list[dict]:
        return self._req("GET", "/cluster/backup") or []

    def tasks(self, node: str, typefilter: str = "vzdump", limit: int = 30) -> list[dict]:
        return self._req("GET", f"/nodes/{node}/tasks", {"typefilter": typefilter, "limit": limit}) or []

    def privileges(self, path: str = "/") -> set[str]:
        """Rechte, die dieser Token auf ``path`` hat (für die Hinweise, welches Recht fehlt)."""
        perms = self._req("GET", "/access/permissions", {"path": path}) or {}
        return {k for k, v in (perms.get(path) or {}).items() if v}

    def node_config(self, node: str) -> dict:
        return self._req("GET", f"/nodes/{node}/config") or {}

    def certificates(self, node: str) -> list[dict]:
        """Zertifikate des Webdienstes (pve-ssl.pem, pveproxy-ssl.pem) mit issuer, san, notafter."""
        return self._req("GET", f"/nodes/{node}/certificates/info") or []

    def acme_accounts(self) -> list[str]:
        return [a.get("name", "") for a in self._req("GET", "/cluster/acme/account") or []]

    def acme_plugins(self) -> list[dict]:
        return self._req("GET", "/cluster/acme/plugins") or []

    def task_status(self, node: str, upid: str) -> dict:
        return self._req("GET", f"/nodes/{node}/tasks/{urllib.parse.quote(upid, safe='')}/status") or {}

    def task_log(self, node: str, upid: str, limit: int = 500) -> list[str]:
        lines = self._req("GET", f"/nodes/{node}/tasks/{urllib.parse.quote(upid, safe='')}/log",
                          {"start": 0, "limit": limit}) or []
        return [ln.get("t", "") for ln in lines]

    # --- schreiben ---
    def power(self, node: str, kind: str, vmid: int, action: str) -> str:
        if action not in ("start", "shutdown", "reboot", "stop"):
            raise ProxmoxError(f"Unbekannte Aktion {action}")
        return self._req("POST", f"/nodes/{node}/{kind}/{vmid}/status/{action}")

    # ACME (Let's Encrypt für den Webdienst von Proxmox) – braucht Sys.Modify auf /
    def set_acme_plugin(self, plugin_id: str, api: str, data: dict[str, str], delay: int, update: bool) -> None:
        """DNS-Plugin anlegen oder ändern. Proxmox erwartet die Zugangsdaten als KEY=wert-Zeilen, base64-kodiert."""
        lines = "\n".join(f"{k}={v}" for k, v in data.items())
        params = {"api": api, "data": base64.b64encode(lines.encode()).decode(), "validation-delay": delay}
        if update:
            self._req("PUT", f"/cluster/acme/plugins/{plugin_id}", params)
        else:
            self._req("POST", "/cluster/acme/plugins", {"id": plugin_id, "type": "dns", **params})

    def set_node_config(self, node: str, **values) -> None:
        self._req("PUT", f"/nodes/{node}/config", values)

    def order_certificate(self, node: str, force: bool) -> str:
        """Bestellt das Zertifikat für die ACME-Domains des Nodes → UPID der Aufgabe."""
        return self._req("POST", f"/nodes/{node}/certificates/acme/certificate", {"force": int(force)})
