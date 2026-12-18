"""HTTPS für Proxmox: Let's-Encrypt-Zertifikat über die IONOS-DNS-API, Schritt für Schritt.

Proxmox holt und verlängert das Zertifikat selbst (ACME mit DNS-Challenge), muss dafür also nicht aus dem
Internet erreichbar sein. Das Dashboard richtet ein, was per API geht:

  1. A-Record  pve.<zone> → LAN-IP von Proxmox bei IONOS (fest, nicht DynDNS)
  2. prüfen, ob der Name im Heimnetz auflösbar ist (DNS-Rebind-Schutz der FRITZ!Box)
  3. DNS-Plugin in Proxmox mit dem IONOS-Schlüssel anlegen
  4. Domain am Node eintragen, Zertifikat bestellen, Aufgabe verfolgen
  5. Dashboard auf den Namen mit Zertifikatsprüfung umstellen

Von Hand bleiben das ACME-Konto (Proxmox erlaubt das nur root@pam selbst, keinem Token) und das Recht
Sys.Modify für den Token (nur fürs Einrichten nötig, die Verlängerung macht Proxmox allein).
"""

from __future__ import annotations

import ipaddress
import re
import socket
import time

from flask import flash, redirect, render_template, request, url_for

from ... import cache, integrations, storage
from ...integrations import IntegrationError
from ...integrations.http import request as http_request
from ..dyndns import expand, normalize, state as dyndns_state, zones
from . import IP_RE, bp

STORE = "proxmox_https"
DEFAULTS = {"fqdn": "", "ip": "", "node": "", "plugin": "ionos", "upid": "", "task_node": "", "ordered_at": 0}
PLUGIN_API = "ionos"            # acme.sh dns_ionos: IONOS_PREFIX + IONOS_SECRET (Schlüssel „präfix.secret“)
CERT_FILE = "pveproxy-ssl.pem"  # eigenes Zertifikat des Webdienstes; pve-ssl.pem ist das selbstsignierte
MAX_DOMAINS = 5                 # acmedomain0 … acmedomain4
ROLE = "DashboardZertifikat"
PLUGIN_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def save(s: dict) -> None:
    storage.save(STORE, s)


# --------------------------------------------------------------------------- #
# Bausteine (in den Tests ersetzbar)
# --------------------------------------------------------------------------- #

def resolve(name: str) -> list[str]:
    """IPv4-Adressen, wie der Container (also die FRITZ!Box) den Namen auflöst."""
    try:
        return sorted({a[4][0] for a in socket.getaddrinfo(name, None, socket.AF_INET)})
    except (OSError, UnicodeError):
        return []


def tls_error(host: str, port: int) -> str | None:
    """None, wenn Proxmox unter diesem Namen ein gültiges Zertifikat zeigt, sonst der Fehler."""
    try:
        http_request("GET", f"https://{host}:{port}/api2/json/version", timeout=8, verify_ssl=True)
        return None
    except IntegrationError as e:
        return str(e)


def _props(value: str, default_key: str) -> dict[str, str]:
    """Proxmox-Eigenschaft 'a=1,b=2' → dict; ein Wert ohne Schlüssel gehört zu ``default_key``."""
    out = {}
    for part in (value or "").split(","):
        if not part:
            continue
        k, sep, v = part.partition("=")
        out.update({k: v} if sep else {default_key: k})
    return out


def _join(props: dict[str, str]) -> str:
    return ",".join(f"{k}={v}" for k, v in props.items() if v)


def cert_info(certs: list[dict], fqdn: str = "") -> dict:
    """Was der Webdienst gerade nutzt: kind = le | custom | self, dazu Tage und Namen."""
    own = next((c for c in certs if c.get("filename") == CERT_FILE), None)
    if not own:
        return {"kind": "self", "days": None, "names": [], "covers": False}
    names = [n.lower() for n in own.get("san") or []]
    days = int((own.get("notafter") or 0) - time.time()) // 86400 if own.get("notafter") else None
    return {"kind": "le" if "let's encrypt" in (own.get("issuer") or "").lower() else "custom",
            "days": days, "names": names, "covers": bool(fqdn) and fqdn.lower() in names and (days or 0) > 0}


