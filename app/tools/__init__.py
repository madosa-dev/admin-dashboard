"""Registry der Dashboard-Tools.

Ein neues Tool = ein Unterordner mit einem Flask-Blueprint und einem TOOL-Objekt,
eingetragen in TOOLS.

Jedes Tool lässt sich ein- und ausschalten (Einstellungen → Tools, beim ersten Start der Assistent unter /setup/).
Aus heißt: keine Kachel, kein Eintrag im Menü, seine Seiten geben 404, seine Hintergrund-Aufgaben ruhen. Registriert
sind immer alle – der Schalter wirkt sofort, ohne Neustart. Stand in tools.json:

    enabled     eingeschaltete Tools
    known       Tools, die diese Installation schon gesehen hat (Neues aus einem Update fällt so auf)
    auto        True: Neues ist von selbst an (Installationen von vor dem Schalter – dort war immer alles an)
    setup_done  der Assistent ist durch oder wurde beiseitegelegt

Fehlt die Datei, ist es eine Installation von vor dem Schalter: alles an, kein Assistent. Neue Installationen
bekommen die Datei von deploy/install.sh (manage.py init) – dort ist erst einmal alles aus.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from flask import Blueprint

from .. import storage


@dataclass
class Tool:
    slug: str                 # URL-Präfix, z. B. "dyndns"
    name: str                 # Anzeigename
    description: str          # ein Satz für die Startseite
    icon: str                 # Emoji für Karte und Navigation
    blueprint: Blueprint
    endpoint: str             # Startseite des Tools, z. B. "dyndns.index"
    summary: Callable[[], str | tuple[str, str]] | None = None  # kurzer Status für die Übersicht, optional mit Ton (ok/warn/err)
    # Hintergrund-Aufgaben: (Name, Intervall in Sekunden, Funktion)
    jobs: list[tuple[str, int, Callable[[], None]]] = field(default_factory=list)
    # Für den Assistenten und „Einstellungen → Tools“:
    about: str = ""           # zwei, drei Sätze: was das Tool im Alltag bringt
    needs: list[str] = field(default_factory=list)      # Zugänge (integrations), ohne die es nichts zeigt
    optional: list[str] = field(default_factory=list)   # Zugänge, die es besser machen
    more: tuple[str, str] | None = None                 # (Endpunkt, Text): Feinschliff im Tool selbst
    note: str = ""            # Hinweis, was außerhalb des Dashboards nötig ist (z. B. eine Integration in Home Assistant)


from .services import TOOL as _services  # noqa: E402
from .dyndns import TOOL as _dyndns  # noqa: E402
from .proxmox import TOOL as _proxmox  # noqa: E402
from .backups import TOOL as _backups  # noqa: E402
from .monitor import TOOL as _monitor  # noqa: E402
from .fritzbox import TOOL as _fritzbox  # noqa: E402
from .security import TOOL as _security  # noqa: E402
from .internet import TOOL as _internet  # noqa: E402
from .reminders import TOOL as _reminders  # noqa: E402
from .family import TOOL as _family  # noqa: E402
from .einkauf import TOOL as _einkauf  # noqa: E402
from .buecher import TOOL as _buecher  # noqa: E402
from .arr import TOOL as _arr  # noqa: E402
from .drucker import TOOL as _drucker  # noqa: E402
from .tonies import TOOL as _tonies  # noqa: E402

TOOLS: list[Tool] = [_family, _einkauf, _buecher, _tonies, _reminders, _services, _dyndns, _proxmox, _backups, _monitor, _security,
                     _internet, _fritzbox, _arr, _drucker]

# Gruppen für die Seitenleiste (Reihenfolge = Anzeige)
NAV_GROUPS: list[tuple[str, list[str]]] = [
    ("Zuhause", ["family", "einkauf", "buecher", "tonies", "reminders", "drucker"]),
    ("Web & Domains", ["services", "dyndns", "monitor", "security"]),
    ("Server", ["proxmox", "backups", "arr"]),
    ("Netzwerk", ["internet", "fritzbox"]),
]




# --- An/Aus ------------------------------------------------------------------------------------------

STORE = "tools"
# Reihenfolge der Seiten im Assistenten: erst, was jeder mit Proxmox hat, dann Netz und Domains, dann Zuhause
SETUP_ORDER = ["proxmox", "backups", "internet", "reminders", "fritzbox", "dyndns", "services", "monitor", "security",
               "family", "einkauf", "buecher", "tonies", "drucker", "arr"]
# Aufgaben, die auch für ein anderes Tool laufen: die Kachel „Einkaufsliste“ der Familien-Seite zeigt die Liste aus „Einkaufen“
JOBS_ALSO_FOR = {"einkauf": ("family",)}


def by_slug(slug: str) -> Tool | None:
    return next((t for t in TOOLS if t.slug == slug), None)


def setup_order() -> list[Tool]:
    rank = {s: i for i, s in enumerate(SETUP_ORDER)}
    return sorted(TOOLS, key=lambda t: rank.get(t.slug, len(rank)))


def state() -> dict:
    s = storage.load(STORE)
    if "enabled" not in s:      # Installation von vor dem Schalter: alles an, kein Assistent
        return {"enabled": [t.slug for t in TOOLS], "known": [t.slug for t in TOOLS], "auto": True, "setup_done": True}
    return {"enabled": list(s.get("enabled", [])), "known": list(s.get("known", [])), "auto": bool(s.get("auto")),
            "setup_done": bool(s.get("setup_done"))}


def is_enabled(slug: str, s: dict | None = None) -> bool:
    s = s or state()
    return slug in s["enabled"] or (s["auto"] and slug not in s["known"])


def enabled_tools() -> list[Tool]:
    s = state()
    return [t for t in TOOLS if is_enabled(t.slug, s)]


def new_tools() -> list[Tool]:
    """Tools, die mit einem Update dazugekommen sind und zu denen noch niemand Ja oder Nein gesagt hat."""
    s = state()
    return [t for t in TOOLS if t.slug not in s["known"] and not s["auto"]]


def _edit(change: Callable[[dict], None]) -> None:
    with storage.locked(STORE) as raw:
        s = state()
        # erst festhalten, was bisher an war (auch das „von selbst“ Eingeschaltete), dann ändern
        s["enabled"] = [t.slug for t in TOOLS if is_enabled(t.slug, s)]
        change(s)
        raw.clear()
        raw.update(s)


def set_enabled(slug: str, on: bool) -> None:
    if not by_slug(slug):
        return

    def change(s: dict) -> None:
        s["enabled"] = [x for x in s["enabled"] if x != slug] + ([slug] if on else [])
        s["known"] = sorted(set(s["known"]) | {slug})
    _edit(change)


def set_setup_done(done: bool = True) -> None:
    _edit(lambda s: s.update(setup_done=done))


def init_fresh() -> bool:
    """Neue Installation: alles aus, der Assistent fragt. Ändert nichts, wenn es schon einen Stand gibt."""
    if "enabled" in storage.load(STORE):
        return False
    storage.save(STORE, {"enabled": [], "known": [], "auto": False, "setup_done": False})
    return True


def job_enabled(slug: str) -> bool:
    s = state()
    return is_enabled(slug, s) or any(is_enabled(o, s) for o in JOBS_ALSO_FOR.get(slug, ()))


def nav_groups(only_enabled: bool = True) -> list[tuple[str, list[Tool]]]:
    s = state()
    tools = [t for t in TOOLS if not only_enabled or is_enabled(t.slug, s)]
    by = {t.slug: t for t in tools}
    groups = [(g, [by[x] for x in slugs if x in by]) for g, slugs in NAV_GROUPS]
    rest = [t for t in tools if not any(t.slug in x for _, x in NAV_GROUPS)]
    return [(g, items) for g, items in groups + [("Weitere", rest)] if items]
