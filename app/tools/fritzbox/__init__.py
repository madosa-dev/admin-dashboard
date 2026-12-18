"""FRITZ!Box-Werkzeuge: Übersicht, Geräte mit Wake-on-LAN und Weboberflächen, Portfreigaben und WLAN
(inkl. Gäste-WLAN an/aus und QR-Code zum Verbinden)."""

from __future__ import annotations

import ipaddress
import re
import threading

import segno
from flask import Blueprint, flash, redirect, render_template, request, url_for
from markupsafe import Markup

from ... import integrations
from ...integrations import IntegrationError
from .. import Tool
from . import webscan

bp = Blueprint("fritzbox", __name__)
MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")


def _safe(fn, default):
    try:
        return fn(), None
    except IntegrationError as e:
        return default, str(e)


def wifi_qr(ssid: str, password: str) -> Markup:
    esc = lambda s: re.sub(r'([\\;,:"])', r"\\\1", s)  # noqa: E731
    data = f"WIFI:T:WPA;S:{esc(ssid)};P:{esc(password)};;"
    return Markup(segno.make(data, error="m").svg_inline(scale=6, border=2, dark="#111", light="#fff"))


def summary() -> str | tuple[str, str]:
    if not integrations.configured("fritzbox"):
        return "Noch nicht eingerichtet"
    try:
        hosts = integrations.fritzbox().hosts()
    except IntegrationError as e:
        return str(e), "err"
    s = webscan.state()
    online = [h for h in hosts if h.get("Active") == "1" or webscan.seen_online(s, h)]
    web = sum(1 for h in online if webscan.services_for(s, h))
    return f"{len(online)} Geräte online" + (f" · {web} mit Weboberfläche" if web else "")


def npm_ports() -> dict[str, set[int]]:
    """Ports, auf die der Proxy Manager weiterleitet, je IP – damit auch Dienste auf eigenen Ports gefunden werden."""
    if not integrations.configured("npm"):
        return {}
    try:
        proxies = integrations.npm().proxy_hosts()
    except IntegrationError:
        return {}
    out: dict[str, set[int]] = {}
    for p in proxies:
        try:
            ip, port = str(ipaddress.IPv4Address(p.get("forward_host") or "")), int(p.get("forward_port") or 0)
        except (ValueError, TypeError):
            continue                                      # Hostnamen statt IP lassen wir aus
        out.setdefault(ip, set()).add(port)
    return out


def scan_job() -> None:
    if integrations.configured("fritzbox"):
        webscan.scan(integrations.fritzbox().hosts(), npm_ports())


def full_job() -> None:
    """Vollscan der Server, danach gleich die schnelle Suche, damit neue Links sofort erscheinen."""
    if integrations.configured("fritzbox"):
        webscan.full_scan(integrations.fritzbox().hosts())
        webscan.scan(integrations.fritzbox().hosts(), npm_ports())


@bp.route("/")
def index():
    if not integrations.configured("fritzbox"):
        return render_template("not_configured.html", what="fritzbox", title="FRITZ!Box")
    try:
        fb = integrations.fritzbox()
    except IntegrationError as e:
        flash(str(e), "error")
        return redirect(url_for("home"))
    info, e1 = _safe(fb.device_info, {})
    ext_ip, _ = _safe(fb.external_ip, "")
    ddns, _ = _safe(fb.ddns_info, {})
    hosts, e2 = _safe(fb.hosts, [])
    ports, e3 = _safe(fb.port_mappings, [])
    wlans, e4 = _safe(fb.wlans, [])
    for err in filter(None, (e1, e2, e3, e4)):
        flash(err, "error")
    web = webscan.state()
    for h in hosts:      # „online“: laut FRITZ!Box – oder hat bei der letzten Suche geantwortet (Geräte hinter Switch/Bridge)
        h["seen"] = h.get("Active") != "1" and webscan.seen_online(web, h)
        h["online"] = "1" if h.get("Active") == "1" or h["seen"] else "0"
    hosts.sort(key=lambda h: (h["online"] != "1", (h.get("HostName") or "").lower()))
    by_ip = {h.get("IPAddress"): h.get("HostName") for h in hosts}
    for p in ports:
        p["host_name"] = by_ip.get(p.get("NewInternalClient"), "")
    for h in hosts:
        h["web"] = webscan.services_for(web, h) if h["online"] == "1" else None
    return render_template("fritzbox/index.html", info=info, ext_ip=ext_ip, ddns=ddns,
                           hosts=hosts, ports=ports, wlans=wlans, web=web, full_running=webscan.full_running(),
                           web_count=sum(1 for h in hosts if h["web"]))


