"""Gemeinsamer kleiner JSON-HTTP-Helfer (nur Standardbibliothek)."""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

from . import IntegrationError

UA = "admin-dashboard/0.3"


def request(method: str, url: str, *, headers: dict | None = None, body=None,
            timeout: int = 20, verify_ssl: bool = True, raw: bool = False, resp_headers: dict | None = None):
    """Schickt eine Anfrage und liefert (status, json|bytes). Wirft IntegrationError
    nur bei Verbindungsproblemen – HTTP-Fehlercodes gibt es als Status zurück.
    Ein übergebenes ``resp_headers``-Dict wird mit den Antwort-Headern gefüllt (Namen klein)."""
    data = None
    hdrs = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            data = body.encode()
        else:
            data = body
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not host:      # auch kein file:// o. Ä.
        raise IntegrationError(f"Ungültige Adresse – sie muss mit http:// oder https:// beginnen: {url[:80]}")
    ctx = None
    if parts.scheme == "https" and not verify_ssl:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    try:
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                content = resp.read()
                status = resp.status
                headers_in = resp.headers
        except urllib.error.HTTPError as e:
            content, status, headers_in = e.read(), e.code, e.headers
    except urllib.error.URLError as e:
        raise IntegrationError(f"{host} nicht erreichbar: {e.reason}") from None
    except TimeoutError:
        raise IntegrationError(f"{host} antwortet nicht (Zeitüberschreitung).") from None
    except (OSError, http.client.HTTPException, ValueError) as e:
        # Gegenstelle startet neu, bricht mitten in der Antwort ab o. Ä. – nie als 500 bis zur Seite durchreichen
        raise IntegrationError(f"{host}: Verbindung abgebrochen ({type(e).__name__}).") from None
    if resp_headers is not None and headers_in is not None:
        resp_headers.update({k.lower(): v for k, v in headers_in.items()})
    if raw:
        return status, content
    try:
        return status, json.loads(content) if content.strip() else None
    except ValueError:
        return status, content.decode(errors="replace")
