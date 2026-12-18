"""Admin-Dashboard – modulare Verwaltungsoberfläche für den Home-Server."""

from __future__ import annotations

from datetime import timedelta

from flask import Flask, redirect, render_template, request, url_for
from flask.sessions import SecureCookieSessionInterface

from . import auth, filters, settings, setup, tools as toolreg
from .tools import TOOLS, nav_groups

__version__ = "0.36.1"


class _Sessions(SecureCookieSessionInterface):
    """Über HTTPS bekommt das Sitzungs-Cookie das Secure-Kennzeichen, im Heimnetz per http:// geht es ohne."""

    def get_cookie_secure(self, app: Flask) -> bool:
        return request.is_secure

    # Tonie-Port (öffentliche Liste, nur lesen): keine Sitzung lesen, kein Cookie setzen. Im Heimnetz schickt der Browser
    # das Cookie vom Haupt-Port mit (Cookies hängen am Rechner, nicht am Port) – es soll dort nichts bedeuten.
    def open_session(self, app: Flask, request):
        if request.environ.get(auth.TONIE_ENVIRON):
            return self.session_class()
        return super().open_session(app, request)

    def save_session(self, app: Flask, session, response):
        if request.environ.get(auth.TONIE_ENVIRON):
            return None
        return super().save_session(app, session, response)


def create_app() -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=auth.settings()["secret_key"],
        PERMANENT_SESSION_LIFETIME=timedelta(days=365),  # Admin-Sitzungen enden nach 30 Tagen (auth.py)
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        # größte echte Anfrage: ein Bild der Zeichenfläche (bis 6 MB als data:-URL). Mehr liest die App gar nicht erst ein.
        MAX_CONTENT_LENGTH=8 * 1024 * 1024,
    )
    # Protokoll und Absender hinter dem Proxy Manager setzt waitress (run.py: trusted_proxy) – nur von dessen Adresse
    app.session_interface = _Sessions()
    auth.init_app(app)
    filters.init_app(app)
    app.register_blueprint(settings.bp, url_prefix="/settings")
    app.register_blueprint(setup.bp, url_prefix="/setup")
    app.jinja_env.globals["tool_on"] = toolreg.is_enabled
    app.jinja_env.globals["family_back"] = _family_back

    for tool in TOOLS:
        app.register_blueprint(tool.blueprint, url_prefix=f"/{tool.slug}")

    @app.context_processor
    def _globals():
        return {"tools": toolreg.enabled_tools(), "nav_groups": nav_groups(), "version": __version__}

    @app.route("/")
    def home():
        # neue Installation: erst der Assistent (eine Seite je Tool). „Später“ dort beendet das.
        if not toolreg.state()["setup_done"]:
            return redirect(url_for("setup.start"))
        status, on = {}, toolreg.enabled_tools()
        for t in on:
            try:
                out = t.summary() if t.summary else ""
            except Exception as e:  # ein kaputtes Modul soll die Startseite nicht killen
                out = (f"Fehler: {e}", "err")
            # summary() liefert Text oder (Text, Ton) – Ton: ok, warn, err; „idle“ = noch nichts zu sagen
            text, tone = out if isinstance(out, tuple) else (out, "")
            if not tone and text.startswith(("Noch nicht", "Noch kein", "Braucht ")):
                tone = "idle"
            status[t.slug] = {"text": text, "tone": tone}
        attention = [(t, status[t.slug]) for t in on if status[t.slug]["tone"] in ("err", "warn")]
        attention.sort(key=lambda x: x[1]["tone"] != "err")
        return render_template("home.html", status=status, attention=attention, off=len(TOOLS) - len(on),
                               new_tools=toolreg.new_tools())

    @app.route("/health")
    def health():
        return {"status": "ok", "version": __version__}

    return app


def _family_back() -> str | None:
    """Ziel des Haus-Knopfs auf den Handy-Seiten (Einkaufen, Bücher, Tonies): die Familien-Seite – ist sie ausgeschaltet,
    für den Admin die Übersicht und für das Familien-Konto kein Knopf."""
    if toolreg.is_enabled("family"):
        return url_for("family.index")
    return url_for("home") if auth.is_admin() else None


def shop_only(wsgi_app):
    """WSGI-Hülle für den Einkaufs-Port (run.py): markiert jede Anfrage, die über diesen Socket kommt.
    auth.py lässt dann nur die Einkaufsliste, Anmelden, static und health durch. Bewusst nicht SERVER_PORT:
    den setzt waitress hinter dem Proxy (X-Forwarded-Proto) auf 443."""
    def wrapped(environ, start_response):
        environ[auth.SHOP_ENVIRON] = True
        return wsgi_app(environ, start_response)
    return wrapped


def tonie_only(wsgi_app):
    """WSGI-Hülle für den Tonie-Port (run.py): Über diesen Socket gibt es nur die Tonie-Liste zum Lesen, ohne
    Anmeldung (auth.py: TONIE_ENDPOINTS). Auch hier bewusst nicht SERVER_PORT."""
    def wrapped(environ, start_response):
        environ[auth.TONIE_ENVIRON] = True
        return wsgi_app(environ, start_response)
    return wrapped


def register_jobs() -> None:
    """Hintergrund-Aufgaben der Tools anmelden (nur im echten Server-Prozess)."""
    from . import scheduler
    for t in TOOLS:
        for name, interval, func in t.jobs:
            scheduler.register(f"{t.slug}:{name}", interval, _when_on(t.slug, func))
    scheduler.start()


def _when_on(slug: str, func):
    """Aufgaben eines ausgeschalteten Tools ruhen. Geprüft wird bei jedem Lauf – Einschalten wirkt ohne Neustart."""
    def run() -> None:
        if toolreg.job_enabled(slug):
            func()
    return run
