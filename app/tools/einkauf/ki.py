"""KI (Claude über Home Assistant, ai_task.generate_data): fasst die offenen Zeilen weiter zusammen, als es die
feste Regel in merge.py kann („Zwiebeln 400 g“ + „Zwiebel 2“ → „ca. 6 Stück“, „Hackfleisch“ + „Hackfleisch, gemischt“),
ordnet Kategorien zu (Obst & Gemüse, Tiefkühl, Drogerie …) und markiert, was meist sowieso da ist (Salz, Wasser).

Nur Anzeige: In Bring! oder Cookidoo schreibt die KI nie. Abhaken einer zusammengefassten Zeile wirkt wie bisher auf
alle Einträge dahinter. Gefragt wird im Hintergrund, nur wenn sich die offenen Zeilen geändert haben und die Liste
DEBOUNCE Sekunden ruhig war; das Ergebnis bleibt gespeichert. Fehlt die KI oder antwortet sie Unbrauchbares, gilt die
feste Regel. Namen der Zeilen kommen nie von der KI (sonst springen sie zwischen „Möhren“ und „Karotten“).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time

from ... import integrations
from ...integrations import IntegrationError

log = logging.getLogger("einkauf.ki")
CATS = ["Obst & Gemüse", "Brot & Backwaren", "Kühlregal", "Fleisch & Fisch", "Tiefkühl", "Vorrat", "Gewürze & Backzutaten",
        "Getränke", "Süßes & Snacks", "Drogerie", "Haushalt", "Sonstiges"]
DEBOUNCE = 20        # so lange muss die Liste ruhig sein, bevor gefragt wird (Sekunden)
MIN_GAP = 60         # höchstens ein Aufruf pro Minute
ERR_GAP = 600        # nach einem Fehler erst nach 10 Minuten wieder
DAY_MAX = 200        # Sicherung gegen Kosten: höchstens so viele Aufrufe am Tag
MAX_ROWS = 120
_lock = threading.Lock()
_calm = {"sig": "", "since": 0.0}

PROMPT = (
    "Du bekommst eine Einkaufsliste aus mehreren Apps, je Zeile: id | Name | Menge | Quelle.\n"
    "1. Fasse Zeilen zu einem Posten zusammen, die dasselbe Produkt meinen (z. B. „Zwiebeln 400 g“ und „Zwiebel 2“, "
    "„Hackfleisch“ und „Hackfleisch, gemischt“). Fasse nichts zusammen, was verschiedene Produkte sind (Sahne ≠ Crème fraîche, "
    "Paprika edelsüß (Gewürz) ≠ rote Paprika, TK-Ware ≠ Dose, Schinken ≠ Schinkenwürfel). Im Zweifel getrennt lassen.\n"
    "2. Menge: Haben alle Zeilen eines Postens eine Menge, rechne sie zusammen; musst du Einheiten umrechnen, schätze in der "
    "Einheit, in der man es kauft, und schreibe „ca.“ davor (z. B. „ca. 6 Stück“). Fehlt bei einer Zeile die Menge, rechne nicht, "
    "sondern schreibe nur die bekannten Mengen mit „+“ davor (z. B. „+ 200 ml“). Ohne bekannte Menge: leer lassen.\n"
    "3. Ordne jeden Posten genau einer Kategorie zu: {cats}.\n"
    "4. \"meist_da\": true nur für das, was fast jeder Haushalt sowieso hat (Wasser, Salz, Pfeffer, Zucker, Öl).\n"
    "Jede id genau einmal verwenden. Antworte nur mit JSON, ohne Erklärung:\n"
    '{{"posten": [{{"ids": [1, 2], "menge": "…", "kategorie": "…", "meist_da": false}}]}}\n\n{lines}'
)


def enabled(s: dict) -> bool:
    return bool(s.get("ki", {}).get("entity"))


def _sig(open_rows: list[dict]) -> str:
    return hashlib.sha1(json.dumps(sorted((r["id"], r["name"], r["qty"]) for r in open_rows), ensure_ascii=False).encode()).hexdigest()[:16]


def parse(text, n: int) -> list[dict]:
    """Antwort der KI → Posten mit Zeilennummern (1 … n). Wirft ValueError, wenn sie unbrauchbar ist."""
    if isinstance(text, str):
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise ValueError("keine JSON-Antwort")
        data = json.loads(m.group(0))
    else:
        data = text
    posten = data.get("posten") if isinstance(data, dict) else None
    if not isinstance(posten, list):
        raise ValueError("„posten“ fehlt")
    seen, out = set(), []
    for p in posten:
        if not isinstance(p, dict):
            continue
        ids = [i for i in p.get("ids", []) if isinstance(i, int) and 1 <= i <= n and i not in seen]
        if not ids:
            continue
        seen.update(ids)
        cat = p.get("kategorie") if p.get("kategorie") in CATS else "Sonstiges"
        out.append({"ids": ids, "qty": str(p.get("menge") or "").strip()[:40], "cat": cat, "da": p.get("meist_da") is True})
    if len(seen) < n * 0.8:                     # zu viel vergessen: lieber gar nicht
        raise ValueError(f"nur {len(seen)} von {n} Zeilen beantwortet")
    return out


def step(edit, state, base_rows, labels, force: bool = False, now: float | None = None) -> str:
    """Im Hintergrund (Job): fragt die KI, wenn es nötig und erlaubt ist. Gibt zurück, was passiert ist (für Tests/Logs).
    ``edit``/``state`` kommen aus dem Einkaufs-Modul, ``base_rows(s)`` liefert die Zeilen nach der festen Regel,
    ``labels(s, entity)`` den Kurznamen einer Liste."""
    now = now or time.time()
    s = state()
    cfg = s.get("ki", {})
    if not cfg.get("entity"):
        return "aus"
    open_rows = [r for r in base_rows(s) if not r["done"]][:MAX_ROWS]
    sig = _sig(open_rows)
    if sig == cfg.get("sig"):
        return "aktuell"
    if _calm["sig"] != sig:
        _calm.update(sig=sig, since=now)
    if not force:
        if now - _calm["since"] < DEBOUNCE:
            return "wartet"
        if now - cfg.get("at", 0) < (ERR_GAP if cfg.get("err") else MIN_GAP):
            return "pausiert"
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    calls = cfg.get("calls", {}) if cfg.get("calls", {}).get("day") == day else {"day": day, "n": 0}
    if calls["n"] >= DAY_MAX:
        return "Tageslimit"
    if not open_rows:
        with edit() as s2:
            s2["ki"].update(sig=sig, groups=[], err="")
        return "leer"
    if not _lock.acquire(blocking=False):
        return "läuft schon"
    try:
        lines = "\n".join(f"{i} | {r['name']} | {r['qty'] or '-'} | {', '.join(labels(s, e) for e in r['lists'])}"
                          for i, r in enumerate(open_rows, 1))
        prompt = PROMPT.format(cats=", ".join(CATS), lines=lines)
        err, groups = "", []
        t0 = time.time()
        try:
            answer = integrations.homeassistant().ai_generate(cfg["entity"], "Einkaufsliste zusammenfassen", prompt)
            for p in parse(answer, len(open_rows)):
                members = [open_rows[i - 1] for i in p["ids"]]
                groups.append({"rows": [m["id"] for m in members], "seen": {m["id"]: m["qty"] for m in members},
                               "qty": p["qty"], "cat": p["cat"], "da": p["da"]})
        except (IntegrationError, ValueError) as e:
            err = str(e)[:200]
            log.warning("Einkauf/KI: %s", err)
        with edit() as s2:
            ki = s2.setdefault("ki", {})
            ki.update(at=now, calls={"day": day, "n": calls["n"] + 1}, secs=round(time.time() - t0, 1), err=err)
            if not err:
                ki.update(sig=sig, groups=groups)
                cats = s2.setdefault("cats", {})
                by_id = {r["id"]: r for r in open_rows}
                for g in groups:                 # Kategorie je Name merken: neue Einträge bekommen sie sofort
                    for rid in g["rows"]:
                        cats[by_id[rid]["key"]] = g["cat"]
                if len(cats) > 600:
                    s2["cats"] = dict(list(cats.items())[-500:])
        return "Fehler: " + err if err else f"{len(groups)} Posten"
    finally:
        _lock.release()


def apply(s: dict, base: list[dict], prefer: str) -> list[dict]:
    """KI-Ergebnis auf die Zeilen der festen Regel legen: zusammenfassen, Menge, Kategorie, „meist da“.
    Gruppen gelten nur, solange alle ihre Zeilen noch da und offen sind; die geschätzte Menge nur, solange sich die
    Mengen dahinter nicht geändert haben. Ohne KI-Ergebnis: Kategorie aus dem Gedächtnis (cats), sonst keine."""
    ki = s.get("ki", {})
    on = bool(ki.get("entity"))
    cats = s.get("cats", {}) if on else {}
    by_id = {r["id"]: r for r in base}
    used: set[str] = set()
    merged: dict[str, dict] = {}                 # erste Zeile einer Gruppe → zusammengefasste Zeile
    for g in ki.get("groups", []) if on else []:
        members = [by_id.get(i) for i in g["rows"]]
        if any(m is None or m["done"] or m["id"] in used for m in members):
            continue
        used.update(m["id"] for m in members)
        lead = next((m for m in members if prefer in m["lists"]), members[0])
        row = dict(lead)
        if len(members) > 1:
            row.update(id="g" + hashlib.sha1("|".join(sorted(g["rows"])).encode()).hexdigest()[:9],
                       keys=[k for m in members for k in m["keys"]],
                       lists=list(dict.fromkeys(e for m in members for e in m["lists"])),
                       qty=" + ".join(m["qty"] for m in members if m["qty"]), first=min(m["first"] for m in members))
        if g["qty"] and g["qty"] != row["qty"] and all(by_id[i]["qty"] == g["seen"].get(i) for i in g["rows"]):
            row["ai_qty"] = g["qty"]
        row.update(cat=g["cat"], da=g["da"])
        merged[members[0]["id"]] = row
    out = []
    for r in base:
        if r["id"] in merged:
            out.append(merged[r["id"]])
        elif r["id"] not in used:
            out.append({**r, "cat": cats.get(r["key"], ""), "da": False})
    order = {c: i for i, c in enumerate(CATS)}
    # offen: neue (noch ohne Kategorie) oben, dann nach Abteilungen, „meist da“ ans Ende; erledigte wie gehabt
    out.sort(key=lambda r: (r["done"], (r["da"], order.get(r["cat"], -1), r["first"], r["key"]) if not r["done"]
                            else (False, 0, -r["done_at"], r["key"])))
    return out
