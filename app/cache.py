"""Mini-Cache im Speicher für langsame externe Abfragen (Wetter, Kalender, Fotos).

- Werte gelten ``ttl`` Sekunden – gezählt ab dem Moment, in dem die Antwort da ist (eine langsame Abfrage wäre
  sonst schon abgelaufen, bevor sie ankommt).
- Klemmt eine Quelle, wird der Fehler kurz gemerkt (nicht bei jedem Seitenaufruf neu ins Timeout laufen)
  und solange der letzte gute Wert weitergegeben.
- Fragt gerade schon jemand dieselbe Quelle, wird nicht doppelt gefragt: Wer einen alten Wert hat, bekommt den
  sofort, die anderen warten auf das eine Ergebnis. Eine hängende Quelle belegt so nur einen Arbeiter statt alle.
- Abgelaufene Einträge werden beim Schreiben entfernt, damit der Speicher nicht wächst.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

ERROR_TTL = 60          # so lange wird eine fehlgeschlagene Abfrage nicht wiederholt
STALE_MAX = 6 * 3600    # so lange darf ein abgelaufener Wert bei Fehlern noch aushelfen
WAIT_MAX = 60           # so lange wartet ein Aufrufer auf die laufende Abfrage eines anderen, dann fragt er selbst


class _Flight:
    """Eine laufende Abfrage. ``dropped``: clear() kam dazwischen – das Ergebnis gilt nur noch für den Aufrufer."""
    __slots__ = ("done", "dropped")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.dropped = False


_data: dict[str, tuple[float, int, Any]] = {}       # Schlüssel -> (gespeichert um, ttl, Wert)
_errors: dict[str, tuple[float, Exception]] = {}    # Schlüssel -> (Zeitpunkt, Fehler)
_flights: dict[str, _Flight] = {}                   # Schlüssel -> laufende Abfrage
_lock = threading.Lock()


def cached(key: str, ttl: int, fn: Callable[[], Any], stale: int = STALE_MAX) -> Any:
    """``stale``: wie lange ein abgelaufener Wert bei Fehlern noch aushelfen darf (für Live-Zustände kurz halten)."""
    waited = False
    while True:
        now = time.time()
        with _lock:
            hit = _data.get(key)
            if hit and now - hit[0] < hit[1]:
                return hit[2]
            old = hit if hit and now - hit[0] < hit[1] + stale else None
            err = _errors.get(key)
            if err and now - err[0] < ERROR_TTL:
                if old:
                    return old[2]
                raise err[1]
            flight = _flights.get(key)
            if flight is None:
                flight = mine = _flights[key] = _Flight()
                break
            if waited:                  # die andere Abfrage hängt (oder schon die nächste läuft): selbst fragen
                mine = None
                break
            if old:
                return old[2]           # jemand holt schon Neues – bis dahin reicht der alte Wert
        flight.done.wait(WAIT_MAX)
        waited = True

    try:
        value = fn()
    except Exception as e:
        done = time.time()
        with _lock:
            if not (mine and mine.dropped):
                _errors[key] = (done, e)
            old = _data.get(key)
        if old and done - old[0] < old[1] + stale:
            return old[2]
        raise
    else:
        done = time.time()
        with _lock:
            if not (mine and mine.dropped):
                _data[key] = (done, ttl, value)
                _errors.pop(key, None)
            for k in [k for k, (t, life, _) in _data.items() if done - t > life + STALE_MAX]:
                del _data[k]
            for k in [k for k, (t, _) in _errors.items() if done - t > ERROR_TTL]:
                del _errors[k]
        return value
    finally:
        if mine:
            with _lock:
                if _flights.get(key) is mine:
                    del _flights[key]
            mine.done.set()


def clear(prefix: str = "") -> None:
    with _lock:
        for d in (_data, _errors):
            for k in [k for k in d if k.startswith(prefix)]:
                del d[k]
        # laufende Abfragen arbeiten noch mit dem alten Stand (z. B. alten Zugangsdaten): ihr Ergebnis nicht merken
        for k in [k for k in _flights if k.startswith(prefix)]:
            _flights.pop(k).dropped = True
