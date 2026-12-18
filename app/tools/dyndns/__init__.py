"""DynDNS-Tool: Subdomains bei IONOS anlegen, als DynDNS bündeln und die
Update-URL automatisch in die FRITZ!Box eintragen."""

from __future__ import annotations

import re
import urllib.parse
from datetime import datetime

from flask import (Blueprint, flash, jsonify, redirect, render_template,
                   request, url_for)

from ... import integrations, storage
from ...integrations import IntegrationError
from .. import Tool

bp = Blueprint("dyndns", __name__)

STORE = "dyndns"
DEFAULTS = {"description": "Home-Server (admin-dashboard)", "domains": [], "applied_domains": [],
            "fritz_auto": True, "fritz_ipv6": False}
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?!-)([a-z0-9-]{1,63}(?<!-)\.)+[a-z]{2,63}$")


# --------------------------------------------------------------------------- #
# Logik (auch vom Tool „Dienste“ genutzt)
# --------------------------------------------------------------------------- #

def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def save(s: dict) -> None:
    storage.save(STORE, s)


def sort_domains(domains) -> list[str]:
    return sorted(set(domains), key=lambda d: (d.split(".")[-2:], d))


def normalize(raw: str) -> str | None:
    d = raw.strip().lower().rstrip(".")
    if d.startswith(("http://", "https://")):
        d = urllib.parse.urlparse(d).hostname or ""
    return d if DOMAIN_RE.match(d) else None


def expand(raw: str, zone: str) -> str:
    """'cloud' + Zone 'example.de' -> 'cloud.example.de'. Mit Punkt = voller Name."""
    raw = raw.strip().lower().rstrip(".")
    return f"{raw}.{zone}" if zone and raw and "." not in raw else raw


def pending(s: dict) -> tuple[list[str], list[str]]:
    cur, applied = set(s["domains"]), set(s.get("applied_domains", []))
    return sorted(cur - applied), sorted(applied - cur)


def zones(s: dict | None = None) -> list[str]:
    s = s or state()
    if not s.get("zones") and integrations.configured("ionos"):
        try:
            s["zones"] = sorted(z["name"] for z in integrations.ionos().zones())
            save(s)
        except IntegrationError:
            pass
    return s.get("zones", [])


def apply(s: dict) -> bool:
    """Komplette Liste an IONOS senden. Flash-Meldungen statt Exceptions."""
    if not s["domains"]:
        flash("Die Domain-Liste ist leer – nichts an IONOS gesendet.", "warn")
        return False
    try:
        client = integrations.ionos()
        res = client.create_dyndns(s["domains"], s["description"])
    except IntegrationError as e:
        s["last_error"] = str(e)
        save(s)
        flash(f"IONOS hat die Konfiguration abgelehnt: {e}", "error")
        return False

    # Die abgelöste Konfiguration bleibt bei IONOS, bis der Router die neue URL hat: Würde sie sofort gelöscht und
    # das Eintragen in der FRITZ!Box scheitert, meldete der Router seine IP an eine URL, die es nicht mehr gibt.
    olds = [b for b in s.get("old_bulks") or [] if b != res.get("bulkId")]
    if s.get("bulk_id") and s["bulk_id"] != res.get("bulkId") and s["bulk_id"] not in olds:
        olds.append(s["bulk_id"])
    s.update(bulk_id=res.get("bulkId"), update_url=res.get("updateUrl"),
             applied_domains=list(s["domains"]), old_bulks=olds,
             applied_at=datetime.now().isoformat(timespec="seconds"), last_error=None)
    save(s)

    if integrations.configured("fritzbox") and s.get("fritz_auto"):
        flash(f"{len(s['domains'])} Domain(s) bei IONOS angewendet.", "ok")
        push_fritz(s)                   # räumt die alten Konfigurationen ab, sobald die FRITZ!Box die neue URL hat
    else:
        if not integrations.configured("fritzbox"):
            # ohne Zugang zum Router weiß das Dashboard nicht, wann er umgestellt ist: die eben abgelöste URL gilt
            # weiter, ältere werden gelöscht
            drop_old(s, keep=1)
        flash(f"{len(s['domains'])} Domain(s) bei IONOS angewendet. "
              "Neue Update-URL im Router eintragen!", "ok")
    return True


