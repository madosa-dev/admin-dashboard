"""Seite „Einstellungen“: Zugangsdaten aller Systeme an einer Stelle."""

from __future__ import annotations

from flask import Blueprint, flash, redirect, render_template, request, url_for

from . import auth, cache, integrations, tools
from .integrations import IntegrationError, notify

bp = Blueprint("settings", __name__)

# Formularfelder je Bereich: (Name, Typ)
FIELDS = {
    "ionos": [("api_key", "secret")],
    "fritzbox": [("host", "text"), ("user", "text"), ("password", "secret")],
    "proxmox": [("host", "text"), ("port", "int"), ("token_id", "text"), ("secret", "secret"), ("verify_ssl", "bool")],
    "npm": [("url", "text"), ("email", "text"), ("password", "secret")],
    "notify": [("ntfy_url", "text"), ("ntfy_topic", "text"), ("ntfy_token", "secret"), ("webhook_url", "text")],
    "immich": [("url", "text"), ("api_key", "secret")],
    "caldav": [("url", "text"), ("user", "text"), ("password", "secret")],
    "battlenet": [("region", "text"), ("client_id", "text"), ("client_secret", "secret")],
    "homeassistant": [("url", "text"), ("token", "secret"), ("verify_ssl", "bool")],
    "ebay": [("client_id", "text"), ("client_secret", "secret")],
    "bambu": [("host", "text"), ("access_code", "secret")],
    "arr": [(f"{a}_{f}", k) for a in ("radarr", "sonarr", "prowlarr", "sabnzbd", "seerr", "jellyfin", "recyclarr")
            for f, k in (("url", "text"), ("key", "secret"))]
           + [("qbit_url", "text"), ("qbit_user", "text"), ("qbit_password", "secret")],
}


# Überschriften der Bereiche (Reihenfolge = Anzeige); der Assistent zeigt dieselben Formulare (templates/settings/_forms.html)
TITLES = {"ionos": "IONOS (DNS)", "fritzbox": "FRITZ!Box", "proxmox": "Proxmox", "npm": "Nginx Proxy Manager",
          "notify": "Benachrichtigungen", "immich": "Immich (Fotos)", "caldav": "iCloud-Kalender (CalDAV)",
          "battlenet": "Battle.net (WoW Forever)", "homeassistant": "Home Assistant", "bambu": "3D-Drucker (Bambu Lab)",
          "ebay": "eBay (Buchpreise)", "arr": "Medien-Apps (Arr)"}


def _back(name: str) -> str:
    """Nach dem Speichern zurück: in den Assistenten, wenn das Formular von dort kam, sonst zum Bereich der Einstellungen."""
    nxt = auth._safe_next(request.args.get("next", ""))
    return nxt if nxt and nxt.startswith("/setup/") else url_for(".index") + f"#{name}"


