"""Schlanke Inline-SVG-Liniendiagramme (eine Reihe pro Diagramm, eine Achse).

Gestaltung nach den Dataviz-Regeln: 2-px-Linie, zurückhaltendes Raster,
optionale gestrichelte Referenzlinie (z. B. gebuchte Geschwindigkeit),
Hover per großem, unsichtbarem Trefferbereich mit Tooltip (<title>) je Punkt.
Farben kommen aus CSS-Variablen, damit Hell/Dunkel stimmt.
"""

from __future__ import annotations

from datetime import datetime

from markupsafe import Markup, escape

W, H, PAD_L, PAD_R, PAD_T, PAD_B = 640, 170, 44, 12, 12, 24


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1
    for step in (1, 2, 2.5, 5, 10):
        m = step * 10 ** (len(str(int(v))) - 1)
        if m >= v:
            return m
    return v


def line_chart(points: list[tuple[int, float | None]], unit: str, ref: float | None = None,
               ref_label: str = "", fmt: str = "{:.0f}") -> Markup:
    """points: [(unix_ts, wert|None)] – None = Messung fehlgeschlagen (Lücke + Markierung)."""
    pts = [(t, v) for t, v in points if t]
    vals = [v for _, v in pts if v is not None]
    if len(vals) < 2:
        return Markup('<p class="muted small">Noch zu wenige Messungen für ein Diagramm.</p>')
    t0, t1 = pts[0][0], pts[-1][0]
    vmax = _nice_max(max(vals + ([ref] if ref else [])) * 1.08)
    iw, ih = W - PAD_L - PAD_R, H - PAD_T - PAD_B
    x = lambda t: PAD_L + (t - t0) / max(t1 - t0, 1) * iw  # noqa: E731
    y = lambda v: PAD_T + ih - v / vmax * ih  # noqa: E731

    parts = [f'<svg class="chart" viewBox="0 0 {W} {H}" role="img" aria-label="Verlauf in {escape(unit)}">']
    for i in range(5):  # Raster + y-Beschriftung
        v = vmax * i / 4
        yy = y(v)
        parts.append(f'<line class="grid" x1="{PAD_L}" x2="{W - PAD_R}" y1="{yy:.1f}" y2="{yy:.1f}"/>')
        parts.append(f'<text class="axis" x="{PAD_L - 6}" y="{yy + 4:.1f}" text-anchor="end">{fmt.format(v)}</text>')
    for frac in (0, 0.5, 1):  # x-Beschriftung
        t = t0 + (t1 - t0) * frac
        anchor = {0: "start", 0.5: "middle", 1: "end"}[frac]
        parts.append(f'<text class="axis" x="{x(t):.1f}" y="{H - 6}" text-anchor="{anchor}">'
                     f'{datetime.fromtimestamp(t):%d.%m. %H:%M}</text>')
    if ref:
        parts.append(f'<line class="ref" x1="{PAD_L}" x2="{W - PAD_R}" y1="{y(ref):.1f}" y2="{y(ref):.1f}"/>')
        parts.append(f'<text class="axis ref-label" x="{W - PAD_R}" y="{y(ref) - 5:.1f}" text-anchor="end">'
                     f'{escape(ref_label)}</text>')
    # Linie in Segmenten (Lücken bei Fehlmessungen)
    seg = []
    for t, v in pts + [(None, None)]:
        if v is None:
            if len(seg) > 1:
                parts.append('<polyline class="line" points="' + " ".join(f"{x(a):.1f},{y(b):.1f}" for a, b in seg) + '"/>')
            elif len(seg) == 1:
                parts.append(f'<circle class="dotm" cx="{x(seg[0][0]):.1f}" cy="{y(seg[0][1]):.1f}" r="3"/>')
            seg = []
        else:
            seg.append((t, v))
    for t, v in pts:  # Hover-Ziele
        label = f"{datetime.fromtimestamp(t):%d.%m.%Y %H:%M} – " + (f"{fmt.format(v)} {unit}" if v is not None else "Messung fehlgeschlagen")
        cy = y(v) if v is not None else PAD_T + ih
        cls = "hit" if v is not None else "hit fail"
        parts.append(f'<g class="{cls}"><circle cx="{x(t):.1f}" cy="{cy:.1f}" r="9"/>'
                     f'<circle class="mk" cx="{x(t):.1f}" cy="{cy:.1f}" r="4"/><title>{escape(label)}</title></g>')
    parts.append("</svg>")
    return Markup("".join(parts))
