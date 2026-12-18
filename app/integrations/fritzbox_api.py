"""TR-064-Client für die FRITZ!Box (DynDNS, Geräte, Wake-on-LAN, Portfreigaben, WLAN).

Voraussetzung in der FRITZ!Box: Heimnetz → Netzwerk → Netzwerkeinstellungen →
„Zugriff für Anwendungen zulassen“ und ein Benutzer mit dem Recht
„FRITZ!Box Einstellungen“.
"""

from __future__ import annotations

import os
import re
import time
import urllib.error
import urllib.request
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from . import IntegrationError

PORT = int(os.environ.get("FRITZBOX_PORT", "49000"))
CUSTOM_PROVIDER = "Benutzerdefiniert"
REMOTE = "X_AVM-DE_RemoteAccess:1"

_controls: dict[str, dict[str, str]] = {}  # host -> {serviceType-Kurzname: controlURL}


class FritzError(IntegrationError):
    pass


class FritzBox:
    def __init__(self, host: str, user: str, password: str):
        if not (host and user and password):
            raise FritzError("FRITZ!Box-Zugang ist nicht vollständig eingerichtet.")
        self.host = host
        self.base = f"http://{host}:{PORT}"
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, self.base + "/", user, password)
        self.opener = urllib.request.build_opener(urllib.request.HTTPDigestAuthHandler(mgr))

    # --- Grundlagen ----------------------------------------------------------
    def _control(self, service: str) -> str:
        """controlURL eines Dienstes aus tr64desc.xml (einmal pro Host gelesen)."""
        if self.host not in _controls:
            try:
                with urllib.request.urlopen(self.base + "/tr64desc.xml", timeout=10) as r:
                    xml = r.read().decode(errors="replace")
            except (urllib.error.URLError, TimeoutError) as e:
                raise FritzError(f"FRITZ!Box nicht erreichbar ({getattr(e, 'reason', e)}). Ist "
                                 "„Zugriff für Anwendungen zulassen“ aktiviert?") from None
            _controls[self.host] = {
                st.split("service:")[-1]: cu for st, cu in re.findall(
                    r"<serviceType>([^<]+)</serviceType>.*?<controlURL>([^<]+)</controlURL>", xml, re.S)}
        try:
            return _controls[self.host][service]
        except KeyError:
            raise FritzError(f"Diese FRITZ!Box bietet den Dienst {service} nicht an.") from None

    def call(self, service: str, action: str, **args) -> dict[str, str]:
        params = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
        urn = f"urn:dslforum-org:service:{service}"
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{urn}">{params}</u:{action}>'
            "</s:Body></s:Envelope>"
        ).encode()
        req = urllib.request.Request(self.base + self._control(service), data=body, method="POST", headers={
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{urn}#{action}"',
        })
        try:
            with self.opener.open(req, timeout=15) as resp:
                return _parse(resp.read())
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise FritzError("FRITZ!Box: Benutzername oder Passwort falsch "
                                 "(oder dem Benutzer fehlt das Recht „FRITZ!Box Einstellungen“).") from None
            raise FritzError(f"FRITZ!Box: {_fault(e.read()) or f'HTTP {e.code}'}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            raise FritzError(f"FRITZ!Box nicht erreichbar ({getattr(e, 'reason', e)}).") from None

    def _call(self, action: str, **args) -> dict[str, str]:  # Kompatibilität (DynDNS)
        return self.call(REMOTE, action, **args)

    # --- Gerät -----------------------------------------------------------------
    def device_info(self) -> dict[str, str]:
        return self.call("DeviceInfo:1", "GetInfo")

    def external_ip(self) -> str:
        for svc in ("WANIPConnection:1", "WANPPPConnection:1"):
            try:
                ip = self.call(svc, "GetExternalIPAddress").get("NewExternalIPAddress", "")
                if ip:
                    return ip
            except FritzError:
                continue
        return ""

    def device_log(self) -> list[str]:
        return self.call("DeviceInfo:1", "GetDeviceLog").get("NewDeviceLog", "").splitlines()

    # --- DynDNS ----------------------------------------------------------------
    def ddns_info(self) -> dict[str, str]:
        return self._call("GetDDNSInfo")

    def set_update_url(self, update_url: str, domains: list[str], mode: str = "ddns_v4") -> dict[str, str]:
        """Setzt DynDNS auf „Benutzerdefiniert“ mit der IONOS-URL.

        Benutzername/Kennwort wertet IONOS nicht aus, die FRITZ!Box verlangt aber
        Werte. Der Domainname dient nur ihrer Statusanzeige und bleibt stabil:
        vorhandener Name, falls noch in der Liste, sonst die kürzeste Domain.
        """
        cur = self.ddns_info()
        current = (cur.get("NewDomain") or "").lower()
        domain = current if current in domains else min(
            domains, key=lambda d: (d.count("."), len(d), d), default="")
        cfg = dict(
            NewProviderName=CUSTOM_PROVIDER, NewUpdateURL=update_url, NewDomain=domain,
            NewUsername=cur.get("NewUsername") or "ionos", NewMode=mode,
            NewServerIPv4=cur.get("NewServerIPv4", ""), NewServerIPv6=cur.get("NewServerIPv6", ""),
            NewPassword="ionos",
        )
        # Eine neue URL allein löst kein Update aus – die FRITZ!Box meldet sich
        # erst bei IP-Wechsel oder beim Einschalten. Darum kurz aus und wieder an.
        self._call("SetDDNSConfig", NewEnabled="0", **cfg)
        time.sleep(2)
        self._call("SetDDNSConfig", NewEnabled="1", **cfg)
        info = self.ddns_info()
        for _ in range(8):  # auf das Ergebnis des Updates warten (max. ~8 s)
            if info.get("NewStatusIPv4") not in ("offline", "unknown", ""):
                break
            time.sleep(1)
            info = self.ddns_info()
        return info

    # --- Geräte & Wake-on-LAN --------------------------------------------------
    def hosts(self) -> list[dict[str, str]]:
        """Alle bekannten Geräte (über die Host-Liste als XML – ein Aufruf statt hunderte)."""
        path = self.call("Hosts:1", "X_AVM-DE_GetHostListPath").get("NewX_AVM-DE_HostListPath", "")
        try:
            with self.opener.open(self.base + path, timeout=15) as r:
                root = ET.fromstring(r.read())
        except (urllib.error.URLError, ET.ParseError, TimeoutError) as e:
            raise FritzError(f"Geräteliste konnte nicht gelesen werden ({e}).") from None
        return [{c.tag: (c.text or "") for c in item} for item in root.iter("Item")]

    def wake(self, mac: str) -> None:
        self.call("Hosts:1", "X_AVM-DE_WakeOnLANByMACAddress", NewMACAddress=mac)

    # --- Portfreigaben ---------------------------------------------------------
    def port_mappings(self) -> list[dict[str, str]]:
        svc = "WANIPConnection:1"
        try:
            n = int(self.call(svc, "GetPortMappingNumberOfEntries").get("NewPortMappingNumberOfEntries", 0))
        except FritzError:
            svc = "WANPPPConnection:1"
            n = int(self.call(svc, "GetPortMappingNumberOfEntries").get("NewPortMappingNumberOfEntries", 0))
        return [self.call(svc, "GetGenericPortMappingEntry", NewPortMappingIndex=i) for i in range(n)]

    # --- WLAN ------------------------------------------------------------------
    def wlans(self) -> list[dict[str, str]]:
        out = []
        for i in range(1, 5):
            svc = f"WLANConfiguration:{i}"
            try:
                info = self.call(svc, "GetInfo")
            except FritzError:
                continue
            info["index"] = str(i)
            out.append(info)
        # Bei 3 Netzen ist das letzte das Gästenetz (2,4 GHz / 5 GHz / Gast)
        if len(out) >= 3:
            out[-1]["guest"] = "1"
        return out

    def wlan_key(self, index: int) -> str:
        return self.call(f"WLANConfiguration:{index}", "GetSecurityKeys").get("NewKeyPassphrase", "")

    def set_wlan_enabled(self, index: int, enabled: bool) -> None:
        self.call(f"WLANConfiguration:{index}", "SetEnable", NewEnable="1" if enabled else "0")


def _parse(raw: bytes) -> dict[str, str]:
    root = ET.fromstring(raw)
    body = next((el for el in root.iter() if el.tag.endswith("Body")), None)
    resp = body[0] if body is not None and len(body) else None
    return {re.sub(r"^\{.*\}", "", c.tag): (c.text or "") for c in (resp if resp is not None else [])}


def _fault(raw: bytes) -> str:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""
    vals = {re.sub(r"^\{.*\}", "", el.tag): (el.text or "") for el in root.iter()}
    code, desc = vals.get("errorCode", ""), vals.get("errorDescription", "")
    hint = " – dem Benutzer fehlt das Recht „FRITZ!Box Einstellungen“" if code == "606" else ""
    return f"Fehler {code} {desc}{hint}".strip() if code or desc else ""