@bp.route("/webscan", methods=["POST"])
def webscan_now():
    try:
        found = webscan.scan(integrations.fritzbox().hosts(), npm_ports())
    except IntegrationError as e:
        flash(str(e), "error")
    else:
        n = sum(1 for x in found.values() if x["services"])
        flash(f"{len(found)} {'Gerät' if len(found) == 1 else 'Geräte'} geprüft, {n} mit Weboberfläche.", "ok")
    return redirect(url_for(".index") + "#geraete")


@bp.route("/wake", methods=["POST"])
def wake():
    mac = request.form.get("mac", "")
    if not MAC_RE.match(mac):
        flash("Ungültige MAC-Adresse.", "error")
    else:
        try:
            integrations.fritzbox().wake(mac)
            flash(f"Weckruf an {request.form.get('name') or mac} gesendet.", "ok")
        except IntegrationError as e:
            flash(str(e), "error")
    return redirect(url_for(".index") + "#geraete")


@bp.route("/fullscan", methods=["POST"])
def fullscan_now():
    if webscan.full_running():
        flash("Der Vollscan läuft schon.", "warn")
    else:
        threading.Thread(target=full_job, name="fritzbox-vollscan", daemon=True).start()
        flash("Vollscan gestartet – er läuft im Hintergrund und dauert einige Minuten. Seite später neu laden.", "ok")
    return redirect(url_for(".index") + "#geraete")


@bp.route("/wlan/<int:index>/toggle", methods=["POST"])
def wlan_toggle(index: int):
    on = request.form.get("enable") == "1"
    try:
        integrations.fritzbox().set_wlan_enabled(index, on)
        flash(f"WLAN „{request.form.get('ssid', index)}“ {'eingeschaltet' if on else 'ausgeschaltet'}.", "ok")
    except IntegrationError as e:
        flash(str(e), "error")
    return redirect(url_for(".index") + "#wlan")


@bp.route("/wlan/<int:index>/qr")
def wlan_qr(index: int):
    try:
        fb = integrations.fritzbox()
        w = next((x for x in fb.wlans() if x["index"] == str(index)), None)
        if not w:
            flash("WLAN nicht gefunden.", "error")
            return redirect(url_for(".index"))
        key = fb.wlan_key(index)
        beacon = fb.call(f"WLANConfiguration:{index}", "GetBeaconType").get("NewBeaconType", "")
    except IntegrationError as e:
        flash(str(e), "error")
        return redirect(url_for(".index"))
    if beacon == "None":  # offenes Netz
        qr = Markup(segno.make(f"WIFI:T:nopass;S:{w.get('NewSSID', '')};;").svg_inline(scale=6, border=2))
    elif key:
        qr = wifi_qr(w.get("NewSSID", ""), key)
    else:
        qr = None  # FRITZ!Box gibt das Passwort (z. B. bei ausgeschaltetem Gastzugang) nicht heraus
    return render_template("fritzbox/qr.html", w=w, key=key, qr=qr, open_net=beacon == "None")


TOOL = Tool(
    slug="fritzbox", name="FRITZ!Box", icon="📶", blueprint=bp, endpoint="fritzbox.index", summary=summary,
    description="Geräte im Netz mit Weboberfläche und Wake-on-LAN, Portfreigaben, WLAN an/aus und QR-Code fürs Gäste-WLAN.",
    jobs=[("webscan", 600, scan_job), ("vollscan", 6 * 3600, full_job)],
    about="Alle Geräte im Heimnetz mit Name, Adresse und Status – samt Links zu ihren Weboberflächen, die das Dashboard von "
          "selbst findet. Rechner aufwecken (Wake-on-LAN), Portfreigaben ansehen, WLAN und Gäste-WLAN ein- und ausschalten, QR-"
          "Code fürs WLAN zeigen.",
    needs=["fritzbox"],
    optional=["npm"],
)