def node_certs() -> dict[str, dict]:
    """Zertifikat je Node für die Übersicht (10 Minuten gecacht)."""
    def load():
        px = integrations.proxmox()
        out = {}
        for n in px.nodes():
            try:
                out[n["node"]] = cert_info(px.certificates(n["node"]))
            except IntegrationError:
                pass
        return out
    try:
        return cache.cached("proxmox:certs", 600, load)
    except IntegrationError:
        return {}


def _zone_of(fqdn: str, zone_list: list[dict]) -> dict | None:
    return max((z for z in zone_list if fqdn == z["name"] or fqdn.endswith("." + z["name"])),
               key=lambda z: len(z["name"]), default=None)


def _ionos_key(raw: str) -> tuple[str, str]:
    prefix, _, secret = (raw or "").strip().partition(".")
    if not prefix or not secret:
        raise IntegrationError("Der IONOS-Schlüssel hat nicht die Form präfix.secret.")
    return prefix, secret


# --------------------------------------------------------------------------- #
# Stand aller Schritte
# --------------------------------------------------------------------------- #

def check(s: dict) -> dict:
    """Prüft jeden Schritt einzeln; ein Fehler in einem Schritt hält die anderen nicht auf."""
    px = integrations.proxmox()
    res: dict = {"nodes": [], "zones": zones(), "fqdn": s["fqdn"], "ip": s["ip"], "errors": []}
    try:
        res["nodes"] = [n["node"] for n in px.nodes()]
    except IntegrationError as e:
        res["errors"].append(str(e))
        return res
    node = s["node"] if s["node"] in res["nodes"] else (res["nodes"][0] if res["nodes"] else "")
    res["node"] = node
    fqdn, ip = s["fqdn"], s["ip"]
    if not fqdn:
        return res

    # 1. A-Record bei IONOS
    dns = {"state": "todo"}
    if not integrations.configured("ionos"):
        dns = {"state": "manual", "detail": "IONOS ist nicht eingerichtet. Den A-Record selbst anlegen."}
    else:
        try:
            a = integrations.ionos().address_records().get(fqdn, {}).get("A", [])
            if fqdn in dyndns_state()["domains"]:
                dns = {"state": "bad", "detail": "Der Name steht in DynDNS und würde auf die öffentliche IP gestellt. "
                                                 "Unter DynDNS entfernen."}
            elif a == [ip]:
                dns = {"state": "ok", "detail": f"{fqdn} → {ip}"}
            elif a:
                dns = {"state": "bad", "detail": f"Zeigt auf {', '.join(a)} statt {ip}. Bei IONOS ändern."}
            else:
                dns = {"state": "todo", "detail": f"Noch kein A-Record. Wird angelegt: {fqdn} → {ip}", "action": True}
        except IntegrationError as e:
            dns = {"state": "bad", "detail": str(e)}
    res["dns"] = dns

    # 2. Im Heimnetz auflösbar (sonst greift der DNS-Rebind-Schutz der FRITZ!Box)
    found = resolve(fqdn)
    if ip in found:
        res["lan"] = {"state": "ok", "detail": f"Löst im Heimnetz auf {ip} auf."}
    elif found:
        res["lan"] = {"state": "bad", "detail": f"Löst auf {', '.join(found)} auf. Ein alter Eintrag im Cache? "
                                                "In ein paar Minuten erneut prüfen."}
    else:
        res["lan"] = {"state": "todo" if dns["state"] in ("ok", "manual") else "wait", "rebind": dns["state"] in ("ok", "manual"),
                      "detail": "Im Heimnetz noch nicht auflösbar."}

    # 3. Recht Sys.Modify für den Token
    try:
        privs = px.privileges("/")
        res["rights"] = {"state": "ok" if "Sys.Modify" in privs else "todo"}
    except IntegrationError as e:
        res["rights"] = {"state": "bad", "detail": str(e)}
    can = res["rights"]["state"] == "ok"

    # 4. ACME-Konto (nur root@pam darf es anlegen)
    try:
        accounts = px.acme_accounts()
        res["account_name"] = "default" if "default" in accounts else (accounts[0] if accounts else "")
        res["account"] = {"state": "ok" if accounts else "todo",
                          "detail": f"Konto „{res['account_name']}“" if accounts else "Noch kein Konto."}
    except IntegrationError as e:
        res["account"], res["account_name"] = {"state": "bad", "detail": str(e)}, ""

    # 5. DNS-Plugin in Proxmox
    plugin = None
    if not can:
        res["plugin"] = {"state": "wait", "detail": "Braucht das Recht aus Schritt 3."}
    else:
        try:
            dns_plugins = [p for p in px.acme_plugins() if p.get("type") == "dns" and p.get("api") == PLUGIN_API]
            plugin = next((p for p in dns_plugins if p.get("plugin") == s["plugin"]), dns_plugins[0] if dns_plugins else None)
            res["plugin"] = ({"state": "ok", "detail": f"Plugin „{plugin['plugin']}“, Wartezeit {plugin.get('validation-delay', 30)} s"}
                             if plugin else {"state": "todo", "action": True})
        except IntegrationError as e:
            res["plugin"] = {"state": "bad", "detail": str(e)}
    res["plugin_id"] = plugin["plugin"] if plugin else s["plugin"]
    res["plugin_delay"] = int(plugin.get("validation-delay", 30)) if plugin else 60

    # 6. Domain am Node
    try:
        cfg = px.node_config(node)
        slots = {k: _props(v, "domain") for k, v in cfg.items() if k.startswith("acmedomain")}
        slot = next((k for k, v in slots.items() if v.get("domain", "").lower() == fqdn), None)
        res["acme_cfg"] = cfg.get("acme", "")
        account_set = bool(_props(cfg.get("acme", ""), "account").get("account"))
        if slot and slots[slot].get("plugin") == res["plugin_id"] and (account_set or res["account_name"] == "default"):
            res["domain"] = {"state": "ok", "detail": f"{fqdn} mit Plugin „{res['plugin_id']}“"}
        elif slot:
            res["domain"] = {"state": "todo", "detail": "Eingetragen, aber mit anderem Plugin.", "action": can}
        elif len(slots) >= MAX_DOMAINS:
            res["domain"] = {"state": "bad", "detail": f"Am Node sind schon {MAX_DOMAINS} ACME-Domains eingetragen."}
        else:
            res["domain"] = {"state": "todo" if can and plugin else "wait", "action": bool(can and plugin),
                             "detail": "" if can and plugin else "Braucht Schritt 3 und 5."}
        res["domain_slot"] = slot or next((f"acmedomain{i}" for i in range(MAX_DOMAINS) if f"acmedomain{i}" not in slots), "")
    except IntegrationError as e:
        res["domain"], res["domain_slot"] = {"state": "bad", "detail": str(e)}, ""

    # 7. Zertifikat (und die letzte Bestellung)
    try:
        info = cert_info(px.certificates(node), fqdn)
        res["cert_info"] = info
    except IntegrationError as e:
        info, res["cert_info"] = None, None
        res["errors"].append(str(e))
    res["task"] = _task(px, s)
    ready = all(res[k]["state"] == "ok" for k in ("rights", "account", "plugin", "domain"))
    if res["task"] and res["task"]["running"]:
        res["cert"] = {"state": "wait", "detail": "Wird bestellt …"}
    elif info and info["covers"]:
        res["cert"] = {"state": "ok", "detail": f"Let's Encrypt, noch {info['days']} Tage. Proxmox verlängert es selbst."
                       if info["kind"] == "le" else f"Gültig für {fqdn}, noch {info['days']} Tage."}
    else:
        res["cert"] = {"state": "todo" if ready else "wait", "action": ready,
                       "detail": "" if ready else "Braucht die Schritte 3 bis 6."}

    # 8. Dashboard auf den Namen mit Zertifikatsprüfung umstellen
    pc = integrations.section("proxmox")
    if pc.get("host") == fqdn and pc.get("verify_ssl"):
        res["switch"] = {"state": "ok", "detail": f"Das Dashboard spricht mit {fqdn} und prüft das Zertifikat."}
    elif res["cert"]["state"] == "ok" and res["lan"]["state"] == "ok":
        err = tls_error(fqdn, int(pc.get("port") or 8006))
        res["switch"] = ({"state": "todo", "action": True} if err is None
                         else {"state": "bad", "detail": f"Zertifikatsprüfung klappt noch nicht: {err}"})
    else:
        res["switch"] = {"state": "wait", "detail": "Braucht Schritt 2 und 7."}
    res["done"] = res["cert"]["state"] == "ok"
    return res


