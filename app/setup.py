"""Assistent zum Einrichten und die Seite „Tools“.

Beim ersten Start (neue Installation) führt die Übersicht hierher: eine Seite je Tool, auf der steht, was es bringt
und was es braucht – einschalten oder überspringen. Dieselbe Seite je Tool gibt es später unter Einstellungen → Tools:
Dort lässt sich alles nachträglich einschalten, einrichten und wieder ausschalten.

Schritte des Assistenten (in dieser Reihenfolge, ?w=1 hält den Assistenten-Modus):
    /setup/                    Willkommen, eigenes Passwort
    /setup/benachrichtigungen  ntfy oder Webhook – viele Tools melden darüber
    /setup/tool/<slug>         je Tool eine Seite (Reihenfolge: tools.SETUP_ORDER)
    /setup/fertig              was an ist, was noch fehlt

Nur für den Admin (kein Endpunkt steht in auth.FAMILY_ENDPOINTS).
"""

from __future__ import annotations

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from werkzeug.security import check_password_hash

from . import auth, integrations, settings, tools

bp = Blueprint("setup", __name__)


def _steps() -> list[tuple[str, str]]:
    """(Art, Schlüssel) aller Seiten des Assistenten."""
    return [("start", ""), ("notify", "")] + [("tool", t.slug) for t in tools.setup_order()] + [("done", "")]


def _url(step: tuple[str, str]) -> str:
    kind, key = step
    if kind == "tool":
        return url_for(".tool", slug=key, w=1)
    return url_for({"start": ".start", "notify": ".notify", "done": ".done"}[kind])


def _wizard(step: tuple[str, str]) -> dict:
    """Stand im Assistenten für die Kopfzeile und die Knöpfe „Zurück“/„Weiter“."""
    steps = _steps()
    i = steps.index(step)
    return {"n": i + 1, "of": len(steps), "prev": _url(steps[i - 1]) if i else None,
            "next": _url(steps[i + 1]) if i + 1 < len(steps) else None}


def access(tool) -> dict:
    """Zugänge eines Tools mit Stand: {needs: [(name, titel, ok)], optional: […], missing: [titel]}."""
    def rows(names):
        return [(n, settings.TITLES[n], integrations.configured(n)) for n in names]
    needs = rows(tool.needs)
    return {"needs": needs, "optional": rows(tool.optional), "missing": [t for _, t, ok in needs if not ok]}


@bp.route("/")
def start():
    return render_template("setup/start.html", wiz=_wizard(("start", "")), initial=auth.settings().get("initial_password"),
                           done=tools.state()["setup_done"])


@bp.route("/passwort", methods=["POST"])
def password():
    pw = request.form.get("password", "")
    s = auth.settings()
    # Das Startpasswort der Installation wurde gerade erst eingetippt; ein eigenes Passwort ändert nur, wer es kennt
    if not s.get("initial_password") and not check_password_hash(s.get("password_hash", ""), request.form.get("current", "")):
        flash("Das aktuelle Passwort stimmt nicht.", "error")
    elif len(pw) < 8:
        flash("Das Passwort braucht mindestens 8 Zeichen.", "error")
    elif pw != request.form.get("repeat", ""):
        flash("Die beiden Eingaben stimmen nicht überein.", "error")
    else:
        auth.set_password(pw, keep_sessions=True)
        flash("Passwort gesetzt. Ab jetzt gilt nur noch dieses.", "ok")
    return redirect(url_for(".start"))


@bp.route("/benachrichtigungen")
def notify():
    return render_template("setup/notify.html", wiz=_wizard(("notify", "")), cfg=integrations.config(),
                           ok=integrations.configured("notify"), title=settings.TITLES["notify"])


@bp.route("/tool/<slug>", methods=["GET", "POST"])
def tool(slug: str):
    t = tools.by_slug(slug)
    if not t:
        abort(404)
    wizard = request.values.get("w") == "1"
    if request.method == "POST":
        on = request.form.get("action") == "on"
        tools.set_enabled(slug, on)
        if on:
            # dieselbe Seite noch einmal: jetzt mit den Zugängen, die das Tool braucht
            return redirect(url_for(".tool", slug=slug, w=1 if wizard else None))
        if wizard:
            return redirect(_wizard(("tool", slug))["next"])
        flash(f"{t.name} ist ausgeschaltet. Die Daten bleiben erhalten.", "ok")
        return redirect(url_for(".tools"))
    st = tools.state()
    return render_template("setup/tool.html", t=t, on=tools.is_enabled(slug, st), known=slug in st["known"] or st["auto"],
                           wiz=_wizard(("tool", slug)) if wizard else None, acc=access(t), cfg=integrations.config(),
                           back=url_for(".tool", slug=slug, w=1 if wizard else None))


@bp.route("/fertig", methods=["GET", "POST"])
def done():
    if request.method == "POST":
        tools.set_setup_done()
        return redirect(url_for("home"))
    st = tools.state()
    on = [(t, access(t)) for t in tools.setup_order() if tools.is_enabled(t.slug, st)]
    off = [t for t in tools.setup_order() if not tools.is_enabled(t.slug, st)]
    return render_template("setup/done.html", wiz=_wizard(("done", "")), on=on, off=off,
                           notify_ok=integrations.configured("notify"), family_pw=auth.family_enabled())


@bp.route("/spaeter", methods=["POST"])
def later():
    """Assistent beiseitelegen: Die Übersicht leitet nicht mehr hierher. Alles bleibt unter Einstellungen → Tools erreichbar."""
    tools.set_setup_done()
    return redirect(url_for("home"))


@bp.route("/neu", methods=["POST"])
def again():
    tools.set_setup_done(False)
    return redirect(url_for(".start"))


@bp.route("/tools", endpoint="tools")
def overview():
    st = tools.state()
    groups = [(g, [(t, tools.is_enabled(t.slug, st), access(t)["missing"], t.slug not in st["known"] and not st["auto"])
                   for t in items]) for g, items in tools.nav_groups(only_enabled=False)]
    return render_template("setup/tools.html", groups=groups, n_on=len(tools.enabled_tools()), n_all=len(tools.TOOLS))
