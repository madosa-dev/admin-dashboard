"""Backups & Speicher: letzte Sicherung je Container, Backup-Jobs, Speicherbelegung
und Warnungen (per Benachrichtigung, alle 6 Stunden geprüft)."""

from __future__ import annotations

import time

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import integrations, storage
from ...integrations import IntegrationError, notify
from .. import Tool

bp = Blueprint("backups", __name__)
STORE = "backups"
DEFAULTS = {"max_age_days": 7, "storage_warn_pct": 85, "notify": True,
            "last_sent": 0, "last_warnings": []}


def settings() -> dict:
    return storage.load(STORE, DEFAULTS)


def collect() -> dict:
    """Alle Daten für Seite und Warnungen in einem Durchgang."""
    px = integrations.proxmox()
    guests = {g["vmid"]: g for g in px.guests()}
    storages = px.storages()
    backups: dict[int, list[dict]] = {}
    for st in storages:
        if ("content" in st and "backup" not in st["content"]) or st.get("status") != "available":
            continue
        try:
            items = px.storage_content(st["node"], st["storage"], "backup")
        except IntegrationError:
            continue
        for b in items:
            if b.get("vmid") is not None:
                backups.setdefault(int(b["vmid"]), []).append({**b, "storage": st["storage"]})
    jobs = px.backup_jobs()
    tasks = []
    for node in {st["node"] for st in storages}:
        try:
            tasks += px.tasks(node, "vzdump", 20)
        except IntegrationError:
            pass
    tasks.sort(key=lambda t: t.get("starttime", 0), reverse=True)

    cfg = settings()
    now = time.time()
    rows = []
    for vmid, g in sorted(guests.items()):
        items = sorted(backups.get(vmid, []), key=lambda b: b.get("ctime", 0), reverse=True)
        last = items[0] if items else None
        age_days = (now - last["ctime"]) / 86400 if last else None
        in_job = any(j.get("all") or str(vmid) in str(j.get("vmid", "")).split(",") for j in jobs if j.get("enabled", 1))
        rows.append({"vmid": vmid, "name": g.get("name"), "status": g.get("status"), "last": last,
                     "age_days": age_days, "count": len(items), "total": sum(b.get("size", 0) for b in items),
                     "in_job": in_job, "old": age_days is None or age_days > cfg["max_age_days"]})
    for st in storages:
        st["pct"] = (st.get("disk", 0) / st["maxdisk"] * 100) if st.get("maxdisk") else 0
    # Proxmox zeigt Backup-Dateien nur mit Datastore.AllocateSpace – sonst ist die Liste
    # stumm leer. Gab es aber schon vzdump-Läufe, fehlt mit großer Sicherheit dieses Recht.
    hidden = not backups and bool(tasks)
    return {"rows": rows, "storages": sorted(storages, key=lambda s: s["storage"]), "jobs": jobs,
            "tasks": tasks[:15], "cfg": cfg, "backups_hidden": hidden}


def warnings(data: dict) -> list[str]:
    cfg = data["cfg"]
    out = [f"Speicher {s['storage']} ist zu {s['pct']:.0f} % voll ({s.get('disk', 0) / 1e9:.0f} von {s['maxdisk'] / 1e9:.0f} GB)"
           for s in data["storages"] if s["pct"] >= cfg["storage_warn_pct"]]
    if not any(j.get("enabled", 1) for j in data["jobs"]):
        out.append("Kein automatischer Backup-Job eingerichtet – Sicherungen entstehen nur von Hand "
                   "(Proxmox → Rechenzentrum → Backup → Hinzufügen)")
    if data.get("backups_hidden"):
        out.append("Das Dashboard darf die Backup-Dateien nicht sehen – dem API-Token fehlt die Rolle "
                   "PVEDatastoreUser auf /storage oder das Recht VM.Backup auf /vms (siehe Einstellungen → Proxmox)")
        return out + _failed(data)
    for r in data["rows"]:
        if r["status"] != "running" or not r["old"]:
            continue
        if r["last"]:
            out.append(f"{r['name']} ({r['vmid']}): letzte Sicherung vor {r['age_days']:.0f} Tagen")
        else:
            out.append(f"{r['name']} ({r['vmid']}): noch nie gesichert" + ("" if r["in_job"] else " (in keinem Backup-Job)"))
    return out + _failed(data)