def _task(px, s: dict) -> dict | None:
    """Letzte Bestellung: läuft sie noch, wie ging sie aus, die letzten Zeilen des Protokolls."""
    if not s.get("upid"):
        return None
    t = {"running": False, "ok": False, "lines": [], "restarting": False, "at": s.get("ordered_at")}
    try:
        st = px.task_status(s["task_node"], s["upid"])
        t["running"] = st.get("status") == "running"
        t["ok"] = st.get("status") == "stopped" and st.get("exitstatus") == "OK"
        t["exit"] = st.get("exitstatus", "")
        t["lines"] = [ln for ln in px.task_log(s["task_node"], s["upid"]) if ln.strip()][-14:]
    except IntegrationError:
        # Am Ende startet Proxmox den Webdienst neu – kurz nicht erreichbar, solange nur weiter nachsehen
        t["running"] = t["restarting"] = time.time() - (s.get("ordered_at") or 0) < 600
    return t


# --------------------------------------------------------------------------- #
# Seiten
# --------------------------------------------------------------------------- #

@bp.route("/https")
def https():
    if not integrations.configured("proxmox"):
        return render_template("not_configured.html", what="proxmox", title="HTTPS für Proxmox")
    s = state()
    res = check(s)
    pc = integrations.section("proxmox")
    default_ip = pc.get("host", "") if IP_RE.match(pc.get("host", "")) else ""
    zone_list = res["zones"]
    sub, zone = "pve", (zone_list[0] if zone_list else "")
    if s["fqdn"]:
        zone = next((z for z in sorted(zone_list, key=len, reverse=True) if s["fqdn"].endswith("." + z)), "")
        sub = s["fqdn"][: -len(zone) - 1] if zone else s["fqdn"]
    return render_template("proxmox/https.html", s=s, r=res, sub=sub, zone=zone, ip=s["ip"] or default_ip,
                           token_id=pc.get("token_id") or "root@pam!dashboard", role=ROLE, port=int(pc.get("port") or 8006),
                           ionos_ok=integrations.configured("ionos"))


