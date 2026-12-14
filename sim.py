"""Simulation Lab: rule-based stochastic race simulator (Monte Carlo).

Everything here is SIMULATED. It is a hand-written model with explicit parameters
(skill, tyre wear, driving style, safety cars, incidents). It is NOT a trained AI model and
produces no real telemetry. Same seed + same config => identical results.
"""
from __future__ import annotations

import random
import statistics as st

MODEL_LABEL = "Rule-based stochastic simulation (not a trained AI model)"
POINTS = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1]

STYLES = {
    "aggressive":   {"pace": -0.15, "deg": 1.25, "risk": 0.0035, "desc": "Faster per lap, heavier tyre wear, highest incident risk."},
    "balanced":     {"pace": 0.0,   "deg": 1.0,  "risk": 0.0015, "desc": "Neutral pace, wear and risk."},
    "conservative": {"pace": 0.12,  "deg": 0.9,  "risk": 0.0006, "desc": "Slower, safest, gentle on tyres."},
    "tyre_saver":   {"pace": 0.08,  "deg": 0.7,  "risk": 0.0010, "desc": "Long stints, low degradation, modest pace cost."},
}
# compound: (pace offset s, linear deg s/lap, quadratic deg, life in laps)
COMPOUNDS = {"SOFT": (-0.6, 0.060, 0.0025, 14), "MEDIUM": (0.0, 0.035, 0.0012, 24), "HARD": (0.5, 0.020, 0.0006, 36)}
CLIFF_PENALTY = 0.15   # extra s per lap beyond tyre life
WEATHER = {"dry": {"base": 0.0, "deg": 1.0, "risk": 1.0, "noise": 1.0},
           "mixed": {"base": 3.0, "deg": 0.8, "risk": 1.5, "noise": 1.5},
           "wet": {"base": 9.0, "deg": 0.5, "risk": 2.2, "noise": 2.0}}

DEFAULT_DRIVERS = [  # fictional drivers - no real-world ratings are implied
    ("ALP", "Alpha", "Team Red", 88, "aggressive"), ("BRV", "Bravo", "Team Red", 82, "balanced"),
    ("CHL", "Charlie", "Team Blue", 85, "balanced"), ("DLT", "Delta", "Team Blue", 78, "tyre_saver"),
    ("ECH", "Echo", "Team Green", 80, "aggressive"), ("FOX", "Foxtrot", "Team Green", 74, "conservative"),
    ("GLF", "Golf", "Team Gold", 72, "balanced"), ("HTL", "Hotel", "Team Gold", 69, "tyre_saver"),
    ("IND", "India", "Team Mono", 66, "aggressive"), ("JLT", "Juliet", "Team Mono", 62, "conservative"),
]


def default_config() -> dict:
    return {"laps": 30, "base_lap": 90.0, "pit_loss": 21.0, "weather": "dry", "sc_probability": 0.35,
            "runs": 100, "seed": 42,
            "drivers": [{"code": c, "name": n, "team": t, "skill": s, "style": y} for c, n, t, s, y in DEFAULT_DRIVERS]}


def validate(cfg: dict) -> dict:
    c = default_config()
    c.update({k: v for k, v in cfg.items() if k in c})
    try:
        c["laps"] = int(c["laps"]); c["runs"] = int(c["runs"]); c["seed"] = int(c["seed"])
        c["base_lap"] = float(c["base_lap"]); c["pit_loss"] = float(c["pit_loss"])
        c["sc_probability"] = float(c["sc_probability"])
    except (TypeError, ValueError) as e:
        raise ValueError(f"Invalid numeric setting: {e}")
    if not 5 <= c["laps"] <= 78: raise ValueError("laps must be 5-78")
    if not 1 <= c["runs"] <= 500: raise ValueError("runs must be 1-500")
    if not 55 <= c["base_lap"] <= 130: raise ValueError("base_lap must be 55-130 seconds")
    if not 10 <= c["pit_loss"] <= 40: raise ValueError("pit_loss must be 10-40 seconds")
    if not 0 <= c["sc_probability"] <= 1: raise ValueError("sc_probability must be 0-1")
    if c["weather"] not in WEATHER: raise ValueError("weather must be dry, mixed or wet")
    ds = c["drivers"]
    if not isinstance(ds, list) or not 2 <= len(ds) <= 22: raise ValueError("need 2-22 drivers")
    seen, clean = set(), []
    for d in ds:
        code = str(d.get("code", "")).strip().upper()[:4]
        if not code or code in seen: raise ValueError(f"driver code missing or duplicated: '{code}'")
        seen.add(code)
        style = d.get("style", "balanced")
        if style not in STYLES: raise ValueError(f"unknown driving style '{style}'")
        try: skill = float(d.get("skill", 50))
        except (TypeError, ValueError): raise ValueError(f"invalid skill for {code}")
        clean.append({"code": code, "name": str(d.get("name") or code)[:24], "team": str(d.get("team") or "")[:24],
                      "skill": max(0.0, min(100.0, skill)), "style": style})
    c["drivers"] = clean
    return c