def _failed(data: dict) -> list[str]:
    recent = [t for t in data["tasks"] if t.get("status") not in (None, "OK") and time.time() - t.get("starttime", 0) < 86400]
    return [f"Backup-Lauf fehlgeschlagen: {t.get('id') or 'alle'} – {t.get('status')}" for t in recent]


def check_job() -> None:
    """Alle 6 h: bei neuen Warnungen sofort, sonst höchstens 1× pro Tag erinnern."""
    if not integrations.configured("proxmox"):
        return
    w = warnings(collect())     # langsam – Einstellungen erst danach laden, damit nichts überschrieben wird
    cfg = settings()
    send = cfg["notify"] and integrations.configured("notify")
    if w and send and (w != cfg.get("notified_warnings") or time.time() - cfg["last_sent"] > 86400):
        # nur als gemeldet merken, wenn die Nachricht rausging
        if not notify.send("Backups & Speicher", "\n".join(f"• {x}" for x in w), priority="high", tags=["floppy_disk", "warning"]):
            cfg["last_sent"] = time.time()
            cfg["notified_warnings"] = w
    cfg["last_warnings"], cfg["last_check"] = w, time.time()
    storage.save(STORE, cfg)


def remember(w: list[str]) -> None:
    """Warnungen vom Seitenaufruf für die Startseite merken (ohne zu benachrichtigen)."""
    cfg = settings()
    cfg["last_warnings"], cfg["last_check"] = w, time.time()
    storage.save(STORE, cfg)


def summary() -> str | tuple[str, str]:
    if not integrations.configured("proxmox"):
        return "Noch nicht eingerichtet"
    cfg = settings()
    if not cfg.get("last_check"):
        return "Noch nicht geprüft"
    last = cfg.get("last_warnings") or []
    return (f"{len(last)} Warnung(en)", "warn") if last else ("Keine offenen Warnungen", "ok")


@bp.route("/")
def index():
    if not integrations.configured("proxmox"):
        return render_template("not_configured.html", what="proxmox", title="Backups")
    try:
        data = collect()
    except IntegrationError as e:
        flash(str(e), "error")
        return render_template("backups/index.html", data=None, warns=[])
    w = warnings(data)
    remember(w)
    return render_template("backups/index.html", data=data, warns=w)


@bp.route("/settings", methods=["POST"])
def save_settings():
    cfg = settings()
    f = request.form
    try:
        cfg["max_age_days"] = max(1, int(f.get("max_age_days", 7)))
        cfg["storage_warn_pct"] = min(99, max(50, int(f.get("storage_warn_pct", 85))))
    except ValueError:
        flash("Bitte ganze Zahlen eingeben.", "error")
        return redirect(url_for(".index"))
    cfg["notify"] = f.get("notify") == "1"
    storage.save(STORE, cfg)
    flash("Gespeichert.", "ok")
    return redirect(url_for(".index"))


TOOL = Tool(
    slug="backups", name="Backups", icon="💾", blueprint=bp, endpoint="backups.index", summary=summary,
    description="Letzte Sicherung je Container, Backup-Jobs und Speicherplatz – mit Warnung, bevor es eng wird.",
    jobs=[("check", 6 * 3600, check_job)],
    about="Zeigt je Container die letzte Sicherung, die Backup-Jobs mit ihren letzten Läufen und wie voll der Backup-Speicher "
          "ist. Du siehst sofort, was seit Tagen nicht gesichert wurde – und bekommst eine Nachricht, bevor ein Backup fehlt oder"
          " der Platz ausgeht.",
    needs=["proxmox"],
    optional=["notify"],
)
