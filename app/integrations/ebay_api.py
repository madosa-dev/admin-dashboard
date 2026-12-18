"""eBay Browse-API – aktuelle Angebote zu einer ISBN auf ebay.de (Preis, Zustand, Titel).

Zugang: kostenloses Entwicklerkonto (developer.ebay.com), Production-Keyset mit App-ID (Client-ID) und Cert-ID
(Client-Secret), OAuth „Client Credentials“ – liest nur öffentliche Angebote, kein Zugriff auf ein eBay-Konto.
Verkaufte Angebote liefert die Browse-API nicht (die Marketplace-Insights-API ist nur für Partner); dafür verlinkt die
Seite die Suche „Verkaufte Artikel“ auf ebay.de.

Gesucht wird per Stichwort mit der ISBN (laut eBay findet ``gtin`` nur UPCs).
"""

from __future__ import annotations

import base64
import hashlib
import os
import threading
import time
import urllib.parse

from . import IntegrationError
from .http import request

OAUTH_URL = os.environ.get("EBAY_OAUTH_URL", "https://api.ebay.com/identity/v1/oauth2/token")
API_BASE = os.environ.get("EBAY_API_BASE", "https://api.ebay.com").rstrip("/")
SCOPE = "https://api.ebay.com/oauth/api_scope"
MARKET = "EBAY_DE"
# Zustands-IDs von eBay (Bücher) → Stufe wie im Tool
CONDITIONS = {"1000": "neu", "1500": "neu", "1750": "neu", "2750": "neu", "3000": "gut", "4000": "sehr_gut",
              "5000": "gut", "6000": "gebraucht", "7000": "stark"}

_tokens: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()


class EbayError(IntegrationError):
    pass


class Ebay:
    def __init__(self, client_id: str, client_secret: str):
        self.client_id, self.client_secret = client_id, client_secret
        self._key = f"{client_id}|{hashlib.sha256(client_secret.encode()).hexdigest()[:16]}"

    def _token(self) -> str:
        with _lock:
            hit = _tokens.get(self._key)
            if hit and hit[0] > time.time() + 60:
                return hit[1]
        auth = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        body = urllib.parse.urlencode({"grant_type": "client_credentials", "scope": SCOPE})
        status, data = request("POST", OAUTH_URL, body=body, timeout=15,
                               headers={"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})
        if status in (400, 401) or not isinstance(data, dict) or "access_token" not in data:
            raise EbayError("eBay: App-ID oder Cert-ID ungültig (Production-Keyset nehmen, nicht Sandbox)."
                            if status in (400, 401) else f"eBay: Anmeldung fehlgeschlagen (HTTP {status}).")
        with _lock:
            _tokens[self._key] = (time.time() + int(data.get("expires_in", 7200)), data["access_token"])
        return data["access_token"]

    def search(self, query: str, limit: int = 50) -> dict:
        """Angebote zum Suchbegriff: {total, items: [{id, title, price, shipping, currency, condition, level, url,
        image, auction}]}. Preise in Euro; Angebote in anderer Währung fallen weg."""
        q = urllib.parse.urlencode({"q": query[:100], "limit": str(max(1, min(limit, 200)))})
        status, data = request("GET", f"{API_BASE}/buy/browse/v1/item_summary/search?{q}", timeout=15,
                               headers={"Authorization": f"Bearer {self._token()}", "X-EBAY-C-MARKETPLACE-ID": MARKET,
                                        "Accept-Language": "de-DE"})
        if status == 401:
            with _lock:
                _tokens.pop(self._key, None)
            raise EbayError("eBay: Zugriff abgelehnt (Token ungültig).")
        if status == 429:
            raise EbayError("eBay: Tageslimit der API erreicht – morgen wieder.")
        if status >= 400 or not isinstance(data, dict):
            raise EbayError(f"eBay: HTTP {status}")
        items = []
        for it in data.get("itemSummaries") or []:
            if not isinstance(it, dict):
                continue
            auction = "AUCTION" in (it.get("buyingOptions") or []) and "FIXED_PRICE" not in (it.get("buyingOptions") or [])
            price = (it.get("currentBidPrice") if auction else None) or it.get("price") or {}
            try:
                value = float(price.get("value"))
            except (TypeError, ValueError):
                continue
            if price.get("currency") != "EUR" or value <= 0:
                continue
            ship = None
            for opt in it.get("shippingOptions") or []:
                try:
                    ship = float((opt.get("shippingCost") or {}).get("value"))
                    break
                except (TypeError, ValueError, AttributeError):
                    pass
            cid = str(it.get("conditionId") or "")
            items.append({"id": str(it.get("itemId") or "")[:60], "title": str(it.get("title") or "")[:160],
                          "price": round(value, 2), "shipping": ship, "condition": str(it.get("condition") or "")[:40],
                          "level": CONDITIONS.get(cid, ""), "url": _ebay_url(str(it.get("itemWebUrl") or "")),
                          "image": str((it.get("image") or {}).get("imageUrl") or "")[:300], "auction": auction})
        return {"total": int(data.get("total") or len(items)), "items": items}


def _ebay_url(url: str) -> str:
    """Nur Links zu eBay durchlassen (die Seite setzt sie als href)."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    return url[:400] if parts.scheme == "https" and (host == "ebay.de" or host.endswith(".ebay.de") or host.endswith(".ebay.com")) else ""