def _plan(style: str, laps: int, rng: random.Random):
    """Return list of (compound, stint_length_laps). Simple, explicit strategy rules."""
    j = lambda x: max(2, int(x + rng.randint(-3, 3)))
    short = laps <= 30
    if style == "aggressive":
        comps, splits = (["SOFT", "MEDIUM"], [0.40]) if short else (["SOFT", "MEDIUM", "SOFT"], [0.30, 0.65])
    elif style == "conservative":
        comps, splits = ["HARD", "MEDIUM"], [0.50]
    elif style == "tyre_saver":
        comps, splits = ["MEDIUM", "HARD"], [0.55]
    else:
        comps, splits = (["MEDIUM", "HARD"], [0.45]) if laps <= 55 else (["MEDIUM", "HARD", "MEDIUM"], [0.33, 0.66])
    marks = [0] + [min(laps - 2, j(laps * s)) for s in splits] + [laps]
    return [(comps[i], max(1, marks[i + 1] - marks[i])) for i in range(len(comps))]


def simulate_race(cfg: dict, rng: random.Random, detail: bool = False) -> dict:
    laps, w = cfg["laps"], WEATHER[cfg["weather"]]
    base = cfg["base_lap"] + w["base"]
    cars = []
    for d in cfg["drivers"]:
        s = STYLES[d["style"]]
        cars.append({"d": d, "cum": 0.0, "alive": True, "plan": _plan(d["style"], laps, rng), "stint": 0, "age": 0,
                     "pits": 0, "dnf_lap": None, "incidents": 0, "lap_times": [], "pos_hist": [], "best": 1e9,
                     "offset": (50 - d["skill"]) * 0.012 + s["pace"], "noise": 0.25 * (1.3 - d["skill"] / 100 * 0.6) * w["noise"]})
    sc_left, sc_start, events = 0, None, []
    if rng.random() < cfg["sc_probability"] and laps > 8:
        sc_start, sc_len = rng.randint(3, laps - 4), rng.randint(3, 5)
    else:
        sc_len = 0
    for lap in range(1, laps + 1):
        sc_now = sc_start is not None and sc_start <= lap < sc_start + sc_len
        if sc_now and lap == sc_start:
            events.append({"lap": lap, "type": "SAFETY_CAR", "text": f"Safety car deployed for {sc_len} laps"})
            run = sorted((c for c in cars if c["alive"]), key=lambda c: c["cum"])
            for i, c in enumerate(run):      # field bunches up behind the leader
                c["cum"] = run[0]["cum"] + i * 0.9
        raw = {}
        for c in cars:
            if not c["alive"]:
                continue
            d = c["d"]; s = STYLES[d["style"]]
            comp, stint_len = c["plan"][c["stint"]]
            off, lin, quad, life = COMPOUNDS[comp]
            age = c["age"]
            deg = (lin * age + quad * age * age) * s["deg"] * w["deg"]
            if age > life * (1.0 + (0.15 if d["style"] == "tyre_saver" else 0.0)):
                deg += CLIFF_PENALTY * (age - life)
            t = base + c["offset"] + off + deg - 0.03 * lap + rng.gauss(0, c["noise"])
            if sc_now:
                t = base * 1.4
            pit = False
            if c["age"] + 1 >= stint_len and c["stint"] < len(c["plan"]) - 1:
                pit = True
                t += cfg["pit_loss"] * (0.55 if sc_now else 1.0)
                c["pits"] += 1
                events.append({"lap": lap, "type": "PIT", "driver": d["code"],
                               "text": f"{d['code']} pits: {comp} -> {c['plan'][c['stint'] + 1][0]}"})
            risk = s["risk"] * w["risk"] * (1 + (60 - d["skill"]) / 100) * (0.5 if sc_now else 1.0)
            if rng.random() < max(0.0, risk):
                c["incidents"] += 1
                if rng.random() < 0.6:
                    c["alive"], c["dnf_lap"] = False, lap
                    events.append({"lap": lap, "type": "DNF", "driver": d["code"], "text": f"{d['code']} retires after an incident"})
                    if sc_start is None and rng.random() < 0.5 and lap < laps - 3:
                        sc_start, sc_len = lap + 1, rng.randint(3, 4)
                    continue
                loss = rng.uniform(8, 25)
                t += loss
                events.append({"lap": lap, "type": "SPIN", "driver": d["code"], "text": f"{d['code']} loses {loss:.0f}s in an incident"})
            raw[id(c)] = t
            c["cum"] += t
            c["lap_times"].append(round(t, 3))
            if not pit and not sc_now:
                c["best"] = min(c["best"], t)
            if pit:
                c["stint"] += 1; c["age"] = 0
            else:
                c["age"] += 1
        # dirty air: a car within 0.8s of the one ahead can't take time out of it unless clearly faster
        run = sorted((c for c in cars if c["alive"]), key=lambda c: c["cum"])
        if not sc_now:
            for i in range(1, len(run)):
                ahead, me = run[i - 1], run[i]
                if me["cum"] - ahead["cum"] < 0.8 and raw.get(id(me), 0) > raw.get(id(ahead), 0) - 0.4:
                    me["cum"] = ahead["cum"] + 0.5
        run = sorted((c for c in cars if c["alive"]), key=lambda c: c["cum"])
        if detail:
            order = {id(c): i + 1 for i, c in enumerate(run)}
            for c in cars:
                c["pos_hist"].append(order.get(id(c)))
    finished = sorted((c for c in cars if c["alive"]), key=lambda c: c["cum"])
    dnfs = sorted((c for c in cars if not c["alive"]), key=lambda c: -c["dnf_lap"])
    cls = []
    for i, c in enumerate(finished + dnfs):
        ok = c["alive"]
        cls.append({"position": i + 1, "code": c["d"]["code"], "name": c["d"]["name"], "team": c["d"]["team"],
                    "style": c["d"]["style"], "skill": c["d"]["skill"], "status": "Finished" if ok else f"DNF (lap {c['dnf_lap']})",
                    "total_time": round(c["cum"], 3) if ok else None,
                    "gap": round(c["cum"] - finished[0]["cum"], 3) if ok else None,
                    "points": POINTS[i] if ok and i < len(POINTS) else 0, "pit_stops": c["pits"],
                    "best_lap": round(c["best"], 3) if c["best"] < 1e8 else None, "incidents": c["incidents"]})
    res = {"classification": cls, "events": events if detail else []}
    if detail:
        res["lap_positions"] = {c["d"]["code"]: c["pos_hist"] for c in cars}
        res["lap_times"] = {c["d"]["code"]: c["lap_times"] for c in cars}
        res["strategies"] = {c["d"]["code"]: [{"compound": k, "laps": n} for k, n in c["plan"]] for c in cars}
    return res


