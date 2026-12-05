"""Server-rendered SVG charts in Dakdot's style (dataviz method): thin columns (<= 24px) growing from one
baseline, 4px rounded top on the top segment only, a 2px surface gap between stacked segments, hairline
recessive gridlines, clean compact ticks. Series colours are CSS variables (the service tokens), so light and
dark mode each get their own validated steps. Templates: cotton/chart/stacked.html and cotton/chart/share.html."""
from decimal import Decimal
from math import floor, log10

WIDTH, HEIGHT = 1100, 300  # drawn near 1:1 on a desktop page, so 11px labels stay 11px
LEFT, RIGHT, TOP, BOTTOM = 48, 8, 12, 28
BAR_MAX, GAP, RADIUS = 24, 2, 4


def _nice_step(top, ticks=4):
    if top <= 0:
        return 1
    raw = top / ticks
    power = 10 ** floor(log10(raw))
    return next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw)


def compact(value):
    value = float(value)
    for limit, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(value) >= limit:
            text = f"{value / limit:.1f}".rstrip("0").rstrip(".")
            return f"{text}{suffix}"
    return f"{value:,.0f}"


def _column_path(x, y, w, h, rounded):
    """A rectangle; with `rounded`, its top corners are 4px arcs (the data end), the base stays square."""
    if not rounded or h < RADIUS:
        return f"M{x:.1f},{y + h:.1f}V{y:.1f}H{x + w:.1f}V{y + h:.1f}Z"
    r = min(RADIUS, w / 2)
    return (f"M{x:.1f},{y + h:.1f}V{y + r:.1f}Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f}H{x + w - r:.1f}"
            f"Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f}V{y + h:.1f}Z")


def stacked(labels, series):
    """labels: the x categories (e.g. months). series: [{"key", "name", "values": [number per label]}], in the
    fixed colour order; key names the colour (--color-service-<key>). Returns what the template draws."""
    totals = [sum(Decimal(s["values"][i] or 0) for s in series) for i in range(len(labels))]
    step = _nice_step(float(max(totals, default=0)))
    top = step * max(1, -(-float(max(totals, default=0)) // step))
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    slot = plot_w / max(1, len(labels))
    bar = min(BAR_MAX, slot * 0.55)
    scale = plot_h / top if top else 0
    columns = []
    for i, label in enumerate(labels):
        x = LEFT + slot * i + (slot - bar) / 2
        base = TOP + plot_h
        parts = [(s, Decimal(s["values"][i] or 0)) for s in series]
        shown = [(s, v) for s, v in parts if v > 0]
        segments = []
        for n, (s, value) in enumerate(shown):
            h = float(value) * scale
            y = base - h
            last = n == len(shown) - 1
            draw_h = h - (GAP if n > 0 and h > GAP else 0)  # a surface gap between segments; the first sits on the baseline
            # drawn from the top of its slot down, leaving the gap at its foot (above the segment below)
            segments.append({"key": s["key"], "path": _column_path(x, y, bar, max(draw_h, 0.5), last)})
            base = y
        columns.append({"label": label, "x": x + bar / 2, "segments": segments, "total": totals[i],
                        "hit_x": LEFT + slot * i, "hit_w": slot,
                        "rows": [{"name": s["name"], "key": s["key"], "value": v} for s, v in parts]})
    ticks = [{"y": TOP + plot_h - (step * n) * scale, "label": compact(step * n)}
             for n in range(int(round(top / step)) + 1)]
    return {"width": WIDTH, "height": HEIGHT, "columns": columns, "ticks": ticks, "left": LEFT,
            "right": WIDTH - RIGHT, "baseline": TOP + plot_h, "label_y": HEIGHT - 8,
            "series": series, "totals": totals}


def share(series):
    """One whole split into parts (a segmented bar): [{"key", "name", "value"}] -> parts with percent."""
    total = sum(Decimal(s["value"] or 0) for s in series)
    parts = [{**s, "percent": (Decimal(s["value"] or 0) * 100 / total) if total else 0} for s in series]
    return {"total": total, "parts": [p for p in parts if p["percent"] > 0], "all": parts}