def _back():
    return redirect(url_for(".https"))


@bp.route("/https/address", methods=["POST"])
def https_address():
    f = request.form
    fqdn = normalize(expand(f.get("sub", ""), f.get("zone", "")))
    ip = f.get("ip", "").strip()
    try:
        private = IP_RE.match(ip) and ipaddress.ip_address(ip).is_private
    except ValueError:
        private = False
    if not fqdn:
        flash("Bitte einen gültigen Namen angeben, z. B. pve.", "error")
    elif not private:
        flash("Bitte die IP von Proxmox im Heimnetz angeben (z. B. 192.168.178.10).", "error")
    else:
        s = state()
        if (fqdn, ip) != (s["fqdn"], s["ip"]):
            s.update(fqdn=fqdn, ip=ip, upid="", task_node="", ordered_at=0)
        s["node"] = f.get("node", s["node"])
        save(s)
    return _back()


@bp.route("/https/dns", methods=["POST"])
def https_dns():
    s = state()
    if not s["fqdn"]:
        return _back()
    try:
        client = integrations.ionos()
        if s["fqdn"] in client.address_records():
            flash(f"Für {s['fqdn']} gibt es schon einen Eintrag – nichts geändert.", "warn")
            return _back()
        zone = _zone_of(s["fqdn"], client.zones())
        if not zone:
            flash(f"{s['fqdn']} gehört zu keiner Domain in deinem IONOS-Konto.", "error")
            return _back()
        client.create_a_record(zone["id"], s["fqdn"], s["ip"], ttl=3600)
        flash(f"A-Record {s['fqdn']} → {s['ip']} bei IONOS angelegt.", "ok")
    except IntegrationError as e:
        flash(f"DNS-Eintrag konnte nicht angelegt werden: {e}", "error")
    return _back()


