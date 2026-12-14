"""Driver Intelligence: transparent, rule-based statistical comparison of two drivers.

This is NOT a trained machine-learning model. Every number is computed from real OpenF1
lap/stint data in the selected session, and every score contribution is shown so the
verdict can be audited. Sample size drives a confidence label.
"""
from __future__ import annotations

import statistics as st

MODEL_LABEL = "Rule-based statistical comparison (no trained ML model)"

# factor: (label, weight, scale at which the advantage saturates, unit, lower_is_better)
FACTORS = {
    "pace":        ("Race pace (median clean lap)", 0.35, 0.50, "s", True),
    "peak":        ("Peak pace (best lap)",           0.20, 0.40, "s", True),
    "consistency": ("Consistency (lap-time spread)", 0.20, 0.30, "s", True),
    "top_speed":   ("Straight-line speed",            0.10, 5.0,  "km/h", False),
    "tyre":        ("Tyre degradation per lap",       0.15, 0.05, "s/lap", True),
}


def _slope(xs, ys):
    n = len(xs)
    if n < 5:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    return None if den == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def clean_laps(laps: list[dict]) -> list[dict]:
    """Drop lap 1, pit-out laps, pit-in laps and slow outliers (>107% of the driver's best)."""
    by_n = {l["lap_number"]: l for l in laps if l.get("lap_number")}
    ok = []
    for l in laps:
        n, d = l.get("lap_number"), l.get("lap_duration")
        if not n or n == 1 or not d or l.get("is_pit_out_lap"):
            continue
        if by_n.get(n + 1, {}).get("is_pit_out_lap"):   # in-lap
            continue
        ok.append(l)
    if not ok:
        return []
    best = min(l["lap_duration"] for l in ok)
    return [l for l in ok if l["lap_duration"] <= best * 1.07]


def driver_stats(laps: list[dict], stints: list[dict]) -> dict:
    clean = clean_laps(laps)
    times = [l["lap_duration"] for l in clean]
    out = {"laps_total": len(laps), "clean_laps": len(times)}
    if not times:
        return out
    out.update(best=min(times), median=st.median(times), mean=st.fmean(times),
               stdev=st.pstdev(times) if len(times) > 1 else 0.0)
    out["sector_best"] = [
        min((l[f"duration_sector_{i}"] for l in laps if l.get(f"duration_sector_{i}")), default=None)
        for i in (1, 2, 3)]
    speeds = [l["st_speed"] for l in laps if l.get("st_speed")]
    out["top_speed"] = max(speeds) if speeds else None
    # tyre degradation: slope of lap time vs lap number within each stint (>=5 clean laps)
    slopes, detail = [], []
    cl = {l["lap_number"]: l["lap_duration"] for l in clean}
    for s in stints:
        ns = [n for n in range(s.get("lap_start") or 0, (s.get("lap_end") or 0) + 1) if n in cl]
        sl = _slope(ns, [cl[n] for n in ns])
        if sl is not None:
            slopes.append((sl, len(ns)))
            detail.append({"stint": s.get("stint_number"), "compound": s.get("compound"),
                           "laps": len(ns), "slope_s_per_lap": round(sl, 4)})
    out["tyre_slope"] = (sum(s * n for s, n in slopes) / sum(n for _, n in slopes)) if slopes else None
    out["stint_detail"] = detail
    out["stints"] = [{"stint": s.get("stint_number"), "compound": s.get("compound"),
                      "lap_start": s.get("lap_start"), "lap_end": s.get("lap_end")} for s in stints]
    return out


def compare(a_name: str, b_name: str, a: dict, b: dict) -> dict:
    values = {"pace": ("median",), "peak": ("best",), "consistency": ("stdev",),
              "top_speed": ("top_speed",), "tyre": ("tyre_slope",)}
    rows, usable_w = [], 0.0
    for key, (label, w, scale, unit, lower_better) in FACTORS.items():
        va, vb = a.get(values[key][0]), b.get(values[key][0])
        if va is None or vb is None:
            rows.append({"factor": key, "label": label, "available": False,
                         "explanation": "Not enough data in this session to evaluate."})
            continue
        diff = vb - va if lower_better else va - vb      # >0 => A better
        adv = max(-1.0, min(1.0, diff / scale))
        usable_w += w
        better = a_name if diff > 0 else b_name
        mag = abs(diff)
        rows.append({"factor": key, "label": label, "available": True, "weight": w,
                     "a": round(va, 3), "b": round(vb, 3), "unit": unit,
                     "difference": round(mag, 3), "advantage": round(adv, 3),
                     "better": None if mag < 1e-9 else better, "raw_weight": w,
                     "explanation": _explain(key, a_name, b_name, va, vb, diff, unit)})
    score = 0.0
    for r in rows:
        if r["available"]:
            r["weight"] = round(r["raw_weight"] / usable_w, 3) if usable_w else 0
            r["contribution"] = round(r["advantage"] * r["weight"], 4)
            score += r["contribution"]
        r.pop("raw_weight", None)
    n = min(a.get("clean_laps", 0), b.get("clean_laps", 0))
    conf = "high" if n >= 25 else "medium" if n >= 12 else "low"
    if usable_w == 0:
        verdict = "Insufficient data to compare these drivers in this session."
    elif abs(score) < 0.05:
        verdict = f"{a_name} and {b_name} are effectively level in this session."
    else:
        w, l = (a_name, b_name) if score > 0 else (b_name, a_name)
        verdict = f"{w} had the stronger overall performance than {l} (score {abs(score):.2f} on a 0-1 scale)."
    return {"model": MODEL_LABEL, "label": "HISTORICAL ANALYSIS", "a": a_name, "b": b_name,
            "score": round(score, 4), "verdict": verdict, "confidence": conf,
            "confidence_note": f"Based on {n} clean laps for the driver with fewer samples.",
            "factors": rows, "stats": {a_name: a, b_name: b}}


def _explain(key, a, b, va, vb, diff, unit):
    if abs(diff) < 1e-9:
        return "Identical on this measure."
    w, l = (a, b) if diff > 0 else (b, a)
    d = f"{abs(diff):.3f} {unit}"
    return {
        "pace": f"{w}'s median clean lap was {d} quicker than {l}'s.",
        "peak": f"{w}'s best lap was {d} faster than {l}'s.",
        "consistency": f"{w}'s clean laps varied by {d} less (std-dev) than {l}'s.",
        "top_speed": f"{w} recorded a {d} higher speed-trap reading than {l}.",
        "tyre": f"{w}'s lap times degraded {d} slower per lap than {l}'s within stints "
                "(raw slope - includes fuel-burn effect, so compare like with like).",
    }[key]