def drop_old(s: dict, keep: int = 0) -> None:
    """Abgelöste DynDNS-Konfigurationen bei IONOS löschen (nur eine URL soll aktiv sein); die ``keep`` jüngsten bleiben.
    Was sich nicht löschen lässt, bleibt gemerkt und wird beim nächsten Mal wieder versucht."""
    olds = list(s.get("old_bulks") or [])
    gone, kept = (olds[:-keep], olds[-keep:]) if keep else (olds, [])
    if not gone:
        return
    failed = []
    try:
        client = integrations.ionos()
        for b in gone:
            try:
                client.delete_dyndns(b)
            except IntegrationError as e:
                if getattr(e, "status", 0) != 404:
                    failed.append(b)
                    flash(f"Alte DynDNS-Konfiguration konnte nicht gelöscht werden: {e}", "warn")
    except IntegrationError:
        failed = gone
    s["old_bulks"] = failed + kept
    save(s)


def ensure_records(s: dict, domains: list[str]) -> tuple[list[str], list[str]]:
    """Legt für Domains ohne A/AAAA-Record einen A-Record an → (angelegt, fehlgeschlagen).

    Die IP ist vorläufig; danach ruft das Dashboard die Update-URL auf und
    IONOS setzt die echte öffentliche IP."""
    client = integrations.ionos()
    zone_list = client.zones()
    s["zones"] = sorted(z["name"] for z in zone_list)
    records: dict[str, dict] = {}
    for z in zone_list:
        for r in client.records(z["id"]):
            if r.get("type") in ("A", "AAAA"):
                records.setdefault(r["name"].lower(), {"A": [], "AAAA": []})[r["type"]].append(r["content"])

    known = [ip for d in s["domains"] for ip in records.get(d, {}).get("A", [])]
    guess = max(set(known), key=known.count) if known else "127.0.0.1"

    created, failed = [], []
    for d in domains:
        if d in records:
            continue
        zone = max((z for z in zone_list if d == z["name"] or d.endswith("." + z["name"])),
                   key=lambda z: len(z["name"]), default=None)
        if not zone:
            flash(f"{d}: gehört zu keiner Domain in deinem IONOS-Account.", "error")
            failed.append(d)
            continue
        try:
            client.create_a_record(zone["id"], d, guess)
            created.append(d)
        except IntegrationError as e:
            flash(f"{d}: DNS-Record konnte nicht angelegt werden ({e}). "
                  "Gibt es schon einen CNAME mit diesem Namen?", "error")
            failed.append(d)
    return created, failed


def add_domains(domains: list[str]) -> list[str]:
    """Kompletter Ablauf: Record anlegen → DynDNS → FRITZ!Box → IP melden.
    Gibt die Domains zurück, die danach in DynDNS sind."""
    s = state()
    new = [d for d in domains if d not in s["domains"]]
    if not new:
        return [d for d in domains if d in s["domains"]]
    try:
        created, failed = ensure_records(s, new)
    except IntegrationError as e:
        flash(f"DNS-Records konnten nicht geprüft werden: {e}", "error")
        return [d for d in domains if d in s["domains"]]
    new = [d for d in new if d not in failed]
    if created:
        flash("Neu bei IONOS angelegt: " + ", ".join(created), "ok")
    if new:
        s["domains"] = sort_domains(s["domains"] + new)
        save(s)
        flash("Zu DynDNS hinzugefügt: " + ", ".join(new), "ok")
        if apply(s) and created:
            update_ip_now(s)
    else:
        save(s)
    return [d for d in domains if d in s["domains"]]


def update_ip_now(s: dict) -> None:
    try:
        integrations.ionos().trigger_update(s["update_url"])
        flash("Aktuelle öffentliche IP an IONOS gemeldet – neue Subdomains zeigen "
              "in wenigen Minuten auf deinen Router.", "ok")
    except IntegrationError as e:
        flash(f"IP konnte nicht sofort gemeldet werden ({e}). Das erledigt die "
              "FRITZ!Box beim nächsten Update.", "warn")


# --- FRITZ!Box ---------------------------------------------------------------

