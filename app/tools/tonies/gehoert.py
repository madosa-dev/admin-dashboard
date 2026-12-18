"""Tonies – was wird gehört? Zählt aus dem Verlauf von Home Assistant, welche Figur wie oft und wie lange lief
(Grundlage der Hitliste).

- Signal: Die Integration „Toniebox“ führt je Box einen Sensor, dessen Zustand die Kennung der Figur ist, die gerade
  draufsteht (sonst „unknown“), und einen Mediaplayer („playing“, solange wirklich etwas läuft). Home Assistant
  zeichnet jeden Wechsel auf; gelesen wird dieser Verlauf (GET /api/history/period) – nicht der Zustand im Minutentakt.
  So geht nichts verloren, wenn das Dashboard eine Weile aus war, und beim ersten Lauf kommt alles mit, was Home
  Assistant noch aufbewahrt (üblich: zehn Tage).
- Ein Mal „gehört“: Eine Figur steht auf einer Box und läuft zusammen mindestens MIN Sekunden. Kinder heben die Figur
  ständig kurz ab – steht dieselbe Figur binnen GAP Sekunden wieder auf derselben Box, ist es dasselbe Mal. Kürzeres
  („nur mal draufgestellt“) zählt gar nicht. Hörzeit ist nur die Zeit, in der die Box wirklich spielt (nicht: Figur
  steht drauf, Geschichte ist zu Ende).
- Gemerkt wird je Tag, Figur und Box: [wie oft, Sekunden]. Was gerade läuft, steht in „open“ und zählt in der Hitliste
  schon mit; in die Tage wandert es, wenn GAP Sekunden nichts mehr kam.
- Eine Figur heißt wie im Bestand „ha:<Geräte-ID>“. Die Zuordnung Kennung → Gerät kommt aus derselben Abfrage wie die
  Boxen, damit das Zählen nicht vom Abgleich des Bestands abhängt.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, timedelta

from ... import integrations, storage
from ...integrations import IntegrationError
from ...integrations.homeassistant_api import ENTITY_ID

log = logging.getLogger("tonies")
STORE = "tonies_gehoert"
DEFAULTS = {"cursor": 0, "since": 0, "at": 0, "tried": 0, "error": "", "found_at": 0, "boxes": {}, "tids": {},
            "open": {}, "days": {}, "last": {}}
EVERY = 300                     # so oft liest der Job den Verlauf
STALE = 180                     # beim Öffnen der Hitliste neu lesen, wenn der Stand älter ist
LAG = 30                        # so weit hinter „jetzt“ bleiben: Home Assistant schreibt den Verlauf mit etwas Verzug
BACKFILL = 30 * 86400           # beim ersten Lauf so weit zurück fragen (es kommt, was Home Assistant noch hat)
GAP = 600                       # dieselbe Figur binnen 10 Minuten wieder auf derselben Box = dasselbe Mal
MIN = 60                        # erst ab einer Minute Laufzeit zählt es als gehört
CAP = 4 * 3600                  # länger läuft nichts am Stück – dann hing der Zustand (Home Assistant war aus)
FIND_EVERY = 3600               # so oft Boxen und Figuren neu erfragen
BOX_KEEP = 30 * 86400           # eine Box, die Home Assistant nicht mehr meldet, noch so lange mitlesen
TID = re.compile(r"^[0-9A-Fa-f]{8,32}$")
DEVICE = re.compile(r"^[0-9a-f]{8,64}$")
PERIODS = (("7", "7 Tage"), ("30", "30 Tage"), ("jahr", "Dieses Jahr"), ("alle", "Alles"))

# Boxen (mit dem Mediaplayer und den Sensoren, die eine Figur nennen) und alle Figuren mit ihrer Kennung. Welcher der
# Sensoren die Kennung als Zustand führt, zeigt erst der Verlauf (einer nennt den Namen, einer die Kennung).
HA_TEMPLATE = (
    "{% set ns = namespace(boxes=[], figs=[]) %}"
    "{% for d in integration_entities('toniebox') | map('device_id') | reject('none') | unique %}"
    "{% set m = device_attr(d, 'model') %}"
    "{% if m == 'Toniebox' %}"
    "{% set b = namespace(fig=[], player='') %}"
    "{% for e in device_entities(d) %}"
    "{% if e.startswith('media_player.') %}{% set b.player = e %}{% endif %}"
    "{% if e.startswith('sensor.') and states[e] and 'tonie_id' in states[e].attributes %}"
    "{% set b.fig = b.fig + [[e, states[e].attributes.get('icon') or '']] %}{% endif %}"
    "{% endfor %}"
    "{% set ns.boxes = ns.boxes + [{'id': d, 'name': device_attr(d, 'name_by_user') or device_attr(d, 'name'),"
    " 'player': b.player, 'figure': b.fig}] %}"
    "{% elif m in ('Content Tonie', 'Content Disc', 'Creative Tonie') %}"
    "{% set ns.figs = ns.figs + [[((device_attr(d, 'identifiers') | list | first | default(['', ''])) | list)[1], d]] %}"
    "{% endif %}{% endfor %}{{ {'boxes': ns.boxes, 'figures': ns.figs} | tojson }}"
)

_lock = threading.Lock()             # nie zweimal gleichzeitig einlesen (Job, Seite, Knopf)


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


# --- Einlesen ------------------------------------------------------------------------------------

def _found(data) -> tuple[dict, dict]:
    """Antwort der Vorlage prüfen → (Boxen, Kennung → Figur). Bei den Sensoren steht der mit dem Kennungs-Symbol vorn."""
    if not isinstance(data, dict):
        raise IntegrationError("Home Assistant: unerwartete Antwort auf die Abfrage der Tonieboxen.")
    boxes, tids = {}, {}
    for b in data.get("boxes") or []:
        if not isinstance(b, dict) or not DEVICE.match(str(b.get("id") or "")):
            continue
        cand = [(str(c[0]), str(c[1])) for c in b.get("figure") or []
                if isinstance(c, (list, tuple)) and len(c) == 2 and ENTITY_ID.match(str(c[0]))]
        cand.sort(key=lambda c: (c[1] != "mdi:identifier", not c[0].endswith("_id"), c[0]))
        player = str(b.get("player") or "")
        if cand:
            boxes[b["id"]] = {"name": re.sub(r"\s+", " ", str(b.get("name") or "")).strip()[:80] or "Toniebox",
                              "player": player if ENTITY_ID.match(player) else "", "figure": [c[0] for c in cand[:4]]}
    for row in data.get("figures") or []:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            continue
        tid, dev = str(row[0]).rpartition("_")[2].upper(), str(row[1])
        if TID.match(tid) and DEVICE.match(dev):
            tids[tid] = "ha:" + dev
    return boxes, tids


def _placements(fig_rows: list, play_rows: list, start: float, end: float, has_player: bool) -> list[list]:
    """Aus den Zustandswechseln einer Box: [Kennung, von, bis, gespielte Sekunden, steht am Ende noch drauf] je Mal, das
    eine Figur draufstand. Ohne Mediaplayer gilt die ganze Zeit auf der Box als gespielt."""
    events = sorted([(t, 0, s) for t, s in fig_rows] + [(t, 1, s) for t, s in play_rows], key=lambda e: (e[0], e[1]))
    out, cur, playing, prev = [], None, not has_player, start
    for t, kind, value in events + [(end, 2, "")]:
        if cur is not None and t > prev:
            cur[2] = t
            if playing:
                cur[3] += min(t - prev, CAP)
        prev = max(prev, t)
        if kind == 0:
            tid = value.upper() if TID.match(value) else None
            if cur is not None and tid != cur[0]:
                out.append(cur)
                cur = None
            if cur is None and tid:
                cur = [tid, t, t, 0.0, False]
        elif kind == 1:
            playing = value == "playing"
    if cur is not None:
        cur[4] = True
        out.append(cur)
    return out


def _close(p: dict, name: str, o: dict) -> None:
    """Ein Mal ist vorbei: ab MIN Sekunden zählt es – am Tag, an dem es anfing."""
    key, _, box = name.partition("|")
    if o["sec"] < MIN:
        return
    cell = p["days"].setdefault(_day(o["start"]), {}).setdefault(key, {}).setdefault(box, [0, 0])
    cell[0] += 1
    cell[1] += int(o["sec"])
    p["last"][key] = max(p["last"].get(key, 0), int(o["end"]))


def _read(now: int, timeout: int) -> dict:
    p = state()
    ha = integrations.homeassistant()
    boxes, tids, found_at = p["boxes"], p["tids"], p.get("found_at", 0)

    def find():
        nonlocal found_at
        got_boxes, got_tids = _found(ha.render(HA_TEMPLATE, timeout=timeout))
        for bid, b in got_boxes.items():
            boxes[bid] = {**b, "seen": now}
        for bid in [bid for bid, b in boxes.items() if now - b.get("seen", now) > BOX_KEEP]:
            del boxes[bid]
        tids.update(got_tids)                    # nie vergessen: nach einem Neustart meldet die Integration zeitweise weniger
        found_at = now

    if not boxes or now - found_at > FIND_EVERY:
        find()
    if not boxes:
        raise IntegrationError("Home Assistant meldet keine Toniebox – ohne sie lässt sich nicht zählen.")
    end = now - LAG
    start = p["cursor"] or end - BACKFILL
    if end <= start:
        return {"error": "", "new": 0}
    hist = ha.history([e for b in boxes.values() for e in (*b["figure"], b["player"]) if e], start, end, timeout=timeout)
    placed = []
    for bid, b in boxes.items():
        fig_rows = next((hist[e] for e in b["figure"] if any(TID.match(s) for _, s in hist.get(e, []))), [])
        # hat die Box einen Mediaplayer, zählt nur „playing“ – fehlt sein Verlauf einmal, zählt dann lieber nichts
        for pl in _placements(fig_rows, hist.get(b["player"], []), start, end, bool(b["player"])):
            placed.append((*pl, bid))
    if any(pl[0] not in tids for pl in placed) and found_at != now:
        find()                                   # eine neue Figur stand schon auf der Box, bevor sie hier bekannt war
    placed.sort(key=lambda pl: pl[1])
    since = p["since"] or int(min([rows[0][0] for rows in hist.values() if rows] or [end]))
    with storage.locked(STORE, DEFAULTS) as p:
        if p["cursor"] not in (0, start):        # inzwischen hat ein anderer Lauf weitergelesen – nichts doppelt zählen
            return {"error": "", "new": 0}
        before = sum(c[0] for figs in p["days"].values() for per in figs.values() for c in per.values())
        for o in p["open"].values():
            o["on"] = False
        for tid, t0, t1, sec, on, bid in placed:
            key = tids.get(tid)
            if not key:
                continue                         # Figur aus einem anderen Haushalt (zu Besuch)
            name = f"{key}|{bid}"
            o = p["open"].get(name)
            if o and t0 - o["end"] > GAP:
                _close(p, name, o)
                o = None
            if o is None:
                o = p["open"][name] = {"start": int(t0), "end": int(t1), "sec": 0, "on": False}
            o["end"], o["sec"], o["on"] = max(o["end"], int(t1)), round(o["sec"] + sec, 1), on
        for name, o in list(p["open"].items()):
            if not o["on"] and end - o["end"] > GAP:
                _close(p, name, o)
                del p["open"][name]
        p.update(cursor=end, since=since, at=now, tried=now, error="", boxes=boxes, tids=tids, found_at=found_at)
        return {"error": "", "new": sum(c[0] for figs in p["days"].values() for per in figs.values() for c in per.values()) - before}


def read(now: float | None = None, timeout: int = 30) -> dict:
    """Verlauf seit dem letzten Mal einlesen. Fehler landen in state()["error"]; gezählt ist dann nichts, und der nächste
    Lauf fragt denselben Zeitraum noch einmal. Liefert {"error", "new"} (neu gezählte Male)."""
    with _lock:
        try:
            return _read(int(now or time.time()), timeout)
        except IntegrationError as e:
            with storage.locked(STORE, DEFAULTS) as p:
                p["error"], p["tried"] = str(e), int(now or time.time())
            log.warning("Hitliste: %s", e)
            return {"error": str(e), "new": 0}


def read_job() -> None:
    if integrations.configured("homeassistant"):
        read()


def refresh() -> None:
    """Beim Öffnen einer Seite: einlesen, wenn der Stand älter als STALE ist (nach einem Fehler nicht bei jedem Aufruf)."""
    p = state()
    if (time.time() - max(p["at"], p["tried"]) > STALE and integrations.configured("homeassistant") and not _lock.locked()):
        try:
            read(timeout=8)                      # die Seite soll nicht lange auf Home Assistant warten
        except Exception:
            log.exception("Hitliste: Einlesen beim Öffnen fehlgeschlagen")


# --- Auswerten -----------------------------------------------------------------------------------

def since_day(period: str, today: date | None = None) -> str:
    """Erster Tag des Zeitraums als JJJJ-MM-TT („“ = alles)."""
    today = today or date.today()
    if period == "jahr":
        return f"{today.year}-01-01"
    return (today - timedelta(days=int(period) - 1)).isoformat() if period in ("7", "30") else ""


def totals(p: dict, first_day: str = "", box: str = "") -> dict[str, list[int]]:
    """Je Figur [wie oft, Sekunden] ab ``first_day``, auf Wunsch nur eine Box. Was gerade läuft, zählt schon mit."""
    out: dict[str, list[int]] = {}

    def add(key, n, sec):
        c = out.setdefault(key, [0, 0])
        c[0] += n
        c[1] += int(sec)
    for day, figs in p["days"].items():
        if day >= first_day:
            for key, per_box in figs.items():
                for bid, (n, sec) in per_box.items():
                    if not box or bid == box:
                        add(key, n, sec)
    for name, o in p["open"].items():
        key, _, bid = name.partition("|")
        if o["sec"] >= MIN and (not box or bid == box) and _day(o["start"]) >= first_day:
            add(key, 1, o["sec"])
    return out


def last_heard(p: dict) -> dict[str, int]:
    """Je Figur, wann sie zuletzt lief (auch, was noch nicht abgeschlossen ist)."""
    out = dict(p["last"])
    for name, o in p["open"].items():
        key = name.partition("|")[0]
        if o["sec"] >= MIN:
            out[key] = max(out.get(key, 0), o["end"])
    return out


def box_label(name: str) -> str:
    """„Antons rote Toniebox“ → „Antons rote Box“ (kürzer für Knöpfe)."""
    return re.sub(r"(?i)toniebox", "Box", name).strip() or "Box"


def box_labels(p: dict) -> dict[str, str]:
    """Kurze Namen aller Boxen. Fangen alle gleich an („Antons rote Box“, „Antons meeresgrüne Box“), fällt der
    gemeinsame Anfang weg („Rote Box“, „Meeresgrüne Box“) – er unterscheidet nichts."""
    words = {bid: box_label(str(b.get("name") or "")).split() for bid, b in p["boxes"].items()}
    cut = 0
    if len(words) > 1:
        while all(len(w) > cut + 1 for w in words.values()) and len({w[cut].lower() for w in words.values()}) == 1:
            cut += 1
    out = {}
    for bid, w in words.items():
        short = " ".join(w[cut:])
        out[bid] = short[:1].upper() + short[1:]
    return out


def box_list(p: dict) -> list[tuple[str, str]]:
    """Boxen, für die etwas gezählt ist: [(ID, Name)] nach Name."""
    used = {bid for figs in p["days"].values() for per in figs.values() for bid in per}
    used |= {name.partition("|")[2] for name in p["open"]}
    return sorted(((bid, label) for bid, label in box_labels(p).items() if bid in used), key=lambda x: x[1].lower())


def live(p: dict) -> dict[str, str]:
    """Was steht gerade auf einer Box? Figur → Name der Box (Stand: letztes Einlesen)."""
    out, labels = {}, box_labels(p)
    for name, o in p["open"].items():
        key, _, bid = name.partition("|")
        if o.get("on"):
            out[key] = labels.get(bid, "")
    return out


def duration(sec: float) -> str:
    """„45 Min“, „5 Std 20 Min“, ab zehn Stunden nur noch Stunden."""
    m = int(round(sec / 60))
    if m < 1:
        return "unter 1 Min"
    if m < 60:
        return f"{m} Min"
    h, m = divmod(m, 60)
    return f"{h} Std" if h >= 10 or not m else f"{h} Std {m} Min"


def when(ts: float, now: float | None = None) -> str:
    """„heute“, „gestern“, „vor 5 Tagen“, sonst das Datum."""
    if not ts:
        return ""
    then, today = date.fromtimestamp(ts), date.fromtimestamp(now or time.time())
    days = (today - then).days
    if days <= 0:
        return "heute"
    if days == 1:
        return "gestern"
    if days < 14:
        return f"vor {days} Tagen"
    return f"am {then.day}.{then.month}." + (f"{then.year}" if then.year != today.year else "")