def run_simulation(raw_cfg: dict) -> dict:
    cfg = validate(raw_cfg)
    rng = random.Random(cfg["seed"])
    rep = simulate_race(cfg, rng, detail=True)
    agg = {d["code"]: {"wins": 0, "podiums": 0, "points": [], "pos": [], "dnf": 0} for d in cfg["drivers"]}
    for _ in range(cfg["runs"]):
        r = simulate_race(cfg, random.Random(rng.random()))
        for row in r["classification"]:
            a = agg[row["code"]]
            a["pos"].append(row["position"]); a["points"].append(row["points"])
            a["wins"] += row["position"] == 1 and row["status"] == "Finished"
            a["podiums"] += row["position"] <= 3 and row["status"] == "Finished"
            a["dnf"] += row["status"] != "Finished"
    n = cfg["runs"]
    summary = sorted(({"code": k, "win_pct": round(100 * v["wins"] / n, 1), "podium_pct": round(100 * v["podiums"] / n, 1),
                       "avg_position": round(st.fmean(v["pos"]), 2), "avg_points": round(st.fmean(v["points"]), 2),
                       "dnf_pct": round(100 * v["dnf"] / n, 1)} for k, v in agg.items()),
                     key=lambda x: (-x["avg_points"], x["avg_position"]))
    return {"label": "SIMULATED", "model": MODEL_LABEL, "disclaimer": "Fictional data produced by a hand-written model. "
            "Not real telemetry and not a trained machine-learning model.", "config": cfg,
            "representative_run": rep, "aggregate": summary, "runs": n}
