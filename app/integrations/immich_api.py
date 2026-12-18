"""Immich – Rückblicke („Heute vor … Jahren“), zufällige Auswahl für den Fotorahmen und Vorschaubilder."""

from __future__ import annotations

from datetime import date

from . import IntegrationError
from .http import request


class ImmichError(IntegrationError):
    pass


class Immich:
    def __init__(self, url: str, api_key: str):
        self.base = url.rstrip("/") + "/api"
        self.headers = {"x-api-key": api_key}

    def _call(self, method: str, path: str, body=None, needs: str = "memory.read, asset.view"):
        status, data = request(method, self.base + path, headers=self.headers, body=body, timeout=20)
        if status == 401:
            raise ImmichError("Immich: API-Schlüssel ungültig.")
        if status == 403:
            raise ImmichError(f"Immich: Dem API-Schlüssel fehlen Rechte ({needs}).")
        if status >= 400:
            raise ImmichError(f"Immich: HTTP {status}")
        return data

    def _get(self, path: str):
        return self._call("GET", path)

    def version(self) -> str:
        v = self._get("/server/version")
        return f"{v.get('major')}.{v.get('minor')}.{v.get('patch')}"

    def memories(self, for_date: date | None = None) -> list[dict]:
        """Rückblicke für einen Tag: [{years_ago, year, assets:[{id, type}]}], neueste zuerst."""
        d = (for_date or date.today()).isoformat()
        try:
            data = self._get(f"/memories?for={d}") or []                   # Immich 3: nur das Datum
        except ImmichError:
            data = self._get(f"/memories?for={d}T00:00:00.000Z") or []     # ältere Versionen: Datum mit Uhrzeit
        out = []
        for m in data:
            year = (m.get("data") or {}).get("year")
            assets = [{"id": a["id"], "type": a.get("type")} for a in m.get("assets", [])
                      if not a.get("isTrashed") and not a.get("isArchived")]
            if year and assets:
                out.append({"year": year, "years_ago": date.today().year - int(year), "assets": assets})
        return sorted(out, key=lambda m: m["years_ago"])

    def albums(self) -> list[dict]:
        """Alle Alben: [{id, name, count}], nach Namen sortiert."""
        data = self._call("GET", "/albums", needs="album.read") or []
        return sorted(({"id": a["id"], "name": a.get("albumName") or "(ohne Namen)", "count": a.get("assetCount", 0)}
                       for a in data if a.get("id")), key=lambda a: a["name"].lower())

    def random(self, size: int = 100, favorite: bool = False, album: str = "") -> list[dict]:
        """Zufällige Fotos: [{id, taken (JJJJ-MM-TT), place}]. Archivierte, versteckte und gelöschte bleiben draußen."""
        body: dict = {"size": size, "type": "IMAGE", "withExif": True}
        if favorite:
            body["isFavorite"] = True
        if album:
            body["albumIds"] = [album]
        data = self._call("POST", "/search/random", body, needs="asset.read") or []
        out = []
        for a in data:
            if a.get("isTrashed") or a.get("isArchived") or a.get("visibility", "timeline") != "timeline":
                continue
            exif = a.get("exifInfo") or {}
            out.append({"id": a["id"], "taken": str(a.get("localDateTime") or a.get("fileCreatedAt") or "")[:10],
                        "place": str(exif.get("city") or "")[:40]})
        return out

    def thumbnail(self, asset_id: str, size: str = "preview") -> tuple[bytes, str]:
        status, data = request("GET", f"{self.base}/assets/{asset_id}/thumbnail?size={size}",
                               headers={**self.headers, "Accept": "image/*"}, raw=True, timeout=20)
        if status >= 400:
            raise ImmichError(f"Immich: Bild nicht verfügbar (HTTP {status})")
        kind = "jpeg" if data[:3] == b"\xff\xd8\xff" else ("png" if data[:4] == b"\x89PNG" else "webp")
        return data, f"image/{kind}"
