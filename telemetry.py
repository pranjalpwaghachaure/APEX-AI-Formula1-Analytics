"""Turn raw OpenF1 car_data rows into per-lap traces and lap comparisons.

NOTE: OpenF1 has no distance channel. Distance is *derived* by integrating speed over time
(trapezoid rule), then each trace is scaled to a common lap length for comparison. It is an
approximation and the UI says so.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import datetime


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def build_lap_trace(rows: list[dict], lap_start: str, lap_duration: float | None) -> dict | None:
    t0 = parse_ts(lap_start)
    pts = []
    for r in rows:
        try:
            t = (parse_ts(r["date"]) - t0).total_seconds()
        except (KeyError, ValueError):
            continue
        if t < 0 or (lap_duration and t > lap_duration + 0.5):
            continue
        pts.append((t, r))
    pts.sort(key=lambda p: p[0])
    if len(pts) < 5:
        return None
    t, dist, d = [], [], 0.0
    prev_t, prev_v = None, None
    out = {k: [] for k in ("speed", "throttle", "brake", "gear", "rpm", "drs")}
    for tt, r in pts:
        v = float(r.get("speed") or 0)
        if prev_t is not None:
            d += (v + prev_v) / 2 / 3.6 * (tt - prev_t)
        prev_t, prev_v = tt, v
        t.append(round(tt, 3))
        dist.append(round(d, 1))
        out["speed"].append(v)
        out["throttle"].append(float(r.get("throttle") or 0))
        out["brake"].append(1 if (r.get("brake") or 0) > 0 else 0)
        out["gear"].append(int(r.get("n_gear") or 0))
        out["rpm"].append(int(r.get("rpm") or 0))
        out["drs"].append(int(r.get("drs") or 0))
    return {"t": t, "distance": dist, "length_m": round(d, 1), **out,
            "samples": len(t), "distance_is_derived": True}


def _interp(xs: list[float], ys: list[float], x: float) -> float:
    i = bisect_left(xs, x)
    if i <= 0:
        return ys[0]
    if i >= len(xs):
        return ys[-1]
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 if x1 == x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def resample(trace: dict, grid: list[float], scale: float = 1.0) -> dict:
    xs = [d * scale for d in trace["distance"]]
    res = {"distance": grid, "time": [round(_interp(xs, trace["t"], g), 3) for g in grid]}
    for k in ("speed", "throttle", "gear", "rpm"):
        res[k] = [round(_interp(xs, trace[k], g), 2) for g in grid]
    res["brake"] = [1 if _interp(xs, trace["brake"], g) >= 0.5 else 0 for g in grid]
    return res


def compare_traces(a: dict, b: dict, points: int = 300) -> dict:
    """Align B onto A's length; delta > 0 means A is slower than B at that point."""
    length = a["length_m"]
    grid = [round(length * i / (points - 1), 1) for i in range(points)]
    ra = resample(a, grid)
    scale = length / b["length_m"] if b["length_m"] else 1.0
    rb = resample(b, grid, scale)
    delta = [round(x - y, 3) for x, y in zip(ra["time"], rb["time"])]
    return {"grid": grid, "a": ra, "b": rb, "delta": delta,
            "length_m": length, "distance_is_derived": True}
