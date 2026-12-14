import pytest

from apex import insights, sim, telemetry


# ---------- simulation ----------
def test_simulation_is_deterministic_for_same_seed():
    cfg = {**sim.default_config(), "runs": 20, "seed": 7}
    a, b = sim.run_simulation(cfg), sim.run_simulation(cfg)
    assert a["representative_run"]["classification"] == b["representative_run"]["classification"]
    assert a["aggregate"] == b["aggregate"]


def test_different_seed_changes_result():
    a = sim.run_simulation({**sim.default_config(), "runs": 30, "seed": 1})
    b = sim.run_simulation({**sim.default_config(), "runs": 30, "seed": 2})
    assert a["aggregate"] != b["aggregate"]


def test_classification_is_consistent_and_scored():
    r = sim.run_simulation({**sim.default_config(), "runs": 5})
    cls = r["representative_run"]["classification"]
    assert [c["position"] for c in cls] == list(range(1, len(cls) + 1))
    assert sum(c["points"] for c in cls) <= sum(sim.POINTS)
    fin = [c for c in cls if c["status"] == "Finished"]
    assert all(fin[i]["total_time"] <= fin[i + 1]["total_time"] for i in range(len(fin) - 1))
    assert r["label"] == "SIMULATED" and "not a trained" in r["model"]


def test_skill_matters_on_average():
    cfg = {**sim.default_config(), "runs": 150, "seed": 3, "sc_probability": 0,
           "drivers": [{"code": "HI", "skill": 95, "style": "balanced"}, {"code": "LO", "skill": 30, "style": "balanced"}]}
    agg = {a["code"]: a for a in sim.run_simulation(cfg)["aggregate"]}
    assert agg["HI"]["avg_position"] < agg["LO"]["avg_position"]


def test_wet_weather_is_slower_and_riskier():
    cfg = sim.validate({**sim.default_config(), "weather": "wet"})
    assert sim.WEATHER["wet"]["base"] > 0 and cfg["weather"] == "wet"


@pytest.mark.parametrize("patch", [{"laps": 2}, {"runs": 9999}, {"weather": "snow"}, {"base_lap": 10}, {"drivers": [{"code": "A"}]},
                                   {"drivers": [{"code": "A"}, {"code": "A"}]}, {"drivers": [{"code": "A"}, {"code": "B", "style": "x"}]},
                                   {"laps": "abc"}])
def test_validation_rejects_bad_config(patch):
    with pytest.raises(ValueError):
        sim.validate({**sim.default_config(), **patch})


# ---------- insights ----------
def laps(base, n=20, step=0.0, spread=0.0):
    return [{"lap_number": i, "lap_duration": None if i == 1 else base + step * i + (spread if i % 2 else -spread),
             "is_pit_out_lap": i == 1, "duration_sector_1": 20, "duration_sector_2": 30, "duration_sector_3": 25, "st_speed": 300}
            for i in range(1, n + 1)]


STINT = [{"stint_number": 1, "lap_start": 1, "lap_end": 20, "compound": "SOFT"}]


def test_clean_laps_drop_outliers_and_pit_laps():
    ls = laps(80)
    ls[5]["lap_duration"] = 120          # outlier
    ls[9]["is_pit_out_lap"] = True       # pit out
    c = insights.clean_laps(ls)
    nums = [l["lap_number"] for l in c]
    assert 6 not in nums and 10 not in nums and 9 not in nums and 1 not in nums   # lap 9 = in-lap


def test_faster_driver_wins_with_explanation():
    fast = insights.driver_stats(laps(80, step=0.01), STINT)
    slow = insights.driver_stats(laps(81, step=0.05, spread=0.3), STINT)
    out = insights.compare("FAS", "SLO", fast, slow)
    assert out["score"] > 0 and out["verdict"].startswith("FAS")
    assert out["confidence"] in {"medium", "high"} and "no trained ML" in out["model"]
    assert abs(sum(f["weight"] for f in out["factors"] if f["available"]) - 1) < 0.01
    assert all(f["explanation"] for f in out["factors"])


def test_identical_drivers_are_level_and_missing_data_is_handled():
    s = insights.driver_stats(laps(80), STINT)
    assert "level" in insights.compare("A", "B", s, s)["verdict"]
    empty = insights.driver_stats([], [])
    out = insights.compare("A", "B", empty, s)
    assert out["confidence"] == "low" and "Insufficient" in out["verdict"]


# ---------- telemetry ----------
def rows(n=330, v=200, dt=0.27):
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return t0.isoformat(), [{"date": (t0 + timedelta(seconds=i * dt)).isoformat(), "speed": v, "throttle": 100, "brake": 0, "n_gear": 7, "rpm": 10000, "drs": 0} for i in range(n)]


def test_distance_integration_matches_physics():
    start, r = rows()
    tr = telemetry.build_lap_trace(r, start, 89.0)
    expected = 200 / 3.6 * (329 * 0.27)
    assert abs(tr["length_m"] - expected) < 1 and tr["distance_is_derived"]


def test_too_few_samples_returns_none():
    start, r = rows(3)
    assert telemetry.build_lap_trace(r, start, 90) is None


def test_delta_sign_slower_driver_positive():
    s, ra = rows(n=360, v=180)          # A: slower, takes longer
    _, rb = rows(n=330, v=200)
    a, b = telemetry.build_lap_trace(ra, s, 100), telemetry.build_lap_trace(rb, s, 100)
    cmp = telemetry.compare_traces(a, b)
    assert cmp["delta"][0] == 0 and len(cmp["grid"]) == 300
    assert cmp["delta"][-1] == pytest.approx(359 * 0.27 - 329 * 0.27, abs=0.05)
    assert all(d >= -0.01 for d in cmp["delta"])
