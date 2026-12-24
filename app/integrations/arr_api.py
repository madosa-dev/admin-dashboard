"""Medien-Apps („Arr“): Radarr, Sonarr, Prowlarr, SABnzbd, qBittorrent, Seerr, Jellyfin und Recyclarr.

Jede Klasse liefert schon aufbereitete, kleine Dicts – das Tool muss die Eigenheiten der APIs nicht kennen.
"""

from __future__ import annotations

import hashlib
import threading
import time
import urllib.parse
from datetime import date, datetime, timezone

from . import IntegrationError
from .http import request


class ArrError(IntegrationError):
    pass


def _check(name: str, status: int, data, hint: str = "API-Schlüssel ungültig"):
    if status in (401, 403):
        raise ArrError(f"{name}: {hint}.")
    if status >= 400:
        raise ArrError(f"{name}: HTTP {status}")
    return data


def _epoch(iso: str | None) -> int | None:
    """ISO-Zeit der APIs (meist UTC mit „Z“) → Unix-Zeit."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


def _sxe(season, episode) -> str:
    try:
        return f"S{int(season):02d}E{int(episode):02d}"
    except (TypeError, ValueError):
        return ""


class Recyclarr:
    """Ab v9 liefert die Server-API die Version einschließlich Build-Metadaten."""

    def __init__(self, url: str, api_key: str):
        self.base = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def version(self) -> str:
        status, data = request("GET", self.base + "/api/v1/server", headers=self.headers, timeout=10)
        _check("Recyclarr", status, data)
        version = data.get("version") if isinstance(data, dict) else None
        if not isinstance(version, str) or not version.split("+", 1)[0].strip():
            raise ArrError("Recyclarr hat keine Serverversion gemeldet.")
        return version.split("+", 1)[0].strip()


# --- Radarr / Sonarr / Prowlarr ---------------------------------------------------------------

class Starr:
    """Radarr und Sonarr (API v3) sowie Prowlarr (API v1) – gleicher Aufbau, gleicher Schlüssel-Header."""

    def __init__(self, kind: str, url: str, api_key: str):
        self.kind = kind                                   # "radarr" | "sonarr" | "prowlarr"
        self.name = kind.capitalize()
        self.web = url.rstrip("/")
        self.base = f"{self.web}/api/{'v1' if kind == 'prowlarr' else 'v3'}"
        self.headers = {"X-Api-Key": api_key}

    def _call(self, method: str, path: str, timeout: int = 15, body=None):
        status, data = request(method, self.base + path, headers=self.headers, timeout=timeout, body=body)
        return _check(self.name, status, data)

    def version(self) -> str:
        return str((self._call("GET", "/system/status") or {}).get("version") or "?")

    def updates(self) -> list[dict]:
        """Versionen der App, neueste zuerst, mit Changelog: [{version, ts, new: [...], fixed: [...], installed}]."""
        out = []
        for u in self._call("GET", "/update") or []:
            ch = u.get("changes") or {}
            out.append({"version": str(u.get("version") or ""), "ts": _epoch(u.get("releaseDate")) or 0,
                        "new": [str(x) for x in ch.get("new") or []], "fixed": [str(x) for x in ch.get("fixed") or []],
                        "installed": bool(u.get("installed"))})
        return [u for u in out if u["version"]]

    def health(self) -> list[dict]:
        """Warnungen und Fehler der App: [{type: warning|error|notice, source, message}]."""
        return [{"type": h.get("type") or "warning", "source": h.get("source") or "", "message": h.get("message") or ""}
                for h in (self._call("GET", "/health") or []) if h.get("type") != "ok"]

    def disk(self) -> dict | None:
        """Platz auf dem Medien-Laufwerk (/data, sonst das größte)."""
        items = [d for d in (self._call("GET", "/diskspace") or []) if d.get("totalSpace")]
        if not items:
            return None
        d = next((d for d in items if d.get("path") == "/data"), None) or max(items, key=lambda d: d["totalSpace"])
        return {"path": d.get("path"), "free": d.get("freeSpace", 0), "total": d["totalSpace"]}

    # Warteschlange --------------------------------------------------------------
    def queue(self) -> list[dict]:
        extra = "includeMovie=true" if self.kind == "radarr" else "includeSeries=true&includeEpisode=true"
        data = self._call("GET", f"/queue?pageSize=100&{extra}") or {}
        out = []
        for q in data.get("records", []):
            size, left = float(q.get("size") or 0), float(q.get("sizeleft") or 0)
            if self.kind == "radarr":
                m = q.get("movie") or {}
                title = f"{m['title']} ({m['year']})" if m.get("title") and m.get("year") else (m.get("title") or q.get("title"))
                sub = ""
            else:
                s, e = q.get("series") or {}, q.get("episode") or {}
                title = s.get("title") or q.get("title")
                sub = " · ".join(x for x in (_sxe(e.get("seasonNumber"), e.get("episodeNumber")), e.get("title")) if x)
            msgs = [m for sm in q.get("statusMessages") or [] for m in (sm.get("messages") or [sm.get("title")]) if m]
            problem = ""
            if (q.get("trackedDownloadStatus") in ("warning", "error") or q.get("status") in ("warning", "failed")
                    or q.get("trackedDownloadState") in ("importBlocked", "failedPending")):
                problem = "; ".join(dict.fromkeys(msgs)) or q.get("errorMessage") or "Hängt fest"
            eta = _epoch(q.get("estimatedCompletionTime"))
            out.append({
                "app": self.kind, "id": q.get("id"), "title": title or "?", "sub": sub, "release": q.get("title") or "",
                "size": size, "left": left, "pct": round((size - left) / size * 100) if size else 0,
                "eta": eta if eta and eta > time.time() else None, "protocol": q.get("protocol") or "",
                "client": q.get("downloadClient") or "", "status": q.get("status") or "",
                "state": q.get("trackedDownloadState") or "", "problem": problem[:300],
            })
        return out

    def queue_remove(self, queue_id: int, blocklist: bool = True) -> None:
        """Download entfernen; mit Sperrliste sucht die App gleich nach einem anderen Release."""
        q = urllib.parse.urlencode({"removeFromClient": "true", "blocklist": str(blocklist).lower(), "skipRedownload": "false"})
        self._call("DELETE", f"/queue/{int(queue_id)}?{q}")

    # Torrents an/aus – über die Verzögerungsprofile (Delay Profiles) -----------------
    def _delay_profiles(self) -> list[dict]:
        profiles = self._call("GET", "/delayprofile") or []
        if not profiles:
            raise ArrError(f"{self.name}: kein Verzögerungsprofil gefunden.")
        return profiles

    def torrents_enabled(self) -> bool:
        """True, solange irgendein Verzögerungsprofil Torrents erlaubt."""
        return any(p.get("enableTorrent") for p in self._delay_profiles())

    def set_torrents(self, enabled: bool) -> None:
        """Torrents in allen Verzögerungsprofilen erlauben oder verbieten. Aus heißt: Usenet bleibt an und wird
        bevorzugt – die App lehnt Torrent-Releases dann ab („Torrent is not enabled for this delay profile“)."""
        for p in self._delay_profiles():
            if bool(p.get("enableTorrent")) == enabled:
                continue
            p["enableTorrent"] = enabled
            if not enabled:
                p["enableUsenet"] = True
                p["preferredProtocol"] = "usenet"
            self._call("PUT", f"/delayprofile/{int(p['id'])}", body=p)

    # Bibliothek -----------------------------------------------------------------
    def imported(self, n: int = 10) -> list[dict]:
        """Zuletzt in die Bibliothek übernommen (eventType 3 = downloadFolderImported)."""
        return self._history(n, 3)

    def failed(self, n: int = 20) -> list[dict]:
        """Zuletzt fehlgeschlagene Downloads (eventType 4 = downloadFailed) – die App sucht danach selbst neu."""
        return self._history(n, 4)

    def _history(self, n: int, event: int) -> list[dict]:
        extra = "includeMovie=true" if self.kind == "radarr" else "includeSeries=true&includeEpisode=true"
        data = self._call("GET", f"/history?pageSize={n}&sortKey=date&sortDirection=descending&eventType={event}&{extra}") or {}
        out = []
        for h in data.get("records", []):
            q = ((h.get("quality") or {}).get("quality") or {}).get("name") or ""
            code = ""
            if self.kind == "radarr":
                m = h.get("movie") or {}
                title = f"{m['title']} ({m['year']})" if m.get("title") and m.get("year") else (m.get("title") or h.get("sourceTitle"))
                sub = q
            else:
                s, e = h.get("series") or {}, h.get("episode") or {}
                title = s.get("title") or h.get("sourceTitle")
                code = _sxe(e.get("seasonNumber"), e.get("episodeNumber"))
                sub = " · ".join(x for x in (code, e.get("title"), q) if x)
            out.append({"app": self.kind, "id": h.get("id"), "ts": _epoch(h.get("date")) or 0, "title": title or "?", "sub": sub,
                        "code": code, "reason": str((h.get("data") or {}).get("message") or "")[:200]})
        return out

    def calendar(self, start: date, end: date) -> list[dict]:
        """Termine im Zeitraum: Filmstarts (Kino, digital, Blu-ray) bzw. neue Folgen."""
        extra = "" if self.kind == "radarr" else "&includeSeries=true"
        data = self._call("GET", f"/calendar?start={start.isoformat()}&end={end.isoformat()}{extra}") or []
        lo, hi = _epoch(f"{start.isoformat()}T00:00:00Z") or 0, _epoch(f"{end.isoformat()}T23:59:59Z") or 0
        out = []
        for x in data:
            if self.kind == "radarr":
                title = f"{x['title']} ({x['year']})" if x.get("title") and x.get("year") else (x.get("title") or "?")
                for key, label in (("inCinemas", "Kino"), ("digitalRelease", "Digital"), ("physicalRelease", "Blu-ray")):
                    t = _epoch(x.get(key))
                    if t and lo <= t <= hi:
                        out.append({"app": "radarr", "ts": t, "title": title, "sub": label, "has_file": bool(x.get("hasFile")),
                                    "all_day": True})
            else:
                t = _epoch(x.get("airDateUtc"))
                if not t:
                    continue
                sub = " · ".join(v for v in (_sxe(x.get("seasonNumber"), x.get("episodeNumber")), x.get("title")) if v)
                out.append({"app": "sonarr", "ts": t, "title": (x.get("series") or {}).get("title") or "?", "sub": sub,
                            "has_file": bool(x.get("hasFile")), "all_day": False})
        return out


# --- SABnzbd ---------------------------------------------------------------------------------

class Sabnzbd:
    def __init__(self, url: str, api_key: str):
        self.web = url.rstrip("/")
        self.key = api_key

    def _call(self, mode: str, **params):
        q = urllib.parse.urlencode({"mode": mode, "output": "json", "apikey": self.key, **params})
        status, data = request("GET", f"{self.web}/api?{q}", timeout=15)
        data = _check("SABnzbd", status, data)
        if isinstance(data, dict) and data.get("error"):
            raise ArrError(f"SABnzbd: {data['error']}")
        if not isinstance(data, (dict, list)):
            raise ArrError("SABnzbd: unerwartete Antwort (Adresse prüfen).")
        return data

    def version(self) -> str:
        return str(self._call("version").get("version") or "?")

    def queue(self) -> dict:
        q = self._call("queue", limit=50).get("queue") or {}
        try:
            kbps = float(q.get("kbpersec") or 0)
        except ValueError:
            kbps = 0.0
        return {"paused": bool(q.get("paused")), "status": q.get("status") or "", "speed": kbps * 1024,
                "count": int(q.get("noofslots") or 0), "timeleft": q.get("timeleft") or ""}

    def pause(self) -> None:
        self._call("pause")

    def resume(self) -> None:
        self._call("resume")


# --- qBittorrent -------------------------------------------------------------------------------

_qbit_sid: dict[str, str] = {}          # Sitzungs-Cookie je Adresse+Benutzer, damit nicht jede Abfrage neu anmeldet
_qbit_lock = threading.Lock()


class QBittorrent:
    """Web-API v2. Meldet sich mit Benutzer/Passwort an und merkt sich die Sitzung.
    Das Cookie heißt bis 4.x „SID“, ab 5.x „QBT_SID_<Port>“; Erfolg ist „200 Ok.“ (4.x) oder „204“ (5.x).
    Vorsicht: Nach 5 falschen Anmeldungen sperrt qBittorrent die Adresse für eine Stunde."""

    def __init__(self, url: str, user: str, password: str):
        self.web = url.rstrip("/")
        self.user, self.password = user, password
        # Passwort (gehasht) gehört zum Schlüssel: nach einer Änderung in den Einstellungen wird neu angemeldet.
        self._key = f"{self.web}|{user}|{hashlib.sha256(password.encode()).hexdigest()[:16]}"

    def _login(self) -> str:
        body = urllib.parse.urlencode({"username": self.user, "password": self.password})
        hdrs: dict = {}
        status, data = request("POST", f"{self.web}/api/v2/auth/login", body=body, resp_headers=hdrs, timeout=10,
                               headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "text/plain"})
        if status == 403:
            raise ArrError("qBittorrent: zu viele Fehlversuche – die Adresse ist vorübergehend gesperrt.")
        cookie = ""
        for part in hdrs.get("set-cookie", "").replace(",", ";").split(";"):
            name, _, value = part.strip().partition("=")
            if value and (name == "SID" or name.startswith("QBT_SID")):
                cookie = f"{name}={value}"
                break
        if status >= 400 or str(data or "").strip() == "Fails." or not cookie:
            raise ArrError("qBittorrent: Benutzer oder Passwort falsch.")
        with _qbit_lock:
            _qbit_sid[self._key] = cookie
        return cookie

    def _call(self, method: str, path: str, form: dict | None = None):
        for attempt in (1, 2):
            with _qbit_lock:
                sid = _qbit_sid.get(self._key)
            headers = {"Cookie": sid or self._login()}
            body = None
            if form is not None:
                body = urllib.parse.urlencode(form)
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            status, data = request(method, f"{self.web}/api/v2{path}", headers=headers, body=body, timeout=10)
            if status == 403 and attempt == 1:           # Sitzung abgelaufen
                with _qbit_lock:
                    _qbit_sid.pop(self._key, None)
                continue
            return status, data
        return status, data

    def version(self) -> str:
        status, data = self._call("GET", "/app/version")
        return str(_check("qBittorrent", status, data)).strip() or "?"

    def transfer(self) -> dict:
        """connection_status: connected (Port offen) | firewalled (verbunden, Port zu) | disconnected."""
        status, data = self._call("GET", "/transfer/info")
        t = _check("qBittorrent", status, data) or {}
        status, items = self._call("GET", "/torrents/info?filter=active")
        active = len(items) if status < 400 and isinstance(items, list) else 0
        status, paused = self._call("GET", "/torrents/info?filter=stopped")
        if status == 404 or not isinstance(paused, list):                    # qBittorrent 4.x heißt es „paused“
            status, paused = self._call("GET", "/torrents/info?filter=paused")
        stopped = len(paused) if isinstance(paused, list) else 0
        return {"connection": t.get("connection_status") or "unknown", "dl": t.get("dl_info_speed") or 0,
                "up": t.get("up_info_speed") or 0, "active": active, "stopped": stopped}

    def _all(self, new: str, old: str) -> None:
        status, data = self._call("POST", f"/torrents/{new}", {"hashes": "all"})
        if status == 404:                                                    # qBittorrent 4.x
            status, data = self._call("POST", f"/torrents/{old}", {"hashes": "all"})
        _check("qBittorrent", status, data)

    def stop_all(self) -> None:
        self._all("stop", "pause")

    def start_all(self) -> None:
        self._all("start", "resume")


# --- Seerr (früher Jellyseerr/Overseerr) -------------------------------------------------------

REQUEST_STATUS = {1: "wartet", 2: "freigegeben", 3: "abgelehnt", 4: "fehlgeschlagen", 5: "fertig"}
MEDIA_STATUS = {2: "wartet", 3: "wird geladen", 4: "teilweise da", 5: "verfügbar", 6: "gelöscht"}
TMDB_IMG = "https://image.tmdb.org/t/p/w154"


class Seerr:
    def __init__(self, url: str, api_key: str):
        self.web = url.rstrip("/")
        self.base = self.web + "/api/v1"
        self.headers = {"X-Api-Key": api_key}

    def _call(self, method: str, path: str, body=None):
        status, data = request(method, self.base + path, headers=self.headers, body=body, timeout=15)
        return _check("Seerr", status, data)

    def version(self) -> str:
        return str((self._call("GET", "/status") or {}).get("version") or "?")

    def counts(self) -> dict:
        return self._call("GET", "/request/count") or {}

    def details(self, media_type: str, tmdb_id: int) -> dict:
        """Titel, Jahr und Poster – auf Deutsch, wie in Seerr eingestellt."""
        kind = "movie" if media_type == "movie" else "tv"
        d = self._call("GET", f"/{kind}/{int(tmdb_id)}?language=de") or {}
        day = d.get("releaseDate") or d.get("firstAirDate") or ""
        return {"title": d.get("title") or d.get("name") or f"TMDB {tmdb_id}", "year": day[:4],
                "poster": TMDB_IMG + d["posterPath"] if d.get("posterPath") else ""}

    def requests(self, flt: str = "pending", take: int = 20) -> list[dict]:
        """Anfragen ohne Titel: [{id, status, type, tmdb, created, by, seasons, media_status}] – Titel über details()."""
        data = self._call("GET", f"/request?take={int(take)}&skip=0&filter={flt}&sort=added") or {}
        out = []
        for r in data.get("results", []):
            m = r.get("media") or {}
            by = r.get("requestedBy") or {}
            out.append({"id": r.get("id"), "status": r.get("status"), "type": r.get("type") or m.get("mediaType"),
                        "tmdb": m.get("tmdbId"), "created": _epoch(r.get("createdAt")) or 0,
                        "by": by.get("displayName") or by.get("jellyfinUsername") or by.get("username") or "?",
                        "seasons": [s.get("seasonNumber") for s in r.get("seasons") or []], "media_status": m.get("status"),
                        "is4k": bool(r.get("is4k"))})
        return out

    def approve(self, request_id: int) -> None:
        self._call("POST", f"/request/{int(request_id)}/approve")

    def decline(self, request_id: int) -> None:
        self._call("POST", f"/request/{int(request_id)}/decline")


# --- Jellyfin --------------------------------------------------------------------------------

class Jellyfin:
    def __init__(self, url: str, api_key: str):
        self.web = url.rstrip("/")
        self.headers = {"Authorization": f'MediaBrowser Client="admin-dashboard", Token="{api_key}"'}

    def _call(self, path: str):
        status, data = request("GET", self.web + path, headers=self.headers, timeout=15)
        return _check("Jellyfin", status, data)

    def version(self) -> str:
        return str((self._call("/System/Info") or {}).get("Version") or "?")

    def counts(self) -> dict:
        c = self._call("/Items/Counts") or {}
        return {"movies": c.get("MovieCount", 0), "series": c.get("SeriesCount", 0), "episodes": c.get("EpisodeCount", 0)}

    def playing(self) -> list[dict]:
        out = []
        for s in self._call("/Sessions?activeWithinSeconds=900") or []:
            it = s.get("NowPlayingItem")
            if not it:
                continue
            ps = s.get("PlayState") or {}
            run, pos = it.get("RunTimeTicks") or 0, ps.get("PositionTicks") or 0
            if it.get("Type") == "Episode":
                title = it.get("SeriesName") or it.get("Name")
                sub = " · ".join(x for x in (_sxe(it.get("ParentIndexNumber"), it.get("IndexNumber")), it.get("Name")) if x)
            else:
                title = f"{it.get('Name')} ({it['ProductionYear']})" if it.get("ProductionYear") else it.get("Name")
                sub = ""
            method = ps.get("PlayMethod") or ""
            out.append({"user": s.get("UserName") or "?", "device": s.get("DeviceName") or s.get("Client") or "",
                        "title": title or "?", "sub": sub, "pct": round(pos / run * 100) if run else 0,
                        "paused": bool(ps.get("IsPaused")), "transcode": method == "Transcode"})
        return out
