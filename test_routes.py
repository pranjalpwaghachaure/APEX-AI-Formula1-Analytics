import pytest

from apex import create_app
from apex.openf1 import OpenF1Error
from tests.conftest import FakeOpenF1


@pytest.mark.parametrize("path", ["/race-control", "/telemetry", "/intelligence", "/replay", "/simulation", "/analytics"])
def test_all_six_pages_render(web, path):
    r = web.get(path)
    assert r.status_code == 200 and b"APEX" in r.data and b"/static/js/common.js" in r.data


def test_index_redirects_and_static_assets_exist(web):
    assert web.get("/").status_code == 302
    for f in ("css/apex.css", "js/common.js", "js/race_control.js", "js/telemetry.js", "js/intelligence.js",
              "js/replay.js", "js/simulation.js", "js/analytics.js"):
        assert web.get(f"/static/{f}").status_code == 200, f


def test_status_reports_free_mode(web):
    j = web.get("/api/status").get_json()
    assert j["openf1"]["live_available"] is False and j["replay_desktop"]["installed"] is False


def test_sessions_lists_only_started_and_validates_year(web):
    j = web.get("/api/sessions?year=2024").get_json()
    assert j["label"] == "HISTORICAL" and {s["name"] for s in j["sessions"]} == {"Race", "Qualifying"}
    assert web.get("/api/sessions?year=2019").status_code == 400


def test_live_mode_without_credentials_does_not_call_openf1(app, web):
    j = web.get("/api/race-control?mode=live&session_key=latest").get_json()
    assert j["available"] is False and j["label"] == "LIVE" and "account" in j["reason"]
    assert app.extensions["openf1"].log == []


def test_historical_race_control_leaderboard(web):
    j = web.get("/api/race-control?mode=historical&session_key=9000").get_json()
    assert j["label"] == "HISTORICAL" and j["session"]["status"] == "Finished"
    lb = j["leaderboard"]
    assert [r["code"] for r in lb] == ["VER", "NOR", "LEC"] and lb[1]["gap_to_leader"] == 3.4
    assert j["track_status"] == "CHEQUERED" and j["weather"]["air_temperature"] == 24 and lb[0]["compound"] == "MEDIUM"


def test_telemetry_single_and_compare_and_csv(web):
    j = web.get("/api/telemetry/lap?session_key=9000&spec=1:best").get_json()
    assert j["label"] == "HISTORICAL" and j["trace"]["samples"] > 100 and j["trace"]["distance_is_derived"]
    c = web.get("/api/telemetry/compare?session_key=9000&a=1:best&b=4:5").get_json()
    assert len(c["delta"]) == 300 and c["b_meta"]["lap"] == 5
    csv = web.get("/api/export/telemetry.csv?session_key=9000&spec=1:best")
    assert csv.mimetype == "text/csv" and csv.data.startswith(b"time_s,distance_m_derived")
    assert web.get("/api/telemetry/lap?session_key=9000&spec=bad").status_code == 400
    assert web.get("/api/telemetry/lap?session_key=9000&spec=1:99").status_code == 404


def test_insights_endpoint(web):
    j = web.get("/api/insights/compare?session_key=9000&a=1&b=4").get_json()
    assert {"verdict", "factors", "confidence", "model"} <= j.keys() and "no trained ML" in j["model"]
    assert web.get("/api/insights/compare?session_key=9000&a=1&b=1").status_code == 400
    assert web.get("/api/insights/compare?session_key=9000&a=1&b=999").status_code == 404


def test_analytics_exports_and_history(web):
    web.get("/api/analytics/session?session_key=9000")
    laps = web.get("/api/export/laps.csv?session_key=9000")
    assert laps.data.startswith(b"session_key,driver_number,driver,lap_number")
    assert web.get("/api/export/results.csv?session_key=9000").status_code == 200
    items = web.get("/api/history").get_json()["items"]
    assert items and items[0]["kind"] == "session_view" and items[0]["source"] == "historical"
    assert web.get("/api/export/history.csv").status_code == 200
    web.delete("/api/history")
    assert web.get("/api/history").get_json()["items"] == []


def test_simulation_run_persist_and_export(web):
    r = web.post("/api/sim/run", json={"laps": 12, "runs": 10, "seed": 5})
    j = r.get_json()
    assert r.status_code == 200 and j["label"] == "SIMULATED" and j["id"] >= 1
    csv = web.get(f"/api/export/simulation/{j['id']}.csv")
    assert csv.status_code == 200 and b"SIMULATED" in csv.data
    assert web.get(f"/api/export/simulation/{j['id']}/aggregate.csv").status_code == 200
    assert web.get("/api/export/simulation/9999.csv").status_code == 404
    assert web.post("/api/sim/run", json={"laps": 1}).status_code == 400
    assert web.post("/api/sim/run", data="x").status_code == 400
    h = web.get("/api/history?kind=simulation").get_json()["items"]
    assert h and h[0]["source"] == "simulated"


def test_sim_seed_from_history_is_labelled(web):
    j = web.get("/api/sim/seed?session_key=9000").get_json()
    assert "seeded from historical" in j["label"] and len(j["drivers"]) == 3


def test_browser_replay_data(web):
    j = web.get("/api/replay/data?session_key=9000&start_lap=1&end_lap=2").get_json()
    assert j["label"] == "HISTORICAL REPLAY" and len(j["drivers"]) == 3 and j["track"]
    assert j["drivers"][0]["points"][0][0] == 0
    assert web.get("/api/replay/data?session_key=9000&start_lap=1&end_lap=40").status_code == 400
    assert web.get("/api/replay/data?session_key=9000&start_lap=50&end_lap=51").status_code == 404


def test_desktop_launch_guards(web):
    assert web.post("/api/replay/desktop/launch", data="x").status_code == 403           # not JSON
    r = web.post("/api/replay/desktop/launch", json={"year": 2024, "round": 1}, environ_overrides={"REMOTE_ADDR": "8.8.8.8"})
    assert r.status_code == 403                                                           # not localhost
    r = web.post("/api/replay/desktop/launch", json={"year": 2024, "round": 1})
    assert r.status_code == 409 and "setup_replay.sh" in r.get_json()["error"]["message"]  # not installed


def test_upstream_errors_map_to_clear_json(tmp_path):
    class Boom(FakeOpenF1):
        def get(self, *a, **k):
            raise OpenF1Error("forbidden", "Access forbidden (403).", 403)
    app = create_app({"TESTING": True, "DB_PATH": ":memory:", "REPLAY_DIR": str(tmp_path)}, client=Boom())
    r = app.test_client().get("/api/sessions?year=2024")
    j = r.get_json()
    assert r.status_code == 403 and j["error"]["kind"] == "forbidden" and j["error"]["upstream"] == "OpenF1"
