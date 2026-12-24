"""Sicherheits-Check: Was ist von außen erreichbar und wie gut ist es geschützt?

Prüft Proxy Hosts (Admin-Oberflächen, HTTPS, Zertifikate), Portfreigaben und
Fernzugang der FRITZ!Box, Updates (FRITZ!OS, Proxmox) und Backups. Viele Funde
lassen sich per Knopf beheben. Täglich geprüft, neue kritische Funde per Nachricht.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import subprocess
import time
from datetime import datetime, timezone

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import integrations, storage
from ...integrations import IntegrationError, notify
from .. import Tool

bp = Blueprint("security", __name__)
log = logging.getLogger("security")
STORE = "security"


def own_ip() -> str:
    """Adresse dieses Containers im Heimnetz ("" = nicht zu ermitteln). Es wird kein Paket gesendet, nur die Route bestimmt."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("192.0.2.1", 9))        # TEST-NET-1: steht für „irgendwo draußen“, also die Standardroute
            return sk.getsockname()[0]
    except OSError:
        return ""


def lan() -> str:
    """Das Heimnetz, z. B. 192.168.178.0/24: DASHBOARD_LAN, sonst das Netz, in dem dieser Container hängt
    (Maske von der Netzwerkkarte, ersatzweise /24)."""
    fixed = os.environ.get("DASHBOARD_LAN", "").strip()
    if fixed:
        return fixed
    ip = own_ip()
    if not ip:
        return "192.168.178.0/24"               # Vorgabe der FRITZ!Box
    prefix = 24
    try:
        out = subprocess.run(["ip", "-o", "-4", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
        m = re.search(rf"inet {re.escape(ip)}/(\d+)", out)
        if m and 16 <= int(m.group(1)) <= 30:   # nichts Größeres als ein /16 freigeben, falls die Maske seltsam ist
            prefix = int(m.group(1))
    except (OSError, subprocess.SubprocessError):
        pass
    return str(ipaddress.ip_network(f"{ip}/{prefix}", strict=False))


# Ports typischer Verwaltungsoberflächen
# (n8n/Home Assistant bewusst nicht: die brauchen öffentliche Webhooks/App-Zugriff und haben eigenen Login)
ADMIN_PORTS = {81: "Nginx Proxy Manager", 8006: "Proxmox", 9443: "Portainer", 9000: "Portainer", 10000: "Webmin"}
SEV_ORDER = {"high": 0, "medium": 1, "low": 2, "info": 3}


def _f(sev, area, title, detail="", fix=None, key=None):
    return {"sev": sev, "area": area, "title": title, "detail": detail, "fix": fix, "key": key or title}


def _days(expires: str | None) -> int | None:
    if not expires:
        return None
    try:
        dt = datetime.fromisoformat(expires.replace("Z", "+00:00").replace(" ", "T"))
        return (dt.replace(tzinfo=dt.tzinfo or timezone.utc) - datetime.now(timezone.utc)).days
    except ValueError:
        return None


def home_addresses() -> tuple[list[str], str]:
    """Adressen, die als „zu Hause“ gelten: das Heimnetz und die eigene Internet-Adresse.
    Die zweite ist nötig, weil der Router Zugriffe von zu Hause auf die öffentliche Adresse (Subdomain)
    umschreibt – beim Proxy kommen sie mit der Internet-Adresse an, nicht mit der aus dem Heimnetz.
    Gibt (Adressen, öffentliche IP oder "") zurück."""
    public = ""
    if integrations.configured("fritzbox"):
        try:
            ip = ipaddress.ip_address(integrations.fritzbox().external_ip())
            # nur eine echte öffentliche IPv4 – nie ein privates oder geteiltes Netz (100.64/10, DS-Lite) freigeben
            if ip.version == 4 and ip.is_global:
                public = str(ip)
        except (IntegrationError, ValueError):
            pass
    return [lan()] + ([public] if public else []), public


def lan_only(npm, host: dict) -> str:
    """Proxy Host auf „nur von zu Hause“ stellen; liefert den Hinweistext für die Oberfläche."""
    addresses, public = home_addresses()
    npm.update_host(host, access_list_id=npm.lan_access_list(addresses))
    name = ", ".join(host["domain_names"])
    if public:
        return (f"{name}: nur noch von zu Hause erreichbar (Heimnetz {addresses[0]} und eure Internet-Adresse {public}). "
                "Ändert sich die Internet-Adresse, führt das Dashboard die Liste automatisch nach.")
    return (f"{name}: nur noch aus dem Heimnetz ({addresses[0]}) erreichbar. Die eigene Internet-Adresse ließ sich nicht "
            "ermitteln (FRITZ!Box einrichten) – über die Subdomain kann es von zu Hause deshalb „403“ geben.")


def lan_list_job() -> None:
    """Alle 5 Minuten: Internet-Adresse in der Heimnetz-Liste nachführen (nur wenn die Liste existiert)."""
    if not integrations.configured("npm"):
        return
    addresses, public = home_addresses()
    if not public:      # ohne bekannte Adresse nichts wegnehmen
        return
    if integrations.npm().sync_lan_access_list(addresses):
        log.info("Heimnetz-Liste im Proxy Manager aktualisiert: %s", ", ".join(addresses))


def _own_ips() -> set[str]:
    """Adressen dieses Containers – um Proxy Hosts zu erkennen, die auf das Dashboard selbst zeigen."""
    ips = {"127.0.0.1", "localhost"}
    if own_ip():
        ips.add(own_ip())
    try:
        ips.add(socket.gethostname())
    except OSError:
        pass
    return ips


def _arr_admin() -> dict[tuple[str, int], str]:
    """Medien-Apps aus den Einstellungen (Tool „Arr“), die nie ohne Zugriffsliste ins Internet gehören.
    Seerr und Jellyfin fehlen bewusst: die sind für Familie und Apps von unterwegs gedacht und haben eigene Logins."""
    import urllib.parse
    c = integrations.section("arr")
    out = {}
    for app, name in (("radarr", "Radarr"), ("sonarr", "Sonarr"), ("prowlarr", "Prowlarr"),
                      ("sabnzbd", "SABnzbd"), ("qbit", "qBittorrent"), ("recyclarr", "Recyclarr")):
        u = urllib.parse.urlsplit(c.get(f"{app}_url") or "")
        if u.hostname:
            try:
                out[(u.hostname, u.port or (443 if u.scheme == "https" else 80))] = name
            except ValueError:
                pass
    return out


def check_npm(out: list, ok: list) -> None:
    if not integrations.configured("npm"):
        return
    npm = integrations.npm()
    hosts = npm.proxy_hosts()
    npm_host = integrations.section("npm")["url"].split("//")[-1].split(":")[0]
    px_host = integrations.section("proxmox").get("host")
    own = _own_ips()
    arr_admin = _arr_admin()
    try:
        shop_port = int(os.environ.get("DASHBOARD_SHOP_PORT", "8081") or 0)
    except ValueError:
        shop_port = 0
    from ..tonies import tonie_port as _tonie_port
    tonie_port = _tonie_port()
    for h in hosts:
        if not h.get("enabled"):
            continue
        name = ", ".join(h["domain_names"])
        hid = h["id"]
        fport, fhost = int(h.get("forward_port") or 0), h.get("forward_host")
        admin = ADMIN_PORTS.get(fport)
        if fhost == npm_host and fport == 81:
            admin = "Nginx Proxy Manager"
        if fhost == px_host and fport == 8006:
            admin = "Proxmox"
        admin = admin or arr_admin.get((fhost, fport))
        if fport == int(os.environ.get("DASHBOARD_PORT", "8080")) and fhost in own:
            admin = "Admin-Dashboard"
        elif fport == shop_port and fhost in own:
            admin = None                 # Einkaufs-Port: nur die Einkaufsliste, keine Admin-Oberfläche
            ok.append(f"{name}: nur die Einkaufsliste (Port {fport}), keine Admin-Seiten")
        elif fport and fport == tonie_port and fhost in own:
            admin = None                 # Tonie-Port: nur die Tonie-Liste zum Lesen, keine Admin-Oberfläche
            ok.append(f"{name}: nur die Tonie-Liste (Port {fport}), keine Admin-Seiten")
        if admin and not h.get("access_list_id"):
            out.append(_f("high", "Proxy Manager", f"{admin}-Oberfläche öffentlich erreichbar: {name}",
                          f"Leitet auf {fhost}:{fport} weiter, ohne Zugriffsliste. Jeder im Internet sieht den Login.",
                          ("lan_only", hid, "Nur Heimnetz erlauben"), f"admin:{hid}"))
        elif admin:
            ok.append(f"{name}: {admin} durch Zugriffsliste geschützt")
        cert = h.get("certificate") or {}
        if not h.get("certificate_id"):
            out.append(_f("medium", "Proxy Manager", f"Kein HTTPS: {name}",
                          "Daten und Passwörter gehen unverschlüsselt durchs Internet.",
                          ("cert", hid, "Zertifikat anfordern"), f"nocert:{hid}"))
        elif not h.get("ssl_forced"):
            out.append(_f("medium", "Proxy Manager", f"HTTPS nicht erzwungen: {name}",
                          "Zertifikat ist da, aber http:// funktioniert weiterhin unverschlüsselt.",
                          ("force_ssl", hid, "HTTPS erzwingen"), f"ssl:{hid}"))
        d = _days(cert.get("expires_on"))
        if d is not None and d < 14:
            out.append(_f("high" if d < 7 else "medium", "Proxy Manager", f"Zertifikat läuft in {d} Tagen ab: {name}",
                          "Der Proxy Manager verlängert normalerweise 30 Tage vorher automatisch – "
                          "wenn nicht, klemmt die Erneuerung (Port 80 erreichbar? DNS korrekt?).", None, f"exp:{hid}"))
        if not h.get("block_exploits"):
            out.append(_f("low", "Proxy Manager", f"Exploit-Schutz aus: {name}",
                          "Die Option „Block Common Exploits“ filtert typische Angriffsmuster.",
                          ("block_exploits", hid, "Einschalten"), f"exploit:{hid}"))
    if hosts:
        ok.append(f"{len(hosts)} Proxy Hosts geprüft")


def check_fritzbox(out: list, ok: list) -> None:
    if not integrations.configured("fritzbox"):
        return
    fb = integrations.fritzbox()
    npm_host = integrations.section("npm")["url"].split("//")[-1].split(":")[0] if integrations.configured("npm") else None
    own = _own_ips()
    try:
        for p in fb.port_mappings():
            if p.get("NewEnabled") != "1":
                continue
            port, target = p.get("NewExternalPort"), p.get("NewInternalClient")
            desc = f"Port {port}/{p.get('NewProtocol')} → {target}:{p.get('NewInternalPort')}"
            if target in own:
                out.append(_f("high", "FRITZ!Box", f"Das Admin-Dashboard ist aus dem Internet erreichbar ({desc})",
                              "Bitte die Freigabe in der FRITZ!Box sofort löschen.", None, f"pf:{port}"))
            elif target == npm_host and port in ("80", "443"):
                ok.append(f"{desc} (Proxy Manager – so gewollt)")
            else:
                out.append(_f("medium", "FRITZ!Box", f"Direkte Portfreigabe: {desc}",
                              f"„{p.get('NewPortMappingDescription') or 'ohne Name'}“ umgeht den Proxy Manager (kein HTTPS, "
                              "keine Zugriffsliste). Besser über eine Subdomain im Proxy Manager veröffentlichen und die "
                              "Freigabe in der FRITZ!Box löschen.", None, f"pf:{port}"))
    except IntegrationError as e:
        out.append(_f("info", "FRITZ!Box", "Portfreigaben nicht prüfbar", str(e)))
    try:
        ui = fb.call("UserInterface:1", "GetInfo")
        if ui.get("NewUpgradeAvailable") == "1":
            out.append(_f("medium", "FRITZ!Box", f"FRITZ!OS-Update verfügbar: {ui.get('NewX_AVM-DE_Version') or 'neue Version'}",
                          "Updates schließen Sicherheitslücken. In der FRITZ!Box: System → Update.", None, "fritzos"))
        else:
            ok.append("FRITZ!OS ist aktuell")
    except IntegrationError:
        pass
    try:
        ra = fb.call("X_AVM-DE_RemoteAccess:1", "GetInfo")
        if ra.get("NewEnabled") == "1":
            out.append(_f("low", "FRITZ!Box", f"Fernzugriff auf die FRITZ!Box ist an (Port {ra.get('NewPort')})",
                          "Die Oberfläche der FRITZ!Box ist aus dem Internet erreichbar. Wenn du das nicht brauchst: "
                          "Internet → Freigaben → FRITZ!Box-Dienste → „Internetzugriff“ ausschalten. Für unterwegs ist VPN sicherer.",
                          None, "fritzremote"))
        else:
            ok.append("Fernzugriff auf die FRITZ!Box ist aus")
    except IntegrationError:
        pass


def check_proxmox(out: list, ok: list) -> None:
    if not integrations.configured("proxmox"):
        return
    px = integrations.proxmox()
    for n in px.nodes():
        try:
            ups = px._req("GET", f"/nodes/{n['node']}/apt/update") or []
            sec = [u for u in ups if "security" in (u.get("Origin", "") + u.get("Section", "")).lower()
                   or "-security" in str(u.get("Priority", ""))]
            if ups:
                out.append(_f("medium" if len(ups) > 20 or sec else "low", "Proxmox",
                              f"{len(ups)} Updates für Node {n['node']} verfügbar",
                              "In Proxmox: Node → Updates → Aktualisieren, danach Upgrade.", None, f"apt:{n['node']}"))
            else:
                ok.append(f"Proxmox-Node {n['node']} ist aktuell")
        except IntegrationError:
            out.append(_f("info", "Proxmox", "Proxmox-Updates nicht prüfbar",
                          "Dafür bräuchte der API-Token das Recht Sys.Modify – nicht nötig, prüfe Updates einfach ab und zu in Proxmox."))
    try:
        if not any(j.get("enabled", 1) for j in px.backup_jobs()):
            out.append(_f("medium", "Backups", "Kein automatischer Backup-Job",
                          "Ohne Backups ist ein Fehler (oder Ransomware) endgültig. Proxmox → Rechenzentrum → Backup → Hinzufügen.",
                          None, "nobackupjob"))
        else:
            ok.append("Automatischer Backup-Job ist eingerichtet")
    except IntegrationError:
        pass


def run() -> dict:
    out, ok, errors = [], [], []
    for check in (check_npm, check_fritzbox, check_proxmox):
        try:
            check(out, ok)
        except IntegrationError as e:
            errors.append(str(e))
    out.sort(key=lambda f: SEV_ORDER[f["sev"]])
    res = {"findings": out, "ok": ok, "errors": errors, "ts": int(time.time())}
    s = storage.load(STORE)
    s["last"] = res
    storage.save(STORE, s)
    return res


def job() -> None:
    """Täglich: neue kritische/mittlere Funde melden (bekannte nicht jeden Tag wiederholen)."""
    res = run()
    s = storage.load(STORE)
    known = set(s.get("notified", []))
    new = [f for f in res["findings"] if f["sev"] in ("high", "medium") and f["key"] not in known]
    sent = True
    if new and integrations.configured("notify"):
        sent = not notify.send("Sicherheits-Check", "\n".join(f"{'🔴' if f['sev'] == 'high' else '🟠'} {f['title']}" for f in new),
                               priority="high" if any(f["sev"] == "high" for f in new) else "default", tags=["shield"])
    # neue Funde nur als gemeldet merken, wenn die Nachricht rausging
    s["notified"] = [f["key"] for f in res["findings"] if f["sev"] in ("high", "medium") and (sent or f["key"] in known)]
    storage.save(STORE, s)


def summary() -> str | tuple[str, str]:
    last = storage.load(STORE).get("last")
    if not last:
        return "Noch nicht geprüft"
    high = sum(1 for f in last["findings"] if f["sev"] == "high")
    med = sum(1 for f in last["findings"] if f["sev"] == "medium")
    if not high and not med:
        return "Keine wichtigen Funde", "ok"
    return (" · ".join(x for x in (f"{high} kritisch" if high else "", f"{med} mittel" if med else "") if x),
            "err" if high else "warn")


@bp.route("/")
def index():
    res = run()
    return render_template("security/index.html", res=res)


@bp.route("/fix", methods=["POST"])
def fix():
    action, hid = request.form.get("action"), request.form.get("host", "")
    if not hid.isdigit():
        return redirect(url_for(".index"))
    hid = int(hid)
    try:
        npm = integrations.npm()
        host = npm.get_proxy_host(hid)
        name = ", ".join(host["domain_names"])
        if action == "lan_only":
            flash(lan_only(npm, host), "ok")
        elif action == "force_ssl":
            npm.update_host(host, ssl_forced=True)
            flash(f"{name}: HTTPS wird jetzt erzwungen.", "ok")
        elif action == "block_exploits":
            npm.update_host(host, block_exploits=True)
            flash(f"{name}: Exploit-Schutz eingeschaltet.", "ok")
        elif action == "cert":
            cert = npm.ensure_certificate(host["domain_names"])
            npm.attach_certificate(host, cert["id"])
            flash(f"{name}: Zertifikat ausgestellt, HTTPS erzwungen. 🔒", "ok")
    except IntegrationError as e:
        flash(str(e), "error")
    return redirect(url_for(".index"))


TOOL = Tool(
    slug="security", name="Sicherheit", icon="🛡️", blueprint=bp, endpoint="security.index", summary=summary,
    description="Prüft, was von außen erreichbar ist: offene Admin-Oberflächen, HTTPS, Portfreigaben, Updates, Backups.",
    jobs=[("check", 24 * 3600, job), ("lan-list", 300, lan_list_job)],
    about="Täglicher Blick von außen: Welche Verwaltungsoberflächen sind aus dem Internet erreichbar, wo fehlt HTTPS, welche "
          "Ports sind im Router direkt freigegeben, stehen Updates für Router oder Proxmox aus, läuft ein Backup-Job? Vieles "
          "lässt sich per Knopf beheben, etwa „Nur Heimnetz erlauben“.",
    optional=["npm", "fritzbox", "proxmox", "notify"],
)