def ipv6_url(url: str) -> str:
    return url + ("&" if "?" in url else "?") + "ipv4=<ipaddr>&ipv6=<ip6addr>"


def fritz_target(s: dict) -> tuple[str, str]:
    url = s["update_url"]
    return (ipv6_url(url), "ddns_together") if s.get("fritz_ipv6") else (url, "ddns_v4")


def push_fritz(s: dict) -> bool:
    if not s.get("update_url"):
        flash("Noch keine Update-URL vorhanden – erst bei IONOS anwenden.", "warn")
        return False
    url, mode = fritz_target(s)
    try:
        info = integrations.fritzbox().set_update_url(url, s["domains"], mode)
    except IntegrationError as e:
        s["fritz_last_error"] = str(e)
        save(s)
        flash(f"{e} – URL bitte manuell im Router eintragen.", "error")
        return False
    if info.get("NewUpdateURL") != url:
        s["fritz_last_error"] = "FRITZ!Box hat die URL nicht übernommen."
        save(s)
        flash("Die FRITZ!Box hat die neue URL nicht übernommen – bitte manuell prüfen.", "error")
        return False
    s["fritz_last_push"] = datetime.now().isoformat(timespec="seconds")
    s["fritz_last_error"] = None
    save(s)
    drop_old(s)                         # der Router hat die neue URL – die alten braucht niemand mehr
    status = info.get("NewStatusIPv4", "")
    if status == "updated":
        flash("FRITZ!Box aktualisiert und Update bei IONOS erfolgreich. ✓", "ok")
    else:
        flash(f"Neue URL in der FRITZ!Box eingetragen, ihr Update-Status ist aber „{status or 'unbekannt'}“. "
              "In ein paar Sekunden neu laden.", "warn")
    return True


def summary() -> str | tuple[str, str]:
    s = state()
    if not integrations.configured("ionos"):
        return "Noch nicht eingerichtet"
    add, rem = pending(s)
    txt = f"{len(s['domains'])} Domain(s)"
    if add or rem:
        return txt + " · Änderungen nicht angewendet", "warn"
    if s.get("applied_at"):
        txt += f" · angewendet {fmt_dt(s['applied_at'])}"
    return txt


def fmt_dt(iso: str | None) -> str:
    if not iso:
        return "–"
    try:
        return datetime.fromisoformat(str(iso)).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(iso)


bp.add_app_template_filter(fmt_dt, "fmt_dt")


# --------------------------------------------------------------------------- #
# Routen
# --------------------------------------------------------------------------- #

@bp.route("/")
def index():
    s = state()
    add, rem = pending(s)
    url = s.get("update_url")
    return render_template("dyndns/index.html", s=s, pending_add=add, pending_remove=rem,
                           zones_list=zones(s),
                           url=url, url6=ipv6_url(url) if url else None,
                           ionos_ok=integrations.configured("ionos"),
                           fritz_ok=integrations.configured("fritzbox"))


@bp.route("/options", methods=["POST"])
def options():
    s = state()
    f = request.form
    if f.get("description", "").strip():
        s["description"] = f["description"].strip()[:100]
    s["fritz_auto"] = f.get("fritz_auto") == "1"
    old_v6, s["fritz_ipv6"] = s.get("fritz_ipv6"), f.get("fritz_ipv6") == "1"
    save(s)
    flash("Gespeichert.", "ok")
    if old_v6 != s["fritz_ipv6"] and integrations.configured("fritzbox") and s.get("update_url"):
        push_fritz(s)
    return redirect(url_for(".index"))


@bp.route("/add", methods=["POST"])
def add():
    s = state()
    zone = request.form.get("zone", "").strip().lower()
    wanted, invalid = [], []
    for raw in re.split(r"[\s,;]+", request.form.get("domains", "")):
        if not raw:
            continue
        d = normalize(expand(raw, zone))
        if not d:
            invalid.append(raw)
        elif d not in wanted:
            wanted.append(d)
    if invalid:
        flash("Ungültig und ignoriert: " + ", ".join(invalid), "error")
    if wanted and all(d in s["domains"] for d in wanted):
        flash("Nichts Neues – alle Domains sind schon in der Liste.", "warn")
    elif wanted:
        add_domains(wanted)
    return redirect(url_for(".index"))