@bp.route("/https/plugin", methods=["POST"])
def https_plugin():
    s = state()
    f = request.form
    try:
        delay = min(max(int(f.get("delay", "60")), 30), 600)
    except ValueError:
        delay = 60
    try:
        own = f.get("api_key", "").strip()
        if not own and not integrations.configured("ionos"):
            raise IntegrationError("Kein IONOS-Schlüssel: in den Einstellungen hinterlegen oder hier eintragen.")
        prefix, secret = _ionos_key(own or integrations.section("ionos")["api_key"])
        px = integrations.proxmox()
        existing = {p.get("plugin") for p in px.acme_plugins()}
        plugin_id = f.get("plugin_id") or s["plugin"]
        if not PLUGIN_ID_RE.match(plugin_id):
            raise IntegrationError("Ungültiger Plugin-Name.")
        px.set_acme_plugin(plugin_id, PLUGIN_API, {"IONOS_PREFIX": prefix, "IONOS_SECRET": secret}, delay,
                           update=plugin_id in existing)
        s["plugin"] = plugin_id
        save(s)
        flash(f"DNS-Plugin „{plugin_id}“ in Proxmox {'aktualisiert' if plugin_id in existing else 'angelegt'}.", "ok")
    except IntegrationError as e:
        flash(f"Plugin konnte nicht eingerichtet werden: {e}", "error")
    return _back()


@bp.route("/https/domain", methods=["POST"])
def https_domain():
    s = state()
    res = check(s)
    if not s["fqdn"] or not res.get("domain_slot") or res.get("domain", {}).get("state") == "ok":
        return _back()
    values = {res["domain_slot"]: _join({"domain": s["fqdn"], "plugin": res["plugin_id"]})}
    acme = _props(res.get("acme_cfg", ""), "account")
    if not acme.get("account") and res.get("account_name"):
        acme["account"] = res["account_name"]
        values["acme"] = _join(acme)        # übrige Angaben (z. B. domains für HTTP-Challenge) bleiben erhalten
    try:
        integrations.proxmox().set_node_config(res["node"], **values)
        flash(f"{s['fqdn']} am Node {res['node']} eingetragen.", "ok")
    except IntegrationError as e:
        flash(f"Domain konnte nicht eingetragen werden: {e}", "error")
    return _back()


@bp.route("/https/order", methods=["POST"])
def https_order():
    s = state()
    res = check(s)
    if not res.get("cert", {}).get("action"):
        flash("Erst die Schritte davor erledigen.", "warn")
        return _back()
    try:
        px = integrations.proxmox()
        force = any(c.get("filename") == CERT_FILE for c in px.certificates(res["node"]))
        upid = px.order_certificate(res["node"], force=force)
        s.update(upid=upid or "", task_node=res["node"], ordered_at=int(time.time()))
        save(s)
        cache.clear("proxmox:certs")
        flash("Zertifikat wird bestellt. Das dauert etwa zwei Minuten; die Seite lädt solange neu.", "ok")
    except IntegrationError as e:
        flash(f"Bestellung konnte nicht gestartet werden: {e}", "error")
    return _back()


@bp.route("/https/switch", methods=["POST"])
def https_switch():
    s = state()
    pc = integrations.section("proxmox")
    err = tls_error(s["fqdn"], int(pc.get("port") or 8006)) if s["fqdn"] else "Kein Name eingetragen."
    if err:
        flash(f"Nicht umgestellt, die Zertifikatsprüfung klappt noch nicht: {err}", "error")
    else:
        integrations.save_section("proxmox", {"host": s["fqdn"], "verify_ssl": True})
        cache.clear("proxmox:")
        flash(f"Das Dashboard spricht jetzt mit {s['fqdn']} und prüft das Zertifikat.", "ok")
    return _back()
