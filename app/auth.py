"""Login (Admin + optionales Familien-Konto) und CSRF-Schutz für alle Formulare.

- Admin: darf alles.
- Familie: eigenes Passwort, sieht nur die Familien-Startseite (Tablet) und darf
  dort Einkaufsliste/Aufgaben pflegen, dazu die Einkaufsliste fürs Handy (/einkauf/) und den Buchwert (/buecher/).
- Einkaufs-Port (run.py, Standard 8081, von außen über einkaufen.…): dort antworten nur die Einkaufsliste,
  Anmelden/Abmelden, static und health – alles andere gibt 404. Angemeldet wird dort nur mit dem
  Familien-Passwort; das Admin-Passwort lässt sich aus dem Internet nicht ausprobieren.
- Tonie-Port (run.py, Standard 8082, von außen z. B. über tonies.…): dort antwortet nur die Tonie-Liste zum Lesen
  (/tonies/liste, static, health), ohne Anmeldung – Verwandte sollen kein Passwort brauchen. Anmelden gibt es dort
  nicht, alles andere gibt 404. Ob die Liste etwas zeigt, entscheidet der Schalter „Liste teilen“ im Tool.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import (Blueprint, abort, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import storage

bp = Blueprint("auth", __name__)
PUBLIC_ENDPOINTS = {"auth.login", "static", "health"}
# Alles, was das Familien-Konto darf – ausdrücklich aufgezählt. Neue Endpunkte sind damit erst einmal
# nur für den Admin erreichbar, bis sie hier stehen.
FAMILY_ENDPOINTS = {
    "auth.logout", "family.index", "family.month", "family.live", "family.memories_json", "family.photo",
    "family.drawing", "family.save_drawing", "family.delete_drawing", "family.shopping", "family.tasks",
    "family.kita_save", "family.kita_plan_save", "family.handover_set", "family.handover_week",
    "family.frame_json", "family.home_action", "family.layout_save", "family.layout_reset",
    "family.event_add", "family.event_delete",
    "einkauf.index", "einkauf.live", "einkauf.action",
    "buecher.index", "buecher.search", "buecher.lookup", "buecher.estimate", "buecher.estimate_status", "buecher.forget",
    "tonies.index", "tonies.public", "tonies.ranking", "tonies.search", "tonies.add", "tonies.remove",
}
# Alles, was über den Einkaufs-Port erreichbar ist (der Server markiert diese Anfragen, siehe app.shop_only)
SHOP_ENDPOINTS = {"einkauf.index", "einkauf.live", "einkauf.action", "auth.login", "auth.logout", "static", "health"}
SHOP_ENVIRON = "dashboard.shop"
SHOP_BODY_MAX = 256 * 1024      # Einkaufs-Port (aus dem Internet erreichbar): Aktionen der Liste sind winzig
# Alles, was über den Tonie-Port erreichbar ist – nur lesen, ohne Anmeldung (der Server markiert diese Anfragen, siehe app.tonie_only)
TONIE_ENDPOINTS = {"tonies.public", "static", "health"}
TONIE_ENVIRON = "dashboard.tonies"


def shop_request() -> bool:
    """Kam die Anfrage über den Einkaufs-Port? Hängt am Socket, nicht an SERVER_PORT – den überschreibt waitress
    hinter dem Proxy mit 443 (X-Forwarded-Proto)."""
    return bool(request.environ.get(SHOP_ENVIRON))


def tonie_request() -> bool:
    """Kam die Anfrage über den Tonie-Port? Hängt wie beim Einkaufs-Port am Socket."""
    return bool(request.environ.get(TONIE_ENVIRON))

# Bremse gegen Durchprobieren: Fehlversuche je Quelle und insgesamt (nur im Speicher)
FAIL_WINDOW = 600        # Sekunden, die ein Fehlversuch zählt
FAILS_PER_SOURCE = 5     # danach je Quelle nur noch ein Versuch pro Minute
FAILS_TOTAL = 30         # danach insgesamt nur noch ein Versuch pro Minute
_fails: dict[str, list[float]] = {}
_fail_lock = threading.Lock()


def _login_wait(source: str) -> int:
    """Sekunden, die diese Quelle noch warten muss (0 = darf)."""
    now = time.time()
    with _fail_lock:
        for k in list(_fails):
            _fails[k] = [t for t in _fails[k] if now - t < FAIL_WINDOW]
            if not _fails[k]:
                del _fails[k]
        mine = _fails.get(source, [])
        every = [t for v in _fails.values() for t in v]
        wait = 0.0
        if len(mine) >= FAILS_PER_SOURCE:
            wait = max(wait, max(mine) + 60 - now)
        if len(every) >= FAILS_TOTAL:
            wait = max(wait, max(every) + 60 - now)
        return max(0, int(wait + 0.999))


def _login_failed(source: str) -> None:
    with _fail_lock:
        _fails.setdefault(source, []).append(time.time())


def _safe_next(nxt: str) -> str | None:
    """Nur Pfade dieser Seite – keine fremden Adressen (auch nicht über Tab/Zeilenumbruch oder „\\“)."""
    if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt or any(ord(c) < 32 for c in nxt):
        return None
    parts = urlsplit(nxt)
    return nxt if not parts.scheme and not parts.netloc else None


def settings() -> dict:
    s = storage.load("settings")
    if "secret_key" not in s:
        s["secret_key"] = secrets.token_hex(32)
        storage.save("settings", s)
    return s


def set_password(password: str, keep_sessions: bool = False, initial: bool = False) -> None:
    """keep_sessions: im laufenden Dienst (Assistent) – der Schlüssel bleibt, sonst wäre der Admin, der gerade sein
    Passwort setzt, nach dem nächsten Neustart abgemeldet und bis dahin mit einem Schlüssel unterwegs, den es nicht mehr gibt."""
    s = settings()
    s["password_hash"] = generate_password_hash(password)
    s["initial_password"] = initial      # das Zufallspasswort der Installation: der Assistent bittet um ein eigenes
    if not keep_sessions:
        # Neuer Schlüssel -> alle bestehenden Sitzungen werden abgemeldet (wirkt mit dem Neustart des Dienstes)
        s["secret_key"] = secrets.token_hex(32)
    storage.save("settings", s)


def set_family_password(password: str | None) -> None:
    """Setzt (oder löscht mit None) das Familien-Passwort; meldet nur Familien-Sitzungen ab."""
    s = settings()
    if password:
        s["family_password_hash"] = generate_password_hash(password)
    else:
        s.pop("family_password_hash", None)
    s["family_gen"] = s.get("family_gen", 0) + 1
    storage.save("settings", s)


def family_enabled() -> bool:
    return bool(settings().get("family_password_hash"))


def is_admin() -> bool:
    return session.get("user") == "admin"


def csrf_token() -> str:
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def _family_allowed(endpoint: str | None) -> bool:
    return endpoint in FAMILY_ENDPOINTS


# Wohin das Familien-Konto nach dem Anmelden kommt: das erste eingeschaltete dieser Tools
FAMILY_HOMES = (("family", "family.index"), ("einkauf", "einkauf.index"), ("buecher", "buecher.index"), ("tonies", "tonies.index"))


def family_home() -> str | None:
    """Startseite des Familien-Kontos – None, wenn keins seiner Tools eingeschaltet ist."""
    from . import tools
    if shop_request():
        return url_for("einkauf.index") if tools.is_enabled("einkauf") else None
    s = tools.state()
    return next((url_for(ep) for slug, ep in FAMILY_HOMES if tools.is_enabled(slug, s)), None)


def init_app(app) -> None:
    app.register_blueprint(bp)
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["is_admin"] = is_admin
    app.after_request(shop_headers)

    @app.before_request
    def _guard():
        from . import tools
        slug = request.blueprint
        if slug and tools.by_slug(slug) and not tools.is_enabled(slug):
            # Ausgeschaltetes Tool: für niemanden da, auf keinem Port. Der Admin landet dort, wo er es einschalten kann.
            if request.method == "GET" and not shop_request() and not tonie_request():
                if session.get("user") == "admin":
                    return redirect(url_for("setup.tool", slug=slug))
                if session.get("user") == "family" and family_home():
                    return redirect(family_home())
            abort(404)
        if tonie_request():
            # nur lesen: kein Formular, keine Sitzung, kein Anmelden – wer hier ankommt, sieht die Liste oder 404
            if request.path == "/":
                return redirect(url_for("tonies.public"))
            if request.endpoint not in TONIE_ENDPOINTS or request.method not in ("GET", "HEAD"):
                abort(404)
            return None
        if shop_request():
            request.max_content_length = SHOP_BODY_MAX
            if not tools.is_enabled("einkauf") and request.endpoint != "health":
                abort(404)
            if request.path == "/":
                return redirect(url_for("einkauf.index"))
            if request.endpoint not in SHOP_ENDPOINTS:
                abort(404)
        if request.endpoint in PUBLIC_ENDPOINTS:
            pass
        elif not session.get("user"):
            return redirect(url_for("auth.login", next=request.full_path))
        elif session.get("user") == "admin" and time.time() - session.setdefault("login", int(time.time())) > ADMIN_SESSION_DAYS * 86400:
            session.clear()
            return redirect(url_for("auth.login", next=request.full_path))
        elif session.get("user") == "family":
            if session.get("gen") != settings().get("family_gen") or not family_enabled():
                session.clear()  # Passwort geändert oder Familien-Konto abgeschaltet
                return redirect(url_for("auth.login"))
            if not _family_allowed(request.endpoint):
                if not family_home():   # keins der Familien-Tools ist (mehr) eingeschaltet
                    session.clear()
                    return redirect(url_for("auth.login"))
                return redirect(family_home())
        if request.method == "POST":
            sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
            token = session.get("_csrf") or ""
            # ohne Token in der Sitzung gibt es nichts zu vergleichen → ablehnen (nicht „leer == leer“)
            if not token or not hmac.compare_digest(sent.encode(), token.encode()):
                abort(400, "Ungültiges Formular-Token – Seite neu laden.")


@bp.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        s = settings()
        pw = request.form.get("password", "")
        role = None
        source = request.remote_addr or "?"
        wait = _login_wait(source)
        if wait:
            msg = f"Zu viele Fehlversuche – bitte in {wait} Sekunden noch einmal."
            if shop_request():
                from .tools.einkauf import look
                return render_template("einkauf/login.html", error=msg, look=look()), 429
            return render_template("login.html", error=msg), 429
        if s.get("password_hash") and not shop_request() and check_password_hash(s["password_hash"], pw):
            role = "admin"
        elif s.get("family_password_hash") and check_password_hash(s["family_password_hash"], pw):
            role = "family"
        if role == "family" and not family_home():
            role, error = None, "Für das Familien-Konto ist noch kein Tool eingeschaltet."
        elif role:
            session.clear()
            session.permanent = True
            session["user"] = role
            session["login"] = int(time.time())
            session["_csrf"] = secrets.token_urlsafe(32)
            nxt = _safe_next(request.args.get("next", ""))
            if shop_request():
                session["gen"] = s.get("family_gen")
                return redirect(url_for("einkauf.index"))
            if role == "family":
                session["gen"] = s.get("family_gen")
                return redirect(nxt if nxt and nxt.startswith(("/einkauf/", "/buecher/", "/tonies/")) else family_home())
            return redirect(nxt or url_for("home"))
        if not error:
            if s.get("password_hash"):
                _login_failed(source)
            error = ("Noch kein Passwort gesetzt – im Container "
                     "`admin-dashboard-ctl passwd` ausführen.") if not s.get("password_hash") and not shop_request() else "Falsches Passwort."
    if shop_request():
        from .tools.einkauf import look
        return render_template("einkauf/login.html", error=error, look=look())
    return render_template("login.html", error=error)


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


def shop_headers(response):
    """Einkaufs- und Tonie-Port: nicht in Suchmaschinen, nicht in fremde Seiten einbetten."""
    if shop_request() or tonie_request():
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer" if tonie_request() else "same-origin"
    if tonie_request():
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


ADMIN_SESSION_DAYS = 30  # Familien-Tablets bleiben ein Jahr angemeldet (Flask-Lebensdauer)
