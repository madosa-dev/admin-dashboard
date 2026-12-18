"""Jinja-Filter für Zahlen, Größen und Zeiten (deutsche Schreibweise)."""

from __future__ import annotations

import time
from datetime import datetime


def size(n) -> str:
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "–"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return "–"


def duration(seconds) -> str:
    try:
        s = int(seconds or 0)
    except (TypeError, ValueError):
        return "–"
    if s <= 0:
        return "–"
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    if d:
        return f"{d} T {h} Std"
    if h:
        return f"{h} Std {m} Min"
    return f"{m} Min"


def pct(value, total=None) -> str:
    try:
        v = float(value or 0) / float(total) if total else float(value or 0)
    except (TypeError, ValueError, ZeroDivisionError):
        return "–"
    return f"{v * 100:.0f} %"


def ts(epoch, fmt: str = "%d.%m.%Y %H:%M") -> str:
    try:
        return datetime.fromtimestamp(int(epoch)).strftime(fmt) if epoch else "–"
    except (TypeError, ValueError, OSError):
        return "–"


def ago(epoch) -> str:
    try:
        diff = time.time() - int(epoch)
    except (TypeError, ValueError):
        return "–"
    if diff < 90:
        return "gerade eben"
    if diff < 3600:
        return f"vor {int(diff // 60)} Min"
    if diff < 86400:
        return f"vor {int(diff // 3600)} Std"
    return f"vor {int(diff // 86400)} Tagen"


def init_app(app) -> None:
    for name, f in {"size": size, "duration": duration, "pct": pct, "ts": ts, "ago": ago}.items():
        app.add_template_filter(f, name)
