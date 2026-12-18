"""Einkaufen: eine gemeinsame Einkaufsliste aus Bring!, Cookidoo & Co. fürs Handy. Mehrere Leute haken gleichzeitig
und live ab; die Kachel „Einkaufsliste“ auf der Familien-Seite zeigt dieselbe Liste.

Datenquelle ist Home Assistant: jede Liste ist dort eine To-do-Entität (todo.*). Welche Listen zählen, wählt der Admin
unter /einkauf/settings. Gespeichert wird in einkauf.json (immer über storage.locked) mit einer Versionsnummer, die bei
jeder sichtbaren Änderung steigt – die Handys fragen alle paar Sekunden nur diese Nummer ab.

- Einträge: je Liste und uid ein Eintrag {e, uid, name, desc, status, first, done_at, who, t, tmp?, gone?, sent?}.
  Zeilen entstehen daraus beim Anzeigen (merge.rows): gleicher Name = eine Zeile, die sich ihre Quellen merkt.
- Abhaken wirkt sofort und landet in einer Warteschlange, die an alle Quellen zurückschreibt (mit Wiederholung).
- Verschwindet ein Eintrag in der Quelle, gilt er als erledigt. Hinzufügen geht in die gewählte Liste (Bring!).
- Abgleich im Hintergrund: alle 30 s, solange jemand hinschaut (Abfrage in den letzten 2 min), sonst alle 5 min.
- Auf Wunsch fasst eine KI (Claude über Home Assistant) weiter zusammen und sortiert nach Abteilungen (ki.py).
- Läden: je Laden eine eigene Reihenfolge der Abteilungen, am Handy angelegt; welcher Laden gilt, wählt jedes Handy selbst.
- „Einkauf fertig“ blendet das Abgehakte aus und merkt sich den Einkauf (wer, wo, wie viel) – rückgängig machbar.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for

from ... import auth, integrations, storage
from ...integrations import IntegrationError
from ...integrations.homeassistant_api import ENTITY_ID, TODO_CREATE, TODO_DESCRIBE, HomeAssistantError
from .. import Tool
from . import ki, merge

bp = Blueprint("einkauf", __name__)
log = logging.getLogger("einkauf")
STORE = "einkauf"
DEFAULTS = {"sources": [], "add_to": "", "labels": {}, "features": {}, "entries": {}, "queue": [], "version": 0, "sig": "",
            "sync": {"at": 0, "ok": 0, "err": ""}, "cleared": 0, "cids": [], "migrated": False, "ki": {"entity": ""}, "cats": {},
            "stores": [], "trips": []}
DONE = "completed"
DONE_KEEP = 12 * 3600          # so lange bleiben Abgehakte sichtbar (ein Einkauf), danach nur noch in der Quelle
FAST, SLOW, ACTIVE = 30, 300, 120
MAX_SOURCES = 6
QUEUE_GIVE_UP = 24 * 3600      # so lange wird ein Rückschreiben wiederholt
MAX_STORES = 8
TRIPS_KEEP = 30                # so viele Einkäufe bleiben gemerkt
STORE_ID = re.compile(r"^[a-z0-9]{4,16}$")
ACTIONS = ("toggle", "add", "hide", "finish", "unfinish", "store", "store_del", "diag")
_diag_seen: set[str] = set()   # Maße der iPhone-Web-App: jede Variante einmal ins Log
_work_lock = threading.Lock()  # Rückschreiben und Abgleich nacheinander, nie gleichzeitig
_seen = [0.0]                  # wann zuletzt jemand hingeschaut hat (Einkaufsseite oder Familien-Kachel)
_cache: dict = {}              # letzte Ansicht, damit die Abfrage alle paar Sekunden nicht jedes Mal die Datei liest
_cache_lock = threading.Lock()


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def configured(s: dict | None = None) -> bool:
    return integrations.configured("homeassistant") and bool((s or state())["sources"])


def seen() -> None:
    _seen[0] = time.time()


def _label(s: dict, entity: str) -> str:
    return s["labels"].get(entity) or entity.removeprefix("todo.").replace("_", " ").capitalize()


# --- Ansicht und Versionsnummer -------------------------------------------------------

def _visible(e: dict, now: float, cleared: float) -> bool:
    if e["status"] != DONE:
        return not e.get("gone")
    d = e.get("done_at", 0)
    return bool(d) and d > cleared and now - d < DONE_KEEP


def base_rows(s: dict, now: float | None = None) -> list[dict]:
    """Zeilen nach der festen Regel (gleicher Name, Synonyme) – das, was die KI zu sehen bekommt."""
    now = now or time.time()
    return merge.rows(s["entries"], lambda e: _visible(e, now, s["cleared"]), s["add_to"])


def rows(s: dict, now: float | None = None) -> list[dict]:
    """Zeilen, wie sie die Seite zeigt: feste Regel, darüber das KI-Ergebnis (falls eingeschaltet)."""
    return ki.apply(s, base_rows(s, now), s["add_to"])


def _hint(s: dict) -> str:
    """Kurzer Hinweis, wenn etwas klemmt (Rückschreiben hängt, Quelle nicht erreichbar)."""
    stuck = [op for op in s["queue"] if op.get("n")]
    if stuck:
        n = len(stuck)
        return f"Home Assistant gerade nicht erreichbar – {n} {'Änderung wird' if n == 1 else 'Änderungen werden'} nachgeschickt."
    if s["sync"].get("err"):
        ok = s["sync"].get("ok")
        return "Liste gerade nicht erreichbar" + (f" – Stand von {time.strftime('%H:%M', time.localtime(ok))}." if ok else ".")
    return ""


def view(s: dict, now: float | None = None) -> dict:
    """Was die Seite zeigt. Ändert sich das (ohne „v“), steigt die Versionsnummer."""
    now = now or time.time()
    out = []
    for r in rows(s, now):
        extra = [_label(s, e) for e in r["lists"] if e != s["add_to"]]
        amount = r.get("ai_qty") or r["qty"]
        qty = f"{r['ai_qty']} · aus {r['qty']}" if r.get("ai_qty") and r["qty"] else amount
        out.append({"id": r["id"], "name": r["name"], "qty": qty, "amount": amount, "done": r["done"], "who": r["who"],
                    "src": extra, "cat": r.get("cat", ""), "da": r.get("da", False)})
    return {"v": s["version"], "rows": out, "open": sum(1 for r in out if not r["done"]), "hint": _hint(s),
            "pending": len(s["queue"]), "can_add": bool(s["add_to"]), "ready": configured(s),
            "sorted": ki.enabled(s), "stores": [{k: x[k] for k in ("id", "name", "order")} for x in s["stores"]]}


def _sig(v: dict) -> str:
    return hashlib.sha1(json.dumps({k: x for k, x in v.items() if k != "v"}, sort_keys=True).encode()).hexdigest()[:16]


@contextmanager
def _edit():
    """Lesen – ändern – schreiben am Stück; steigt die Version, sehen es alle Handys bei der nächsten Abfrage."""
    with storage.locked(STORE, DEFAULTS) as s:
        yield s
        v = view(s)
        sig = _sig(v)
        if sig != s.get("sig"):
            s["version"] += 1
            s["sig"] = sig
        v["v"] = s["version"]
        with _cache_lock:
            _cache["view"] = v


def current() -> dict:
    with _cache_lock:
        v = _cache.get("view")
    if v is None:
        v = view(state())
        with _cache_lock:
            _cache.setdefault("view", v)
    return v


def reset_cache() -> None:
    with _cache_lock:
        _cache.clear()


# --- Ändern: abhaken, hinzufügen ------------------------------------------------------

def _enqueue(s: dict, op: dict, now: float) -> None:
    """Rückschreiben vormerken. Ein neuer Wunsch für denselben Eintrag ersetzt den alten (der letzte zählt)."""
    s["queue"] = [o for o in s["queue"] if o["k"] != op["k"]]
    s["queue"].append({**op, "id": uuid.uuid4().hex[:8], "n": 0, "next": 0, "since": now, "err": ""})


def _set(s: dict, k: str, status: str, who: str, now: float) -> None:
    e = s["entries"][k]
    e.update(status=status, t=now, done_at=now if status == DONE else 0, who=who if status == DONE else "")
    if not e.get("tmp"):                 # noch nicht angelegt: das Anlegen nimmt den Wunsch mit (siehe _merge)
        _enqueue(s, {"k": k, "status": status}, now)


def _add(s: dict, name: str, desc: str, now: float) -> None:
    """Neuer Eintrag in der Ziel-Liste. Steht er dort schon offen, passiert nichts; steht er dort erledigt
    (z. B. im Bring!-Verlauf), wird er wieder geöffnet statt doppelt angelegt."""
    target = s["add_to"]
    if not target or not name:
        return
    key = merge.norm(name)
    same = [(k, e) for k, e in s["entries"].items() if e["e"] == target and not e.get("gone") and merge.norm(e["name"]) == key]
    if any(e["status"] != DONE for _, e in same):
        return
    if same:
        k, e = same[0]
        if desc:
            e["desc"] = desc
        e["first"] = now
        _set(s, k, "needs_action", "", now)
        if desc:                         # neue Menge mit zurückschreiben
            s["queue"][-1]["desc"] = desc
        return
    k = f"{target}|tmp-{uuid.uuid4().hex[:10]}"
    s["entries"][k] = {"e": target, "uid": "", "name": name[:200], "desc": desc[:200], "status": "needs_action",
                       "first": now, "done_at": 0, "who": "", "t": now, "tmp": True}
    _enqueue(s, {"k": k, "add": True}, now)


def _cid_seen(s: dict, cid: str) -> bool:
    """Schickt ein Handy nach einem Funkloch dieselbe Aktion noch einmal, zählt sie nur einmal."""
    if not cid:
        return False
    if cid in s["cids"]:
        return True
    s["cids"] = (s["cids"] + [cid])[-200:]
    return False


def store_order(order) -> list[str]:
    """Reihenfolge der Abteilungen eines Ladens: nur bekannte, jede einmal; was fehlt, kommt in der üblichen Reihenfolge dahinter."""
    mine = [c for c in dict.fromkeys(order if isinstance(order, list) else []) if c in ki.CATS]
    return mine + [c for c in ki.CATS if c not in mine]


def store_input(data: dict) -> dict | None:
    """Laden vom Handy prüfen. Die Kennung legt das Handy an (geht so auch ohne Netz)."""
    sid = str(data.get("id") or "")
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:30]
    if not STORE_ID.match(sid) or not name:
        return None
    return {"id": sid, "name": name, "order": store_order(data.get("order"))}


def apply(act: str, data: dict, now: float | None = None) -> bool:
    """Eine Aktion vom Handy oder Tablet. Gibt zurück, ob etwas zurückgeschrieben werden muss."""
    now = now or time.time()
    who = str(data.get("who") or "").strip()[:30]
    cid = str(data.get("cid") or "")[:40]
    with _edit() as s:
        if _cid_seen(s, cid):
            return False
        if act == "toggle":
            row = next((r for r in rows(s, now) if r["id"] == data.get("id")), None)
            if row is None:
                return False
            want = data.get("done") in (True, "1", "true", 1)
            if want:
                for k in row["keys"]:
                    if s["entries"][k]["status"] != DONE:
                        _set(s, k, DONE, who, now)
            else:
                present = [k for k in row["keys"] if not s["entries"][k].get("gone")]
                for k in present:
                    if s["entries"][k]["status"] == DONE:
                        _set(s, k, "needs_action", "", now)
                if not present:          # in der Quelle verschwunden: wieder auf die Liste setzen
                    e0 = s["entries"][row["keys"][0]]
                    _add(s, e0["name"], e0.get("desc", ""), now)
        elif act == "add":
            for part in merge.split_parts(str(data.get("text") or ""))[:20]:
                name, desc = merge.split_input(part[:200])
                _add(s, name, desc, now)
        elif act in ("hide", "finish"):
            if act == "finish":
                rs = rows(s, now)
                bought = sum(1 for r in rs if r["done"])
                if bought:
                    store_name = next((x["name"] for x in s["stores"] if x["id"] == data.get("store")), "")
                    trip = {"id": cid or uuid.uuid4().hex[:10], "at": now, "who": who, "store": store_name, "bought": bought,
                            "left": len(rs) - bought, "prev": s["cleared"]}
                    s["trips"] = (s["trips"] + [trip])[-TRIPS_KEEP:]
            s["cleared"] = now
        elif act == "unfinish":                  # „Rückgängig“ direkt nach „Einkauf fertig“
            trip = next((t for t in s["trips"] if t["id"] == str(data.get("trip") or "")), None)
            if trip:
                s["trips"].remove(trip)
                if s["cleared"] == trip["at"]:
                    s["cleared"] = trip["prev"]
        elif act == "store":
            store = store_input(data)
            old = next((x for x in s["stores"] if store and x["id"] == store["id"]), None)
            if old:
                old.update(store)
            elif store and len(s["stores"]) < MAX_STORES:
                s["stores"].append(store)
        elif act == "store_del":
            s["stores"] = [x for x in s["stores"] if x["id"] != data.get("id")]
        return any(o["next"] <= now for o in s["queue"])


# --- Rückschreiben und Abgleich -------------------------------------------------------

def flush(now: float | None = None) -> bool:
    """Fällige Änderungen nach Home Assistant schreiben. Gibt zurück, ob etwas angelegt wurde (dann gleich abgleichen)."""
    now = now or time.time()
    s = state()
    ops = [op for op in s["queue"] if op["next"] <= now]
    if not ops:
        return False
    try:
        ha = integrations.homeassistant()
    except IntegrationError:
        return False
    added = False
    for op in ops:
        e = s["entries"].get(op["k"])
        result, err = "ok", ""
        try:
            if e is None or e["e"] not in s["sources"]:
                result = "drop"
            elif op.get("add"):
                ha.todo_add(e["e"], e["name"], e.get("desc", ""), describe=bool(s["features"].get(e["e"], TODO_DESCRIBE) & TODO_DESCRIBE))
            else:
                ha.todo_set_status(e["e"], e["uid"], op["status"], op.get("desc"))
        except HomeAssistantError as ex:
            result, err = ("rejected" if ex.status == 400 else "retry"), str(ex)
        except IntegrationError as ex:
            result, err = "retry", str(ex)
        with _edit() as s2:
            mine = next((o for o in s2["queue"] if o["id"] == op["id"]), None)
            if mine is None:             # inzwischen ersetzt (erneut angetippt) – der neue Wunsch kommt beim nächsten Lauf
                continue
            e2 = s2["entries"].get(op["k"])
            if result == "retry" and now - mine["since"] < QUEUE_GIVE_UP:
                mine["n"] += 1
                mine["next"] = now + min(300, 5 * 2 ** min(mine["n"], 6))
                mine["err"] = err[:200]
                break                    # Home Assistant nicht erreichbar: den Rest nicht auch noch ins Timeout schicken
            s2["queue"].remove(mine)
            if result == "ok" and op.get("add") and e2:
                e2["sent"] = now
                added = True
            elif result in ("rejected", "retry"):
                log.warning("Einkauf: %s für %s aufgegeben: %s", "Anlegen" if op.get("add") else "Abhaken", op["k"], err)
                if e2 and op.get("add"):
                    s2["entries"].pop(op["k"], None)
                elif e2:                 # gibt es in der Quelle nicht mehr
                    e2["gone"] = True
                    if op.get("status") != DONE:
                        _add(s2, e2["name"], e2.get("desc", ""), now)
    return added


def fetch(now: float | None = None) -> None:
    """Alle Quellen lesen und mit dem Stand im Tool zusammenführen."""
    now = now or time.time()
    s = state()
    try:
        ha = integrations.homeassistant()
    except IntegrationError as e:
        with _edit() as s2:
            s2["sync"] = {**s2["sync"], "at": now, "err": str(e)}
        return
    started = time.time()
    got, errors = {}, []
    for ent in s["sources"]:
        try:
            got[ent] = ha.todo_items(ent)
        except IntegrationError as e:
            errors.append(f"{_label(s, ent)}: {e}")
    with _edit() as s2:
        _merge(s2, got, started, now)
        s2["sync"] = {"at": now, "ok": now if not errors else s2["sync"].get("ok", 0), "err": errors[0] if errors else ""}


def _merge(s: dict, got: dict[str, list[dict]], started: float, now: float) -> None:
    pending = {op["k"] for op in s["queue"]}
    entries = s["entries"]
    for ent, items in got.items():
        if ent not in s["sources"]:
            continue
        seen_keys = set()
        for it in items:
            k = f"{ent}|{it['uid']}"
            seen_keys.add(k)
            e = entries.get(k)
            if e is None:
                e = {"e": ent, "uid": it["uid"], "name": it["summary"], "desc": it["description"], "status": it["status"],
                     "first": now if it["status"] != DONE else 0, "done_at": 0, "who": "", "t": 0}
                tmp = next((tk for tk, te in entries.items() if te.get("tmp") and te["e"] == ent and tk not in pending
                            and merge.norm(te["name"]) == merge.norm(it["summary"])), None)
                entries[k] = e
                if tmp:                  # das im Tool Angelegte ist jetzt in der Liste angekommen
                    te = entries.pop(tmp)
                    e["first"] = te["first"]
                    if te["status"] == DONE and it["status"] != DONE:     # schon abgehakt, bevor es ankam
                        _set(s, k, DONE, te.get("who", ""), now)
                        e["done_at"] = te["done_at"]
                # neu und schon erledigt (z. B. Bring!-Verlauf): bleibt verborgen (done_at = 0)
                continue
            e["name"], e["desc"] = it["summary"], it["description"]
            e.pop("gone", None)
            if k in pending or e.get("t", 0) > started:
                continue                 # eigener Wunsch noch unterwegs bzw. während des Lesens geändert
            if it["status"] != e["status"]:
                e["status"] = it["status"]
                e["done_at"] = now if it["status"] == DONE else 0
                e["who"] = ""
                if it["status"] != DONE:
                    e["first"] = now     # wieder auf die Liste gesetzt: steht unten bei den neuen
        for k, e in list(entries.items()):
            if e["e"] != ent or k in seen_keys:
                continue
            if e.get("tmp"):
                if k not in pending and e.get("sent") and e["sent"] < started:
                    entries.pop(k)       # angelegt, aber nicht (mehr) in der Liste – z. B. gleich wieder gelöscht
                continue
            if not e.get("gone") and k not in pending:
                e["gone"] = True         # in der Quelle verschwunden: gilt als erledigt
                if e["status"] != DONE:
                    e.update(status=DONE, done_at=now, who="")
    for k, e in list(entries.items()):  # aufräumen: abgewählte Listen, verschwundene und lange erledigte Einträge
        if e["e"] not in s["sources"]:
            entries.pop(k)
        elif e.get("gone") and k not in pending and (not e.get("done_at") or now - e["done_at"] > DONE_KEEP):
            entries.pop(k)
    s["queue"] = [op for op in s["queue"] if op["k"] in entries]


def migrate(now: float | None = None) -> int:
    """Einmalig: die alte Einkaufsliste der Familien-Seite (family.json → shopping) in die Ziel-Liste übernehmen."""
    s = state()
    if s["migrated"] or not s["add_to"]:
        return 0
    now = now or time.time()
    old = [it for it in storage.load("family").get("shopping", []) if not it.get("done") and str(it.get("text", "")).strip()]
    with _edit() as s2:
        if s2["migrated"]:
            return 0
        for it in old:
            name, desc = merge.split_input(str(it["text"])[:200])
            _add(s2, name, desc, now)
        s2["migrated"] = True
    with storage.locked("family") as f:
        f["shopping"] = []
    if old:
        log.info("Einkauf: %d Einträge der alten Einkaufsliste übernommen", len(old))
    return len(old)


def work(fetch_too: bool = True) -> None:
    """Ein Durchgang: zurückschreiben, Altliste übernehmen, abgleichen. Nie zwei gleichzeitig."""
    with _work_lock:
        if not configured():
            return
        migrate()
        added = flush()
        if fetch_too or added:
            fetch()
            flush()                      # was der Abgleich nachgeschoben hat (z. B. vor dem Ankommen abgehakt)


_threads: list[threading.Thread] = []
_kick = {"waiting": False}
_kick_lock = threading.Lock()


def kick(fetch_too: bool = False) -> None:
    """Im Hintergrund zurückschreiben (die Seite wartet nicht auf Home Assistant). Wartet schon ein Durchgang,
    nimmt der die neue Änderung mit."""
    with _kick_lock:
        if _kick["waiting"] and not fetch_too:
            return
        _kick["waiting"] = True

    def run():
        with _kick_lock:
            _kick["waiting"] = False
        try:
            work(fetch_too)
        except Exception:  # noqa: BLE001 – Hintergrund darf die Seite nicht stören
            log.exception("Einkauf: Abgleich fehlgeschlagen")
    t = threading.Thread(target=run, name="einkauf:kick", daemon=True)
    _threads[:] = [x for x in _threads if x.is_alive()] + [t]
    t.start()


def join(timeout: float = 15) -> None:
    """Auf laufende Hintergrund-Durchgänge warten (Tests)."""
    for t in list(_threads):
        t.join(timeout)


def job() -> None:
    """Alle 10 s geprüft: abgleichen, wenn es fällig ist – 30 s, solange jemand hinschaut, sonst 5 min."""
    if not configured():
        return
    s = state()
    now = time.time()
    every = FAST if now - _seen[0] < ACTIVE else SLOW
    due = now - s["sync"].get("at", 0) >= every - 3
    if due or any(op["next"] <= now for op in s["queue"]) or (not s["migrated"] and s["add_to"]):
        work(fetch_too=due)
    elif _sig(view(s, now)) != s.get("sig"):
        with _edit():
            pass                         # Abgehakte sind abgelaufen: Version neu bestimmen, die Handys räumen auf
    ki_step()


def ki_step(force: bool = False) -> str:
    """KI fragen, wenn sich die offenen Zeilen geändert haben (im Hintergrund, nie in einer Anfrage der Seite)."""
    return ki.step(_edit, state, base_rows, _label, force=force)


# --- Für die Familien-Seite -----------------------------------------------------------

def family_items() -> list[dict]:
    """Die Liste im Format der Familien-Kachel (Menge als kleiner Zusatz)."""
    return [{"id": r["id"], "text": r["name"], "done": r["done"], "who": r["amount"]} for r in current()["rows"]]


def family_action(form) -> list[dict]:
    act = form.get("act")
    if act == "clear":
        act = "hide"
    data = {"id": form.get("id"), "done": form.get("done") == "1", "text": form.get("text", ""), "cid": ""}
    if act in ("toggle", "add", "hide") and configured() and apply(act, data):
        kick()
    return family_items()


# --- Seiten ---------------------------------------------------------------------------

def look() -> dict:
    """Aussehen wie die Familien-Seiten (ruhig/bunt, hell/dunkel) – eingestellt unter Familie → Einrichten."""
    from ..family import MODES, THEME_COLORS, THEMES
    f = storage.load("family")
    theme = f.get("theme") if f.get("theme") in THEMES else "ruhig"
    return {"theme": theme, "mode": f.get("mode") if f.get("mode") in MODES else "auto", "colors": THEME_COLORS[theme]}


@bp.route("/")
def index():
    seen()
    s = state()
    if configured(s) and time.time() - s["sync"].get("at", 0) > FAST:
        kick(fetch_too=True)             # länger niemand da gewesen: gleich frisch holen, die Seite fragt in 2 s nach
    return render_template("einkauf/index.html", view=current(), look=look(), shop=auth.shop_request(), cats=ki.CATS,
                           max_stores=MAX_STORES)


@bp.route("/live.json")
def live():
    """Alle 2–3 s vom Handy: nur die Versionsnummer, die ganze Liste nur bei einer Änderung."""
    seen()
    v = current()
    if request.args.get("v") == str(v["v"]):
        resp = jsonify({"v": v["v"]})
    else:
        resp = jsonify(v)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.route("/action", methods=["POST"])
def action():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form.to_dict()
    act = data.get("act")
    if act not in ACTIONS:
        abort(400, "Unbekannte Aktion.")
    if act == "diag":
        _diag(data)
        return "", 204
    if not configured():
        abort(409, "Einkaufsliste ist noch nicht eingerichtet.")
    if act == "store":
        store = store_input(data)
        if store is None:
            abort(400, "Laden braucht einen Namen.")
        stores = state()["stores"]
        if len(stores) >= MAX_STORES and store["id"] not in {x["id"] for x in stores}:
            abort(400, f"Höchstens {MAX_STORES} Läden.")
    if apply(act, data):
        kick()
    seen()
    return jsonify(current())


def _diag(data: dict) -> None:
    """Maße der Seite als Home-Bildschirm-App (Safe Area, Höhe, Lücke unten) – nur Zahlen und iOS-/Safari-Version."""
    vals = {k: data[k] for k in ("top", "bottom", "top2", "bottom2", "lvh", "gap", "sw", "sh", "iw", "ih", "vv")
            if isinstance(data.get(k), (int, float)) and not isinstance(data.get(k), bool)}
    ua = str(data.get("ua") or "")
    for key, pat in (("ios", r"OS (\d+(?:_\d+)*) like"), ("safari", r"Version/(\d+(?:\.\d+)*)")):
        m = re.search(pat, ua)
        vals[key] = m.group(1).replace("_", ".") if m else ""
    sig = json.dumps(vals, sort_keys=True)
    if sig in _diag_seen or len(_diag_seen) >= 50:
        return
    _diag_seen.add(sig)
    log.info("Einkauf/Layout der Web-App: %s", sig)


# --- Einrichtung (nur Admin) ----------------------------------------------------------

@bp.route("/settings")
def settings():
    s = state()
    lists, error = [], None
    if integrations.configured("homeassistant"):
        try:
            lists = integrations.homeassistant().todo_lists()
        except IntegrationError as e:
            error = str(e)
    known = {x["id"] for x in lists}
    lists += [{"id": e, "name": _label(s, e), "open": "", "features": 0, "missing": True} for e in s["sources"] if e not in known]
    ai = []
    if lists and not error:
        try:
            ai = integrations.homeassistant().ai_tasks()
        except IntegrationError:
            pass
    if s["ki"].get("entity") and s["ki"]["entity"] not in {a["id"] for a in ai}:
        ai.append({"id": s["ki"]["entity"], "name": s["ki"]["entity"] + " (nicht gefunden)"})
    return render_template("einkauf/settings.html", s=s, lists=lists, error=error, ha_ok=integrations.configured("homeassistant"),
                           labels={e: _label(s, e) for e in s["sources"]}, create=TODO_CREATE, view=current(),
                           queue=s["queue"], max_sources=MAX_SOURCES, shop_port=_shop_port(), ai=ai, ki_cfg=s["ki"], cats=ki.CATS,
                           trips=s["trips"][::-1][:10])


@bp.route("/settings", methods=["POST"])
def save_settings():
    f = request.form
    if f.get("act") == "sync":
        join()
        work(fetch_too=True)
        s = state()
        flash(s["sync"].get("err") or _hint(s) or "Abgeglichen.", "error" if s["sync"].get("err") or s["queue"] else "ok")
        return redirect(url_for(".settings"))
    try:
        lists = {x["id"]: x for x in integrations.homeassistant().todo_lists()}
        ai = {a["id"] for a in integrations.homeassistant().ai_tasks()}
    except IntegrationError as e:
        flash(f"Home Assistant: {e}", "error")
        return redirect(url_for(".settings"))
    # nur Listen, die es in Home Assistant gibt – keine beliebigen Kennungen aus dem Formular
    sources = [e for e in dict.fromkeys(f.getlist("source")) if e in lists and ENTITY_ID.match(e)][:MAX_SOURCES]
    add_to = f.get("add_to", "")
    if add_to not in sources or not lists[add_to]["features"] & TODO_CREATE:
        add_to = next((e for e in sources if lists[e]["features"] & TODO_CREATE), "")
    with _edit() as s:
        s["sources"], s["add_to"] = sources, add_to
        s["features"] = {e: lists[e]["features"] for e in sources}
        want = f.get("ki_entity", "")
        if want != s["ki"].get("entity"):    # andere KI oder aus: altes Ergebnis gilt nicht mehr
            s["ki"] = {"entity": want if want in ai else ""}
        s["labels"] = {e: re.sub(r"\s+", " ", f.get(f"label_{e}", "")).strip()[:30] for e in sources if f.get(f"label_{e}", "").strip()}
        _merge(s, {}, time.time(), time.time())          # Einträge abgewählter Listen fallen weg
    kick(fetch_too=True)
    flash("Gespeichert." + ("" if add_to or not sources else " Keine der Listen kann Einträge anlegen – Hinzufügen ist aus."), "ok")
    return redirect(url_for(".settings"))


def _shop_port() -> int:
    import os
    try:
        return int(os.environ.get("DASHBOARD_SHOP_PORT", "8081"))
    except ValueError:
        return 0


def summary() -> str:
    s = state()
    if not integrations.configured("homeassistant"):
        return "Braucht Home Assistant (→ Einstellungen)"
    if not s["sources"]:
        return "Noch keine Liste ausgewählt"
    v = current()
    return f"{v['open']} offen" + (f" · {v['hint']}" if v["hint"] else "")


TOOL = Tool(
    slug="einkauf", name="Einkaufen", icon="🛒", blueprint=bp, endpoint="einkauf.index", summary=summary,
    description="Gemeinsame Einkaufsliste aus Bring! und Cookidoo fürs Handy – live abhaken, auch von unterwegs.",
    jobs=[("abgleich", 10, job)],
    about="Eine gemeinsame Einkaufsliste fürs Handy: mehrere Leute haken gleichzeitig ab und sehen es sofort, auch im Funkloch "
          "geht nichts verloren. Die Liste kommt aus Bring! und Cookidoo; gleiche Artikel werden zusammengefasst. Auf Wunsch "
          "sortiert eine KI nach Abteilungen in der Reihenfolge deines Ladens.",
    needs=["homeassistant"],
    more=("einkauf.settings", "Einkaufen → Einrichten: Listen wählen, KI, Läden"),
    note="In Home Assistant muss die Integration „Bring!“ (und wer mag „Cookidoo“) eingerichtet sein.",
)
