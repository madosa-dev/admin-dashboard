"""Neuigkeiten der Medien-Apps für den Morgenbericht: neue Versionen mit kleinem Changelog.

Radarr, Sonarr und Prowlarr kennen ihre Versionen selbst (/update, schon nach „Neu“ und „Behoben“ getrennt), die
übrigen Apps über ihre Releases auf GitHub. Kurz auf Deutsch zusammengefasst wird mit der KI-Aufgabe aus Home Assistant
(dieselbe wie beim Einkaufen); ohne KI kommen die wichtigsten Zeilen der Release-Notes im Original.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from ... import cache, integrations, storage
from ...integrations import ARR_APPS, IntegrationError
from ...integrations.http import request

log = logging.getLogger("arr")
GITHUB = "https://api.github.com"            # die Tests setzen hier den Mock ein
STARR = ("radarr", "sonarr", "prowlarr")
REPOS = {"sabnzbd": "sabnzbd/sabnzbd", "qbit": "qbittorrent/qBittorrent", "seerr": "seerr-team/seerr",
         "jellyfin": "jellyfin/jellyfin", "recyclarr": "recyclarr/recyclarr"}
ROLE = {"radarr": "lädt Filme", "sonarr": "lädt Serien", "prowlarr": "verwaltet die Indexer (Usenet)",
        "sabnzbd": "lädt aus dem Usenet", "qbit": "Torrent-Client im Docker-Container hinter einem VPN",
        "seerr": "nimmt Film- und Serienwünsche der Familie an",
        "recyclarr": "gleicht Qualitätsprofile und benutzerdefinierte Formate mit Radarr und Sonarr ab",
        "jellyfin": "Medienserver unter Linux mit Intel-Grafik (QSV), Wiedergabe im Browser und am Fernseher"}
FIRST_DAYS = 14          # allererster Bericht: Versionen der letzten zwei Wochen, damit man gleich etwas sieht
STALE_DAYS = 7           # so lange darf eine neue Version auf sich warten lassen, bevor der Bericht daran erinnert
PER_APP = 2              # höchstens so viele neue Versionen je App
KI_MAX = 6               # Sicherung gegen Kosten: höchstens so viele KI-Zusammenfassungen je Bericht
NOTES_MAX = 8000         # so viel Release-Text bekommt die KI höchstens
SKIP_RE = re.compile(r"translat|übersetz|weblate|depend|\bbump|\bdeps?\b|\bci\b|chore|refactor|typo|lint|readme|"
                     r"workflow|github action|test(s|ing)?\b", re.I)


def vkey(v: str | None) -> tuple:
    """„release-5.3.1“, „v12.4.0“, „7.0.3.10918“ → vergleichbares Tupel."""
    m = re.search(r"\d+(?:\.\d+)*", v or "")
    return tuple(int(x) for x in m.group(0).split(".")) if m else ()


def _epoch(iso: str | None) -> int:
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return 0
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


# --- Versionen holen --------------------------------------------------------------------------------

def releases(app: str) -> list[dict]:
    """Die letzten Versionen, neueste zuerst: [{version, ts, notes, new, fixed}] – höchstens stündlich gefragt."""
    return cache.cached(f"arr:rel:{app}", 3600, lambda: _fetch(app), stale=86400)


def _fetch(app: str) -> list[dict]:
    if app in STARR:
        return [{**u, "notes": ""} for u in integrations.arr(app).updates()]
    status, data = request("GET", f"{GITHUB}/repos/{REPOS[app]}/releases?per_page=8", timeout=15,
                           headers={"Accept": "application/vnd.github+json"})
    if status >= 400 or not isinstance(data, list):
        raise IntegrationError(f"GitHub ({ARR_APPS[app]}): HTTP {status}")
    out = []
    for r in data:
        if r.get("draft") or r.get("prerelease"):
            continue
        m = re.search(r"\d+(?:\.\d+)+", str(r.get("tag_name") or ""))
        if m:
            out.append({"version": m.group(0), "ts": _epoch(r.get("published_at")), "notes": str(r.get("body") or ""),
                        "new": [], "fixed": []})
    return sorted(out, key=lambda r: vkey(r["version"]), reverse=True)


# --- Zusammenfassen ---------------------------------------------------------------------------------

def ki_entity() -> str:
    """Die KI-Aufgabe vom Einkaufen (leer = keine KI)."""
    if not integrations.configured("homeassistant"):
        return ""
    return (storage.load("einkauf").get("ki") or {}).get("entity", "") or ""


def _raw(rel: dict) -> str:
    if rel["new"] or rel["fixed"]:
        return "\n".join([f"Neu: {x}" for x in rel["new"]] + [f"Behoben: {x}" for x in rel["fixed"]])
    return rel["notes"][:NOTES_MAX]


def _bullets(text) -> list[str]:
    out = []
    for line in str(text or "").splitlines():
        m = re.match(r"^\s*(?:[•*\-–]|\d+[.)])\s+(.+)$", line)
        if m:
            item = m.group(1).replace("**", "").strip()
            if item:
                out.append(item[:140])
    return out[:3]


def ask_ki(entity: str, app: str, rel: dict) -> list[str] | None:
    """Höchstens drei Stichpunkte auf Deutsch – oder None, wenn die KI nichts Brauchbares liefert."""
    prompt = (
        f"Fasse die Release-Notes von {ARR_APPS[app]} {rel['version']} für einen Heimserver-Nutzer zusammen. "
        f"{ARR_APPS[app]} {ROLE[app]}.\n"
        "Schreibe auf Deutsch höchstens 3 Stichpunkte, jeder beginnt mit „• “ und hat höchstens 90 Zeichen. "
        "Nur was für ihn zählt: neue Funktionen, wichtige Fehlerbehebungen, Sicherheitslücken, nötige Handgriffe "
        "oder Änderungen, die etwas kaputt machen können. Weglassen: Übersetzungen, Abhängigkeiten, Build/CI, "
        "Refactoring, Kleinigkeiten nur für Windows/macOS/Android. Ist nichts davon dabei, schreibe genau "
        "„• Nur Kleinigkeiten“. Keine Einleitung, kein Schluss.\n\n" + _raw(rel))
    try:
        data = integrations.homeassistant().ai_generate(entity, "Arr-Neuigkeiten", prompt, timeout=60)
    except IntegrationError as e:
        log.info("Arr-Neuigkeiten: KI für %s %s fehlgeschlagen: %s", app, rel["version"], e)
        return None
    return _bullets(data) or None


def _md(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)                  # Links → nur der Text
    text = re.sub(r"\s+by @\S+.*$|\s+in https?://\S+", "", text)            # „by @x in https://…“ (GitHub)
    text = re.sub(r"\s*\(@?[\w.-]+\)\s*(#\d+[, ]*)+$", "", text)             # „(glassez) #25070“ (qBittorrent)
    text = re.sub(r"\s*[(\[]\s*#\d+\s*[)\]]|\s+#\d+\b", "", text)          # „(#123)“, „[ #2625 ]“, „#25070“
    text = re.sub(r"\s*\([0-9a-f]{7,40}\)", "", text)                         # Commit-Kürzel (Seerr)
    return re.sub(r"[*`]{1,2}", "", text).strip(" -:")


def fallback(rel: dict) -> list[str]:
    """Ohne KI: die ersten wichtigen Zeilen im Original (englisch)."""
    if rel["new"] or rel["fixed"]:
        items = [f"Neu: {x}" for x in rel["new"][:2]] + [f"Behoben: {x}" for x in rel["fixed"][:3]]
        return [_md(x)[:140] for x in items if not SKIP_RE.search(x)][:3] or ["Nur Kleinigkeiten"]
    lines = []
    for line in rel["notes"].splitlines():
        m = re.match(r"^\s*[-*]\s+(.+)$", line)
        if m and not SKIP_RE.search(m.group(1)):
            item = _md(m.group(1))
            if len(item) > 3:
                lines.append(item[:140])
    lines.sort(key=lambda x: not re.search(r"feature|feat|new|neu|add|security|cve|fix", x, re.I))   # Wichtiges nach oben
    return lines[:3] or ["Details in den Release-Notes"]


# --- Abschnitt im Bericht ---------------------------------------------------------------------------

def section(cfg: dict, since: float, installed: dict[str, str], now: float) -> tuple[list[str], dict]:
    """Zeilen „📰 Neuigkeiten“ und die neuen Zusammenfassungen ({"radarr:7.1.0": [...]}) zum Merken.

    ``installed``: die laufenden Versionen ({app: "7.0.3.10918"}). Gemeldet wird jede Version, die seit dem letzten
    Bericht erschienen ist, ein Update seit dem letzten Bericht und eine Version, die nach einer Woche noch nicht
    installiert ist (bei Apps, die von Hand aktualisiert werden, oder wenn das automatische Update hängt)."""
    apps = [a for a in ARR_APPS if installed.get(a) and a in ROLE]
    if not apps:
        return [], {}

    def get(app):
        try:
            return app, releases(app)
        except IntegrationError as e:
            log.info("Arr-Neuigkeiten: %s", e)
            return app, []
        except Exception:  # noqa: BLE001 – eine seltsame Antwort darf den Bericht nicht verhindern
            log.exception("Arr-Neuigkeiten: %s", app)
            return app, []
    with ThreadPoolExecutor(max_workers=6) as ex:
        rels = dict(ex.map(get, apps))

    start = since if cfg.get("versions") else now - FIRST_DAYS * 86400
    fresh: list[tuple[str, dict]] = []
    for app in apps:
        inst = vkey(installed[app])
        new = [r for r in rels[app] if r["ts"] >= start and vkey(r["version"]) >= inst]   # keine Nachzügler alter Zweige
        fresh += [(app, r) for r in new[:PER_APP]]

    notes = dict(cfg.get("rel_notes") or {})
    added: dict[str, list[str]] = {}
    entity = ki_entity()
    todo = [(app, r) for app, r in fresh if f"{app}:{r['version']}" not in notes][:KI_MAX] if entity else []
    if todo:
        with ThreadPoolExecutor(max_workers=4) as ex:
            for (app, r), res in zip(todo, ex.map(lambda x: ask_ki(entity, *x), todo)):
                if res:
                    added[f"{app}:{r['version']}"] = res
    notes.update(added)

    lines: list[str] = []
    for app, r in fresh:
        done = vkey(installed[app]) >= vkey(r["version"])
        lines.append(f"🆕 {ARR_APPS[app]} {r['version']} – " + ("installiert" if done else f"läuft noch {installed[app]}"))
        lines += [f"  • {x}" for x in notes.get(f"{app}:{r['version']}") or fallback(r)]
    prev = cfg.get("versions") or {}
    for app in apps:
        if prev.get(app) and prev[app] != installed[app]:
            lines.append(f"✅ {ARR_APPS[app]} aktualisiert: {prev[app]} → {installed[app]}")
    shown = {(app, r["version"]) for app, r in fresh}
    for app in apps:
        newest = rels[app][0] if rels[app] else None
        if (newest and vkey(newest["version"]) > vkey(installed[app]) and (app, newest["version"]) not in shown
                and newest["ts"] and now - newest["ts"] > STALE_DAYS * 86400):
            days = int((now - newest["ts"]) // 86400)
            lines.append(f"⬆️ {ARR_APPS[app]} {newest['version']} wartet seit {days} Tagen (läuft: {installed[app]})")
    return (["📰 Neuigkeiten der Apps"] + lines if lines else []), added
