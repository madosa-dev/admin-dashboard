"""Proxmox-Übersicht: Container und VMs mit Status, Ressourcen, Links und Start/Stopp."""

from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import integrations
from ...integrations import IntegrationError
from .. import Tool

bp = Blueprint("proxmox", __name__)
IP_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
HREF_RE = re.compile(r'href="(https?://[^"]+)"')

_cfg_cache: dict[int, tuple[float, dict]] = {}
_cache_lock = threading.Lock()
CFG_TTL = 600


def _configs(px, guests: list[dict]) -> dict[int, dict]:
    """Konfigurationen (Beschreibung → Links) parallel laden, 10 Min gecacht."""
    now = time.time()
    todo = [g for g in guests if now - _cfg_cache.get(g["vmid"], (0, {}))[0] > CFG_TTL]

    def load(g):
        try:
            return g["vmid"], px.guest_config(g["node"], g["type"], g["vmid"])
        except IntegrationError:
            return g["vmid"], {}

    if todo:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for vmid, cfg in ex.map(load, todo):
                with _cache_lock:
                    _cfg_cache[vmid] = (now, cfg)
    return {g["vmid"]: _cfg_cache.get(g["vmid"], (0, {}))[1] for g in guests}


def guest_list(with_links: bool = False) -> list[dict]:
    """Container/VMs mit ip (aus Tags), tags, links – auch für andere Tools."""
    px = integrations.proxmox()
    guests = px.guests()
    cfgs = _configs(px, guests) if with_links else {}
    out = []
    for g in guests:
        tags = [t for t in (g.get("tags") or "").split(";") if t]
        ip = next((t for t in tags if IP_RE.match(t)), "")
        cfg = cfgs.get(g["vmid"], {})
        links = list(dict.fromkeys(HREF_RE.findall(cfg.get("description", ""))))
        out.append({**g, "ip": ip, "tags_list": [t for t in tags if t != ip], "links": links,
                    "onboot": cfg.get("onboot")})
    return sorted(out, key=lambda g: g["vmid"])


def summary() -> str | tuple[str, str]:
    if not integrations.configured("proxmox"):
        return "Noch nicht eingerichtet"
    try:
        g = integrations.proxmox().guests()
    except IntegrationError as e:
        return str(e), "err"
    running = sum(1 for x in g if x.get("status") == "running")
    return f"{running} von {len(g)} laufen"


@bp.route("/")
def index():
    if not integrations.configured("proxmox"):
        return render_template("not_configured.html", what="proxmox", title="Proxmox")
    try:
        px = integrations.proxmox()
        nodes = px.nodes()
        guests = guest_list(with_links=True)
    except IntegrationError as e:
        flash(str(e), "error")
        nodes, guests = [], []
    return render_template("proxmox/index.html", nodes=nodes, guests=guests, certs=node_certs() if nodes else {})


@bp.route("/<node>/<kind>/<int:vmid>/<action>", methods=["POST"])
def power(node: str, kind: str, vmid: int, action: str):
    labels = {"start": "gestartet", "shutdown": "wird heruntergefahren", "reboot": "wird neu gestartet"}
    if kind not in ("lxc", "qemu") or action not in labels:
        return redirect(url_for(".index"))
    name = request.form.get("name", str(vmid))
    try:
        integrations.proxmox().power(node, kind, vmid, action)
        flash(f"{name} ({vmid}) {labels[action]}.", "ok")
    except IntegrationError as e:
        flash(str(e), "error")
    return redirect(url_for(".index"))


from .https import node_certs  # noqa: E402  (registriert auch die Seiten unter /proxmox/https)

TOOL = Tool(
    slug="proxmox", name="Proxmox", icon="🖥️", blueprint=bp, endpoint="proxmox.index", summary=summary,
    description="Alle Container und VMs mit Status, Ressourcen und Links – starten, stoppen, neu starten. HTTPS mit Let's Encrypt.",
    about="Alle Container und virtuellen Maschinen auf einen Blick: läuft oder steht, wie viel CPU, RAM und Platte belegt ist, "
          "unter welcher Adresse sie erreichbar sind. Starten, herunterfahren und neu starten geht per Knopf – auch vom Handy, "
          "ohne die Proxmox-Oberfläche zu öffnen. Auf Wunsch richtet das Tool ein gültiges HTTPS-Zertifikat für Proxmox ein.",
    needs=["proxmox"],
    optional=["ionos"],
)
