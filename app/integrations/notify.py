"""Benachrichtigungen per ntfy und/oder Webhook (z. B. n8n)."""

from __future__ import annotations

import logging
from datetime import datetime

from . import IntegrationError, configured, section
from .http import request

log = logging.getLogger("notify")


def send(title: str, message: str, priority: str = "default", tags: list[str] | None = None,
         strict: bool = False) -> list[str]:
    """Verschickt an alle eingerichteten Kanäle. Gibt Fehlermeldungen zurück (leer = zugestellt).

    Zugestellt heißt: mindestens ein Kanal hat die Nachricht angenommen. Die Aufrufer wiederholen Unzugestelltes –
    fiele bei zwei Kanälen einer aus, bekäme der andere dieselbe Nachricht sonst bei jedem Lauf noch einmal.
    Der Ausfall steht dann nur im Protokoll. ``strict``: jeden Fehler zurückgeben (Test in den Einstellungen)."""
    if not configured("notify"):
        return ["Keine Benachrichtigung eingerichtet."]
    c = section("notify")
    errors, channels = [], 0
    if c.get("ntfy_topic"):
        channels += 1
        headers = {"Title": _hdr(title), "Priority": priority, "Tags": ",".join(tags or [])}
        if c.get("ntfy_token"):
            headers["Authorization"] = f"Bearer {c['ntfy_token']}"
        try:
            status, _ = request("POST", f"{c['ntfy_url'].rstrip('/')}/{c['ntfy_topic']}",
                                headers=headers, body=message, timeout=10)
            if status >= 300:
                errors.append(f"ntfy: HTTP {status}")
        except IntegrationError as e:
            errors.append(f"ntfy: {e}")
    if c.get("webhook_url"):
        channels += 1
        try:
            status, _ = request("POST", c["webhook_url"], timeout=10, body={
                "source": "admin-dashboard", "title": title, "message": message,
                "priority": priority, "tags": tags or [], "time": datetime.now().isoformat(timespec="seconds"),
            })
            if status >= 300:
                errors.append(f"Webhook: HTTP {status}")
        except IntegrationError as e:
            errors.append(f"Webhook: {e}")
    if errors and len(errors) < channels and not strict:
        log.warning("Benachrichtigung „%s“ nur über einen Kanal zugestellt: %s", title, "; ".join(errors))
        return []
    return errors


def _hdr(text: str) -> str:
    """HTTP-Header dürfen nur Latin-1 – Umlaute gehen, Emojis nicht."""
    return text.encode("latin-1", "ignore").decode("latin-1")
