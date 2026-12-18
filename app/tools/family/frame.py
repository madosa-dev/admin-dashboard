"""Fotorahmen: zufällige Fotos aus Immich im Vollbild – Favoriten, ein Album oder alle Fotos,
dazu die Rückblicke von heute. Antippen führt zurück zur Startseite."""

from __future__ import annotations

import re

from flask import jsonify

from ... import cache, integrations
from ...integrations import IntegrationError
from . import bp, memories, state

FRAME_DEFAULTS = {"source": "favorites", "album": "", "seconds": 20}
SOURCES = ("favorites", "album", "all")
ALBUM_ID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
FRAME_SIZE = 100          # so viele Fotos je Auswahl; nach einer Stunde wird neu gezogen
MAX_MEMORIES = 12


def frame_cfg(s: dict | None = None) -> dict:
    return {**FRAME_DEFAULTS, **(s or state()).get("frame", {})}


def frame_ready() -> bool:
    return integrations.configured("immich")


def albums() -> list[dict]:
    """Alben des Immich-Kontos (für die Auswahl beim Einrichten)."""
    return cache.cached("family:immich-albums", 600, lambda: integrations.immich().albums())


def _label(taken: str, place: str) -> str:
    from .kalender import MONTHS
    when = f"{MONTHS[int(taken[5:7]) - 1]} {taken[:4]}" if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])-\d\d", taken or "") else ""
    return " · ".join(x for x in (when, place) if x)


def frame_photos() -> list[dict]:
    """[{id, label}] – die heutigen Rückblicke und eine zufällige Auswahl, die eine Stunde lang gleich bleibt."""
    if not frame_ready():
        return []
    cfg = frame_cfg()
    album = cfg["album"] if cfg["source"] == "album" else ""
    try:
        picked = cache.cached(f"family:frame:{cfg['source']}:{album}", 3600, lambda: integrations.immich().random(
            FRAME_SIZE, favorite=cfg["source"] == "favorites", album=album))
    except IntegrationError:
        picked = []
    out: dict[str, dict] = {}
    for m in memories():
        n = m["years_ago"]
        for a in m["assets"]:
            if a.get("type") != "VIDEO" and len(out) < MAX_MEMORIES:
                out[a["id"]] = {"id": a["id"], "label": f"Heute vor {n} {'Jahr' if n == 1 else 'Jahren'}"}
    for a in picked:
        out.setdefault(a["id"], {"id": a["id"], "label": _label(a["taken"], a["place"])})
    return list(out.values())


@bp.route("/frame.json")
def frame_json():
    return jsonify({"seconds": frame_cfg()["seconds"], "photos": frame_photos()})
