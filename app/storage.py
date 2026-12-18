"""Kleine JSON-Ablage im Datenverzeichnis (Standard: /var/lib/admin-dashboard)."""

from __future__ import annotations

import copy
import json
import os
import threading
from contextlib import contextmanager
from pathlib import Path

DATA_DIR = Path(os.environ.get("DASHBOARD_DATA_DIR", "/var/lib/admin-dashboard"))
_lock = threading.Lock()


def _path(name: str) -> Path:
    return DATA_DIR / f"{name}.json"


def load(name: str, default: dict | None = None) -> dict:
    p = _path(name)
    if not p.exists():
        return copy.deepcopy(default or {})
    with p.open() as f:
        data = json.load(f)
    for k, v in (default or {}).items():
        if k not in data:
            data[k] = copy.deepcopy(v)      # Kopie: Vorgaben mit Listen/Dicts dürfen nie verändert werden
    return data


def save(name: str, data: dict) -> None:
    """Atomar schreiben, nur für den Besitzer lesbar (enthält Secrets)."""
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        p = _path(name)
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        _keep_owner(tmp)
        os.replace(tmp, p)


def _keep_owner(path: Path) -> None:
    """Schreibt root (z. B. „manage.py passwd“ direkt aufgerufen), bleibt die Datei beim Dienstbenutzer –
    sonst kann der Dienst sie danach nicht mehr lesen."""
    try:
        st = DATA_DIR.stat()
        if os.geteuid() == 0 and st.st_uid != 0:
            os.chown(path, st.st_uid, st.st_gid)
    except (AttributeError, OSError):
        pass


_store_locks: dict[str, threading.RLock] = {}


@contextmanager
def locked(name: str, default: dict | None = None):
    """Lesen – ändern – schreiben am Stück, damit sich Seite und Hintergrund-Job nicht überschreiben:

        with storage.locked("monitor", DEFAULTS) as s:
            s["manual"].append(url)
    """
    with _lock:
        lock = _store_locks.setdefault(name, threading.RLock())
    with lock:
        data = load(name, default)
        yield data
        save(name, data)
