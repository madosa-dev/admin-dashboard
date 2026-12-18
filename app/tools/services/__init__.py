"""Dienste: Subdomain → Container in einem Schritt (DNS, DynDNS, Proxy Host, SSL)
und Übersicht aller Proxy Hosts im Nginx Proxy Manager."""

from __future__ import annotations

from datetime import datetime, timezone

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import integrations
from ...integrations import IntegrationError
from .. import Tool
from ..dyndns import add_domains, expand, normalize, zones
from ..dyndns import apply as dyndns_apply, save as dyndns_save, state as dyndns_state

bp = Blueprint("services", __name__)


def _guests() -> list[dict]:
    if not integrations.configured("proxmox"):
        return []
    try:
        from ..proxmox import guest_list
        return [g for g in guest_list() if g.get("ip")]
    except IntegrationError:
        return []


def _days_left(expires: str | None) -> int | None:
    if not expires:
        return None
    try:
        dt = datetime.fromisoformat(expires.replace("Z", "+00:00").replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (dt - datetime.now(timezone.utc)).days
    except ValueError:
        return None


def _request_cert(npm, host: dict) -> bool:
    try:
        cert = npm.ensure_certificate(host["domain_names"])     # vorhandenes Zertifikat wiederverwenden
        npm.attach_certificate(host, cert["id"])
        flash(f"SSL-Zertifikat für {', '.join(host['domain_names'])} ausgestellt, HTTPS erzwungen. 🔒", "ok")
        return True
    except IntegrationError as e:
        flash(f"Zertifikat konnte (noch) nicht ausgestellt werden: {str(e).rstrip('.')}. Häufigste Ursache: Der neue DNS-Eintrag "
              "ist noch nicht überall bekannt – in 1–2 Minuten „Zertifikat anfordern“ klicken. Außerdem muss "
              "Port 80 in der FRITZ!Box auf den Proxy Manager weitergeleitet sein.", "warn")
        return False


def summary() -> str | tuple[str, str]:
    if not integrations.configured("npm"):
        return "Noch nicht eingerichtet"
    try:
        hosts = integrations.npm().proxy_hosts()
    except IntegrationError as e:
        return str(e), "err"
    soon = sum(1 for h in hosts if (d := _days_left((h.get("certificate") or {}).get("expires_on"))) is not None and d < 14)
    txt = f"{len(hosts)} Dienste"
    return (txt + f" · {soon} Zertifikat(e) laufen bald ab", "warn") if soon else txt


@bp.route("/")
def index():
    if not integrations.configured("npm"):
        return render_template("not_configured.html", what="npm", title="Dienste")
    try:
        hosts = integrations.npm().proxy_hosts()
    except IntegrationError as e:
        flash(str(e), "error")
        hosts = []
    guests = _guests()
    by_ip = {g["ip"]: g for g in guests}
    dyn = set(dyndns_state()["domains"])
    rows = []
    for h in sorted(hosts, key=lambda h: (h["domain_names"][0].split(".")[-2:], h["domain_names"][0])):
        cert = h.get("certificate") or {}
        rows.append({**h, "guest": by_ip.get(h.get("forward_host")), "days": _days_left(cert.get("expires_on")),
                     "in_dyndns": all(d in dyn for d in h["domain_names"])})
    try:
        lan_list = integrations.npm()._lan_list() if any(h.get("access_list_id") for h in hosts) else None
    except IntegrationError:
        lan_list = None
    return render_template("services/index.html", rows=rows, guests=guests, lan_list_id=(lan_list or {}).get("id"),
                           zones_list=zones(), ionos_ok=integrations.configured("ionos"))


@bp.route("/new", methods=["POST"])
def new():
    f = request.form
    domain = normalize(expand(f.get("sub", ""), f.get("zone", "")))
    host = (f.get("target") or f.get("host") or "").strip()
    try:
        port = int(f.get("port", ""))
        assert 1 <= port <= 65535
    except (ValueError, AssertionError):
        flash("Bitte einen gültigen Port angeben.", "error")
        return redirect(url_for(".index"))
    if not domain or not host:
        flash("Bitte Subdomain und Ziel angeben.", "error")
        return redirect(url_for(".index"))
    npm = integrations.npm()
    try:
        if any(domain in h["domain_names"] for h in npm.proxy_hosts()):
            flash(f"Für {domain} gibt es schon einen Proxy Host.", "error")
            return redirect(url_for(".index"))
    except IntegrationError as e:
        flash(str(e), "error")
        return redirect(url_for(".index"))

    # 1. DNS + DynDNS + FRITZ!Box
    if integrations.configured("ionos"):
        if domain not in add_domains([domain]):
            flash("Abgebrochen, weil der DNS-Teil nicht geklappt hat.", "error")
            return redirect(url_for(".index"))
    else:
        flash("IONOS ist nicht eingerichtet – DNS-Eintrag bitte selbst anlegen.", "warn")

    # 2. Proxy Host
    try:
        created = npm.create_proxy_host([domain], host, port, f.get("scheme", "http"), f.get("websockets") == "1")
        flash(f"Proxy Host {domain} → {f.get('scheme', 'http')}://{host}:{port} angelegt.", "ok")
    except IntegrationError as e:
        flash(f"Proxy Host konnte nicht angelegt werden: {e}", "error")
        return redirect(url_for(".index"))

    # 3. SSL
    if f.get("ssl") == "1":
        _request_cert(npm, created)
    return redirect(url_for(".index"))


@bp.route("/<int:host_id>/cert", methods=["POST"])
def cert(host_id: int):
    try:
        npm = integrations.npm()
        _request_cert(npm, npm.get_proxy_host(host_id))
    except IntegrationError as e:
        flash(str(e), "error")
    return redirect(url_for(".index"))


@bp.route("/<int:host_id>/toggle", methods=["POST"])
def toggle(host_id: int):
    on = request.form.get("enabled") == "1"
    try:
        integrations.npm().set_enabled(host_id, on)
        flash("Dienst aktiviert." if on else "Dienst deaktiviert.", "ok")
    except IntegrationError as e:
        flash(str(e), "error")
    return redirect(url_for(".index"))


@bp.route("/<int:host_id>/access", methods=["POST"])
def access(host_id: int):
    """Nur von zu Hause erreichbar (Zugriffsliste) oder wieder öffentlich."""
    from ..security import lan_only
    try:
        npm = integrations.npm()
        h = npm.get_proxy_host(host_id)
        if request.form.get("lan") == "1":
            flash(lan_only(npm, h), "ok")
        else:
            npm.update_host(h, access_list_id=0)
            flash(f"{', '.join(h['domain_names'])}: wieder öffentlich erreichbar.", "ok")
    except IntegrationError as e:
        flash(str(e), "error")
    return redirect(url_for(".index"))


@bp.route("/<int:host_id>/delete", methods=["POST"])
def delete(host_id: int):
    try:
        npm = integrations.npm()
        h = npm.get_proxy_host(host_id)
        npm.delete_proxy_host(host_id)
        flash(f"Proxy Host {', '.join(h['domain_names'])} gelöscht.", "ok")
    except IntegrationError as e:
        flash(str(e), "error")
        return redirect(url_for(".index"))
    if request.form.get("dyndns") == "1":
        s = dyndns_state()
        removed = [d for d in h["domain_names"] if d in s["domains"]]
        if removed:
            s["domains"] = [d for d in s["domains"] if d not in removed]
            dyndns_save(s)
            flash("Aus DynDNS entfernt: " + ", ".join(removed), "ok")
            dyndns_apply(s)
    return redirect(url_for(".index"))


TOOL = Tool(
    slug="services", name="Dienste", icon="🚀", blueprint=bp, endpoint="services.index", summary=summary,
    description="Neue Subdomain → Container in einem Schritt: DNS, DynDNS, Proxy Host und SSL-Zertifikat.",
    about="Ein neuer Dienst soll unter eigener Adresse laufen, z. B. fotos.deine-domain.de? Hier ist das ein Schritt: DNS-Eintrag, DynDNS, Weiterleitung im Proxy Manager und Let's-Encrypt-Zertifikat. Dazu die Übersicht aller Weiterleitungen mit Ablaufdatum der Zertifikate.",
    needs=["npm", "ionos"],
    optional=["proxmox", "fritzbox"],
    note="Port 80 und 443 müssen im Router auf den Nginx Proxy Manager zeigen.",
)
