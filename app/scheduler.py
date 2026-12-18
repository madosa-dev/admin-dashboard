"""Sehr einfacher Hintergrund-Planer (ein Thread) für wiederkehrende Aufgaben
wie Monitor-Checks und Backup-Warnungen. Wird von run.py gestartet."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger("scheduler")


@dataclass
class Job:
    name: str
    interval: int                 # Sekunden
    func: Callable[[], None]
    delay: int = 30               # erste Ausführung nach Start
    next_run: float = field(default=0.0)
    last_error: str | None = None
    running: bool = False


JOBS: list[Job] = []
_started = False


def register(name: str, interval: int, func: Callable[[], None], delay: int = 30) -> None:
    JOBS.append(Job(name, interval, func, delay))


def _loop() -> None:
    now = time.time()
    for j in JOBS:
        j.next_run = now + j.delay
    while True:
        now = time.time()
        for j in JOBS:
            # Jeder Lauf in eigenem Thread: ein langsamer Job (Speedtest bei schlechter Leitung) hält die
            # anderen nicht auf. Läuft derselbe Job noch, wird er nicht doppelt gestartet.
            if now >= j.next_run and not j.running:
                j.next_run = now + j.interval
                j.running = True
                threading.Thread(target=_run, args=(j,), name=f"job:{j.name}", daemon=True).start()
        time.sleep(5)


def _run(j: Job) -> None:
    try:
        j.func()
        j.last_error = None
    except Exception as e:  # ein kaputter Job darf den Planer nicht stoppen
        j.last_error = str(e)
        log.exception("Job %s fehlgeschlagen", j.name)
    finally:
        j.running = False


def start() -> None:
    global _started
    if _started or not JOBS:
        return
    _started = True
    threading.Thread(target=_loop, name="scheduler", daemon=True).start()