@bp.route("/update-ip", methods=["POST"])
def update_ip():
    s = state()
    if s.get("update_url"):
        update_ip_now(s)
    return redirect(url_for(".index"))


@bp.route("/remove", methods=["POST"])
def remove():
    s = state()
    d = request.form.get("domain", "")
    if d in s["domains"]:
        s["domains"].remove(d)
        save(s)
        flash(f"Entfernt: {d} (der DNS-Record selbst bleibt bei IONOS bestehen)", "ok")
        apply(s)
    return redirect(url_for(".index"))


@bp.route("/apply", methods=["POST"])
def apply_now():
    apply(state())
    return redirect(url_for(".index"))


@bp.route("/import", methods=["GET", "POST"])
def import_records():
    s = state()
    if request.method == "POST":
        picked = [d for d in (normalize(x) for x in request.form.getlist("domain")) if d]
        new = [d for d in picked if d not in s["domains"]]
        if not new:
            flash("Keine Domains ausgewählt.", "warn")
            return redirect(url_for(".import_records"))
        s["domains"] = sort_domains(s["domains"] + new)
        save(s)
        flash("Übernommen: " + ", ".join(new), "ok")
        apply(s)
        return redirect(url_for(".index"))
    try:
        records = integrations.ionos().address_records()
    except IntegrationError as e:
        flash(f"Records konnten nicht geladen werden: {e}", "error")
        return redirect(url_for(".index"))
    rows = [(name, recs, name in s["domains"]) for name, recs in sorted(
        records.items(), key=lambda kv: (kv[0].split(".")[-2:], kv[0]))]
    return render_template("dyndns/import.html", rows=rows)


@bp.route("/records.json")
def records_json():
    s = state()
    try:
        records = integrations.ionos().address_records()
    except IntegrationError as e:
        return jsonify(error=str(e)), 502
    return jsonify({d: records.get(d, {"A": [], "AAAA": []}) for d in s["domains"]})


@bp.route("/reset", methods=["POST"])
def reset():
    s = state()
    try:
        integrations.ionos().delete_all_dyndns()
    except IntegrationError as e:
        flash(f"Löschen fehlgeschlagen: {e}", "error")
        return redirect(url_for(".index"))
    for k in ("bulk_id", "update_url", "applied_at", "old_bulks"):
        s.pop(k, None)
    s["applied_domains"] = []
    save(s)
    flash("Alle DynDNS-Konfigurationen bei IONOS gelöscht. Deine Liste ist erhalten – "
          "mit „Bei IONOS anwenden“ neu anlegen.", "ok")
    return redirect(url_for(".index"))


@bp.route("/fritzbox/push", methods=["POST"])
def fritz_push():
    push_fritz(state())
    return redirect(url_for(".index"))


@bp.route("/fritzbox/status.json")
def fritz_status():
    s = state()
    if not integrations.configured("fritzbox"):
        return jsonify(configured=False)
    try:
        info = integrations.fritzbox().ddns_info()
    except IntegrationError as e:
        return jsonify(configured=True, error=str(e)), 502
    expected = fritz_target(s)[0] if s.get("update_url") else None
    return jsonify(configured=True, enabled=info.get("NewEnabled") == "1",
                   current=bool(expected) and info.get("NewUpdateURL") == expected,
                   domain=info.get("NewDomain", ""), status_v4=info.get("NewStatusIPv4", ""),
                   status_v6=info.get("NewStatusIPv6", ""), mode=info.get("NewMode", ""))


TOOL = Tool(
    slug="dyndns", name="DynDNS", icon="🌐", blueprint=bp, endpoint="dyndns.index", summary=summary,
    description="Subdomains bei IONOS anlegen, auf den Router zeigen lassen und die FRITZ!Box aktualisieren.",
    about="Macht dein Zuhause unter eigenen Namen erreichbar: legt Subdomains bei IONOS an und sorgt dafür, dass sie immer auf "
          "deinen Anschluss zeigen, auch wenn sich die Internet-Adresse ändert. Die Update-Adresse trägt das Dashboard selbst in "
          "die FRITZ!Box ein. Nur sinnvoll mit einer Domain bei IONOS.",
    needs=["ionos", "fritzbox"],
)
