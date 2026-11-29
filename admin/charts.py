"""Tiny server-side SVG charts. No JS library and no inline styles, so the admin page CSP stays strict.
Colours come from admin.css classes; text (axis labels, centre figure) is HTML placed around the SVG so it
never shrinks below the legibility floor when the chart scales."""
import math

from markupsafe import Markup, escape


def _points(values, w, h, pad=2):
    top = max(values) if values and max(values) > 0 else 1
    step = w / max(1, len(values) - 1)
    return [(i * step, h - pad - (v / top) * (h - 2 * pad)) for i, v in enumerate(values)]


def _line_and_area(values, w, h):
    pts = _points(values, w, h)
    line = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    return line, f"0,{h} {line} {w},{h}"


def sparkline(values, w=120, h=34):
    line, area = _line_and_area(values, w, h)
    return Markup(f'<svg class="spark" viewBox="0 0 {w} {h}" preserveAspectRatio="none" aria-hidden="true" '
                  f'focusable="false"><polygon class="area" points="{area}"/><polyline class="line" points="{line}"/></svg>')


def area_chart(values, label, w=600, h=170):
    line, area = _line_and_area(values, w, h)
    grid = "".join(f'<line class="grid" x1="0" x2="{w}" y1="{y:.1f}" y2="{y:.1f}"/>'
                   for y in (1, h * 0.25, h * 0.5, h * 0.75, h - 1))
    return Markup(f'<svg class="chart" viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" '
                  f'aria-label="{escape(label)}">{grid}<polygon class="area" points="{area}"/>'
                  f'<polyline class="line" points="{line}"/></svg>')


def donut(values, r=40, width=14):
    """Ring split into segments (classes seg-0, seg-1, ...). An empty or all-zero list draws just the track."""
    total = sum(values)
    circ = 2 * math.pi * r
    parts, used = [], 0.0
    if total > 0:
        for i, v in enumerate(values):
            length = v / total * circ
            shown = max(length - (0.6 if len(values) > 1 else 0), 0)     # hairline gap between segments only
            parts.append(f'<circle class="seg seg-{i}" cx="50" cy="50" r="{r}" stroke-width="{width}" '
                         f'stroke-dasharray="{shown:.2f} {circ - shown:.2f}" '
                         f'stroke-dashoffset="{-used:.2f}"/>')
            used += length
    return Markup(f'<svg viewBox="0 0 100 100" aria-hidden="true" focusable="false">'
                  f'<g transform="rotate(-90 50 50)"><circle class="track" cx="50" cy="50" r="{r}" '
                  f'stroke-width="{width}"/>{"".join(parts)}</g></svg>')