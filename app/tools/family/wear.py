"""Anzieh-Hinweis: was die Kinder draußen brauchen – aus der Stundenvorhersage
(gefühlte Temperatur, Regen, Schnee, Wind, UV). Abends gilt der Hinweis schon für morgen."""

from __future__ import annotations

from datetime import date, datetime, timedelta

DAY_FROM, DAY_TO = 7, 18     # in diesen Stunden sind die Kinder draußen
SWITCH_AT = 17               # ab dieser Stunde zählt morgen (Sachen am Abend rauslegen)
MAX_THINGS = 4


def _de(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def hint(hourly: dict | None, now: datetime | None = None, day: date | None = None) -> dict | None:
    """{"day": "Heute"|"Morgen", "things": [{"icon", "text"}], "why": "…"} oder None ohne Vorhersage.
    Ohne `day` gilt heute, abends morgen; mit `day` genau dieser Tag (heute: nur die Stunden, die noch kommen)."""
    if not hourly or not hourly.get("time"):
        return None
    now = now or datetime.now()
    if day is None:
        day = now.date() + timedelta(days=1 if now.hour >= SWITCH_AT else 0)
    tomorrow = day != now.date()
    target = day.isoformat()
    first = DAY_FROM if tomorrow else max(DAY_FROM, now.hour)
    idx = [i for i, t in enumerate(hourly["time"]) if t[:10] == target and first <= int(t[11:13]) <= DAY_TO]

    def vals(key: str) -> list[float]:
        col = hourly.get(key) or []
        return [col[i] for i in idx if i < len(col) and col[i] is not None]

    feels = vals("feels")
    if not feels:
        return None
    lo, hi = min(feels), max(feels)
    rain_p, rain, snow = max(vals("rain_prob"), default=0), sum(vals("rain")), sum(vals("snow"))
    wind, uv = max(vals("wind"), default=0), max(vals("uv"), default=0)

    snowy = snow >= 0.5
    showers = not snowy and lo > 1 and (rain_p >= 40 or rain >= 0.5)       # es kann nass werden
    wet = showers and ((rain_p >= 60 and rain >= 1) or rain >= 3)           # es wird richtig nass
    things: list[dict] = []

    def add(icon: str, text: str) -> None:
        things.append({"icon": icon, "text": text})

    if snowy:
        add("jacket", "Schneeanzug")
    elif lo < 4:
        add("jacket", "Winterjacke")
    elif lo < 10:
        add("jacket", "Warme Jacke")
    elif lo < 15:
        add("jacket", "Regenjacke" if showers and not wet else "Übergangsjacke")
    elif lo < 19:
        if hi >= 24:                                   # kühler Morgen, warmer Nachmittag
            add("shirt", "T-Shirt")
            add("jacket", "Dünne Jacke")
        else:
            add("shirt", "Pulli")
    else:
        add("shirt", "Kurze Sachen" if hi >= 25 else "T-Shirt")
    if wet:
        add("boot", "Matschsachen")
    elif showers and lo < 10:
        add("boot", "Gummistiefel")
    elif showers and lo >= 15:
        add("jacket", "Regenjacke")
    if lo < 8 or (wind >= 35 and lo < 13):
        add("beanie", "Mütze")
    if lo < 3:
        add("mitten", "Handschuhe")
    if hi - lo >= 9 and lo < 15 and hi >= 17:
        add("layers", "Zwiebellook")
    if uv >= 6:
        add("sunhat", "Sonnenhut")
    if uv >= 3:
        add("tube", "Sonnencreme")

    hours = f"{first}–{DAY_TO} Uhr" if first < DAY_TO else f"{DAY_TO} Uhr"
    why = [f"gefühlt {round(lo)}°" if round(lo) == round(hi) else f"gefühlt {round(lo)}° bis {round(hi)}°"]
    if snowy:
        why.append(f"Schnee {_de(snow)} cm")
    elif rain_p >= 20 or rain >= 0.1:
        why.append(f"Regen {round(rain_p)} %" + (f" ({_de(rain)} mm)" if rain >= 0.1 else ""))
    if wind >= 25:
        why.append(f"Wind bis {round(wind)} km/h")
    if uv >= 3:
        why.append(f"UV {round(uv)}")
    label = "Morgen" if tomorrow else "Heute"
    return {"day": label, "things": things[:MAX_THINGS], "why": f"{label} {hours}: " + ", ".join(why)}