def _test(name: str) -> str:
    """Verbindung prüfen – gibt eine Erfolgsmeldung zurück oder wirft IntegrationError."""
    if name == "ionos":
        zones = integrations.ionos().zones()
        return "IONOS verbunden. Domains: " + (", ".join(z["name"] for z in zones) or "keine")
    if name == "fritzbox":
        fb = integrations.fritzbox()
        info = fb.device_info()
        fb.ddns_info()  # prüft zugleich das Recht „FRITZ!Box Einstellungen“
        return f"FRITZ!Box verbunden: {info.get('NewModelName', '')} (FRITZ!OS {info.get('NewSoftwareVersion', '?')})"
    if name == "proxmox":
        px = integrations.proxmox()
        v = px.version()
        n = len(px.guests())
        return f"Proxmox {v.get('version', '?')} verbunden – {n} Container/VMs sichtbar."
    if name == "npm":
        hosts = integrations.npm().proxy_hosts()
        return f"Proxy Manager verbunden – {len(hosts)} Proxy Hosts."
    if name == "immich":
        v = integrations.immich().version()
        n = len(integrations.immich().memories())
        return f"Immich {v} verbunden – heute {n} Rückblick(e)."
    if name == "caldav":
        dav = integrations.caldav()
        cals = dav.calendars()
        names = ", ".join(c["name"] for c in cals) or "keine"
        return f"{dav.label} verbunden – {len(cals)} Kalender: {names}. Auswahl unter Familie → Einrichten."
    if name == "battlenet":
        bn = integrations.battlenet()
        rs = bn.rulesets()
        return (f"Battle.net verbunden – WoW Forever ({bn.region.upper()}): "
                + (", ".join(r["name"] for r in rs) or "keine Regelsets") + ". Anzeige unter Familie → Einrichten.")
    if name == "homeassistant":
        info = integrations.homeassistant().info()
        return (f"Home Assistant {info.get('version', '?')} verbunden ({info.get('location_name') or 'ohne Namen'}). "
                "Geräte auswählen unter Familie → Einrichten.")
    if name == "ebay":
        found = integrations.ebay().search("9783551551672", limit=3)
        return f"eBay verbunden – Probe-Suche (Harry Potter, ISBN 978-3-551-55167-2): {found['total']} Angebote. Genutzt von 📚 Bücher."
    if name == "arr":
        from .tools.arr import test_all
        return test_all()
    if name == "bambu":
        from .tools.drucker import test_ftp
        return test_ftp()
    if name == "notify":
        errs = notify.send("Admin-Dashboard", "Test-Benachrichtigung – alles funktioniert.", tags=["white_check_mark"],
                           strict=True)
        if errs:
            raise IntegrationError("; ".join(errs))
        return "Test-Benachrichtigung verschickt."
    return ""


@bp.route("/")
def index():
    cfg = integrations.config()
    status = {n: integrations.configured(n) for n in FIELDS}
    return render_template("settings/index.html", cfg=cfg, status=status, titles=TITLES,
                           tools_on=len(tools.enabled_tools()), tools_all=len(tools.TOOLS))


@bp.route("/<name>", methods=["POST"])
def save(name: str):
    if name not in FIELDS:
        return redirect(url_for(".index"))
    values = {}
    for field, kind in FIELDS[name]:
        raw = request.form.get(field, "")
        if kind == "secret":
            if raw:  # leer = unverändert
                values[field] = raw.strip()
        elif kind == "bool":
            values[field] = raw == "1"
        elif kind == "int":
            values[field] = int(raw) if raw.strip().isdigit() else integrations.DEFAULTS[name][field]
        else:
            values[field] = raw.strip()
    if name == "ionos" and values.get("api_key") and "." not in values["api_key"]:
        flash("Der IONOS-API-Key hat das Format <Präfix>.<Secret>.", "error")
        return redirect(_back(name))
    if name == "battlenet" and values.get("region") not in ("eu", "us", "kr", "tw"):
        values["region"] = "eu"
    integrations.save_section(name, values)
    if name in ("caldav", "battlenet", "immich", "homeassistant"):
        cache.clear("family:")
    if name == "arr":
        cache.clear("arr:")  # Listen und Daten der Familien-Seite mit den neuen Zugangsdaten neu laden
    if name == "bambu":
        from .tools.drucker import forget_failures
        forget_failures()    # neuer Code: 3D-Ansicht gleich wieder versuchen
    if request.form.get("action") == "forget":
        integrations.save_section(name, {f: "" for f, k in FIELDS[name] if k == "secret"})
        flash("Zugangsdaten gelöscht.", "ok")
        return redirect(_back(name))
    if integrations.configured(name):
        try:
            flash("Gespeichert. " + _test(name), "ok")
        except IntegrationError as e:
            flash(f"Gespeichert, aber der Test schlug fehl: {e}", "error")
    else:
        flash("Gespeichert.", "ok")
    if name == "ionos":
        from .tools.dyndns import save as dsave, state as dstate
        s = dstate()
        s.pop("zones", None)  # Zonenliste neu laden
        dsave(s)
    return redirect(_back(name))
