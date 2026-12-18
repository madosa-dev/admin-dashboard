"""Startet das Dashboard mit waitress (Produktion).

Drei Ports im selben Prozess (storage sperrt nur innerhalb eines Prozesses):
- DASHBOARD_PORT (8080): alles – nur im Heimnetz bzw. über den Proxy mit Zugriffsliste.
- DASHBOARD_SHOP_PORT (8081, „0“ = aus): nur die Einkaufsliste, für einkaufen.… von unterwegs.
- DASHBOARD_TONIE_PORT (8082, „0“ = aus): nur die Tonie-Liste zum Lesen, ohne Anmeldung, für tonies.… (Verwandte).
Alle Sockets hängen an derselben Ereignisschleife; welcher Port es war, merkt sich die Anfrage über die
WSGI-Hüllen app.shop_only und app.tonie_only (nicht über SERVER_PORT, den waitress hinter dem Proxy umschreibt)."""

import logging
import os
import socket
from urllib.parse import urlsplit

from waitress.server import create_server

from app import create_app, integrations, register_jobs, shop_only, tonie_only


def trusted_proxy() -> str | None:
    """Adresse des Nginx Proxy Managers: nur von dort werden X-Forwarded-Proto/-For geglaubt
    (Secure-Cookie über HTTPS, echte Absender-Adresse für die Login-Bremse). Alle anderen Absender
    bekommen diese Kopfzeilen von waitress entfernt. Übersteuerbar mit DASHBOARD_TRUSTED_PROXY."""
    host = os.environ.get("DASHBOARD_TRUSTED_PROXY")
    if host is None and integrations.configured("npm"):
        host = urlsplit(integrations.section("npm")["url"]).hostname
    if not host:
        return None
    try:
        return socket.gethostbyname(host)
    except OSError:
        return None


def servers(app, host: str, port: int, shop_port: int, proxy: str | None, threads: int = 6, shop_threads: int = 4,
            tonie_port: int = 0, tonie_threads: int = 2) -> list:
    """Server für alle Ports an einer gemeinsamen Ereignisschleife; servers(...)[0].run() bedient alle.
    Reihenfolge: Haupt-Port, dann (wenn eingeschaltet) Einkaufs-Port, dann Tonie-Port."""
    extra = {"trusted_proxy": proxy, "trusted_proxy_headers": {"x-forwarded-for", "x-forwarded-proto"},
             "clear_untrusted_proxy_headers": True} if proxy else {}
    sockets: dict = {}
    # waitress nimmt sonst bis zu 1 GB je Anfrage an und puffert sie, bevor die App (MAX_CONTENT_LENGTH) ablehnen kann
    out = [create_server(app, map=sockets, host=host, port=port, threads=threads, max_request_body_size=16 * 1024 * 1024, **extra)]
    if shop_port:
        out.append(create_server(shop_only(app), map=sockets, host=host, port=shop_port, threads=shop_threads,
                                 max_request_body_size=1024 * 1024, **extra))
    if tonie_port:
        out.append(create_server(tonie_only(app), map=sockets, host=host, port=tonie_port, threads=tonie_threads,
                                 max_request_body_size=16 * 1024, **extra))        # nur lesen: Anfragen haben keinen Inhalt
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = create_app()
    if os.environ.get("DASHBOARD_JOBS", "1") == "1":
        register_jobs()
    proxy = trusted_proxy()
    log = logging.getLogger("run")
    log.info("Vertrauter Proxy: %s", proxy or "keiner")
    shop_port, tonie_port = (int(os.environ.get(k, d) or 0) for k, d in (("DASHBOARD_SHOP_PORT", "8081"), ("DASHBOARD_TONIE_PORT", "8082")))
    srv = servers(app, os.environ.get("DASHBOARD_HOST", "0.0.0.0"), int(os.environ.get("DASHBOARD_PORT", "8080")),
                  shop_port, proxy, tonie_port=tonie_port)
    what = ["alles"] + ["nur Einkaufsliste"] * bool(shop_port) + ["nur Tonie-Liste, ohne Anmeldung"] * bool(tonie_port)
    for s, w in zip(srv, what):
        log.info("Lausche auf %s:%s (%s)", s.effective_host, s.effective_port, w)
    srv[0].run()
