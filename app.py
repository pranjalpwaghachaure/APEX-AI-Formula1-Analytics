"""APEX AI - Flask application factory, pages and JSON API."""
from __future__ import annotations

import csv
import io
import statistics as st
import time
from datetime import datetime, timedelta, timezone

from flask import Flask, Response, jsonify, redirect, render_template, request, url_for

from config import Config
from . import insights, replay, sim, telemetry
from .openf1 import OpenF1Client, OpenF1Error
from .store import Store

PAGES = [("race_control", "/race-control", "Race Control", "LIVE / HISTORICAL"),
         ("telemetry", "/telemetry", "Telemetry Lab", "HISTORICAL"),
         ("intelligence", "/intelligence", "Driver Intelligence", "HISTORICAL"),
         ("replay", "/replay", "Race Replay", "HISTORICAL"),
         ("simulation", "/simulation", "Simulation Lab", "SIMULATED"),
         ("analytics", "/analytics", "Analytics & History", "HISTORICAL")]

HTTP_FOR_KIND = {"auth": 401, "forbidden": 403, "rate_limit": 429, "bad_request": 400,
                 "server": 502, "network": 503, "not_found": 404}


def create_app(overrides: dict | None = None, client: OpenF1Client | None = None) -> Flask:
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    app.config.from_object(Config)
    app.config.update(overrides or {})
    cfg = app.config
    app.extensions["openf1"] = client or OpenF1Client(cfg["OPENF1_USERNAME"], cfg["OPENF1_PASSWORD"],
                                                      cfg["OPENF1_MIN_INTERVAL"], cfg["OPENF1_TIMEOUT"])
    app.extensions["store"] = Store(cfg["DB_PATH"])
    f1 = lambda: app.extensions["openf1"]
    store = lambda: app.extensions["store"]

    # ------------------------------------------------------------------ errors
    @app.errorhandler(OpenF1Error)
    def _upstream(e: OpenF1Error):
        resp = jsonify({"error": {**e.to_dict(), "upstream": "OpenF1"}})
        resp.status_code = HTTP_FOR_KIND.get(e.kind, 502)
        if e.retry_after:
            resp.headers["Retry-After"] = str(int(e.retry_after))
        return resp

    @app.errorhandler(ValueError)
    def _bad(e):
        return jsonify({"error": {"kind": "bad_request", "message": str(e)}}), 400

    @app.errorhandler(LookupError)
    def _missing(e):
        return jsonify({"error": {"kind": "not_found", "message": str(e.args[0] if e.args else e)}}), 404

    @app.errorhandler(FileNotFoundError)
    def _nf(e):
        return jsonify({"error": {"kind": "setup_required", "message": str(e)}}), 409

    @app.context_processor
    def _ctx():
        return {"pages": PAGES, "year": datetime.now().year}

    # ------------------------------------------------------------------ pages
    @app.get("/")
    def index():
        return redirect(url_for("page_race_control"))

    for key, path, title, badge in PAGES:
        def make(key=key, title=title, badge=badge):
            def view():
                return render_template(f"{key}.html", active=key, title=title, badge=badge)
            view.__name__ = f"page_{key}"
            return view
        app.add_url_rule(path, f"page_{key}", make())

    # ------------------------------------------------------------------ helpers
    def to_int(name, required=True):
        v = request.args.get(name)
        if v in (None, ""):
            if required:
                raise ValueError(f"Missing query parameter '{name}'.")
            return None
        try:
            return int(v)
        except ValueError:
            raise ValueError(f"'{name}' must be an integer.")

    def latest_by(rows, key="driver_number", dk="date"):
        out = {}
        for r in rows:
            k = r.get(key)
            if k is None:
                continue
            if k not in out or str(r.get(dk, "")) >= str(out[k].get(dk, "")):
                out[k] = r
        return out

    def drivers_map(sk):
        rows = f1().get("drivers", {"session_key": sk}, ttl=3600)
        return {d["driver_number"]: d for d in rows}

    def csv_response(rows, filename):
        rows = list(rows)
        fields = []
        for r in rows:
            for k in r:
                if k not in fields:
                    fields.append(k)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if v is None else v) for k, v in r.items()})
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    def driver_laps(sk, dn):
        return f1().get("laps", {"session_key": sk, "driver_number": dn}, ttl=3600)

    # ------------------------------------------------------------------ status
    @app.get("/api/status")
    def api_status():
        c = f1()
        return jsonify({"openf1": {"credentials_configured": c.has_credentials, "authenticated": c.authenticated,
                                   "live_available": c.has_credentials, "stats": c.stats},
                        "replay_desktop": replay.desktop_status(cfg["REPLAY_DIR"]),
                        "server_time": datetime.now(timezone.utc).isoformat()})

    @app.get("/api/openf1/probe")
    def api_probe():
        """Diagnose 403s: one raw request, no retries, returns status/headers/body snippet."""
        return jsonify(f1().probe(request.args.get("endpoint", "sessions")))

    # ------------------------------------------------------------------ sessions
    @app.get("/api/sessions")
    def api_sessions():
        year = to_int("year", required=False) or datetime.now().year
        if year < 2023:
            raise ValueError("OpenF1 historical data starts in 2023.")
        params = {"year": year}
        if request.args.get("session_name"):
            params["session_name"] = request.args["session_name"]
        rows = f1().get("sessions", params, ttl=600)
        now = datetime.now(timezone.utc)
        out = []
        for s in rows:
            if s.get("is_cancelled"):
                continue
            started = telemetry.parse_ts(s["date_start"]) <= now
            out.append({"session_key": s["session_key"], "meeting_key": s.get("meeting_key"),
                        "name": s.get("session_name"), "type": s.get("session_type"), "year": s.get("year"),
                        "country": s.get("country_name"), "location": s.get("location"),
                        "circuit": s.get("circuit_short_name"), "date_start": s.get("date_start"),
                        "date_end": s.get("date_end"), "started": started})
        out.sort(key=lambda s: s["date_start"] or "", reverse=True)
        return jsonify({"label": "HISTORICAL", "sessions": [s for s in out if s["started"]]})

    @app.get("/api/session/<int:sk>/drivers")
    def api_drivers(sk):
        return jsonify([{"number": n, "code": d.get("name_acronym"), "name": d.get("full_name"),
                         "team": d.get("team_name"), "color": "#" + (d.get("team_colour") or "888888")}
                        for n, d in sorted(drivers_map(sk).items())])

    # ------------------------------------------------------------------ race control
    @app.get("/api/race-control")
    def api_race_control():
        mode = request.args.get("mode", "historical")
        key = request.args.get("session_key", "latest")
        live = mode == "live"
        c = f1()
        if live and not c.has_credentials:
            return jsonify({"label": "LIVE", "available": False, "reason":
                            "Live data needs an authenticated OpenF1 account (sponsor access). Add OPENF1_USERNAME/"
                            "OPENF1_PASSWORD to .env, or switch to Historical mode (free, 2023+)."})
        if key != "latest":
            key = int(key)
        sess = c.get("sessions", {"session_key": key}, ttl=5 if live else 3600)
        if not sess:
            raise LookupError("Session not found.")
        s = sess[-1]
        sk = s["session_key"]
        now = datetime.now(timezone.utc)
        t0, t1 = telemetry.parse_ts(s["date_start"]), telemetry.parse_ts(s["date_end"])
        status = "Scheduled" if now < t0 else "In progress" if now <= t1 else "Finished"
        ttl = 4 if live else 3600
        drivers = drivers_map(sk)
        if live and status == "In progress":
            since = (now - timedelta(minutes=20)).isoformat()
            pos = c.get("position", {"session_key": sk, "date": (">=", since)}, ttl=ttl)
        else:
            pos = c.get("position", {"session_key": sk}, ttl=ttl)
        pos_by = latest_by(pos)
        result = {r["driver_number"]: r for r in c.get("session_result", {"session_key": sk}, ttl=ttl)} if status == "Finished" else {}
        laps = c.get("laps", {"session_key": sk}, ttl=ttl)
        last_lap, best_lap, lap_count = {}, {}, {}
        for l in laps:
            n, d = l["driver_number"], l.get("lap_duration")
            lap_count[n] = max(lap_count.get(n, 0), l.get("lap_number") or 0)
            if d:
                if l.get("lap_number", 0) >= last_lap.get(n, (0, 0))[0]:
                    last_lap[n] = (l.get("lap_number", 0), d)
                best_lap[n] = min(best_lap.get(n, 1e9), d)
        stints = latest_by(c.get("stints", {"session_key": sk}, ttl=ttl), dk="stint_number")
        intervals = {}
        if live and status == "In progress" and s.get("session_type") == "Race":
            since = (now - timedelta(seconds=45)).isoformat()
            intervals = latest_by(c.get("intervals", {"session_key": sk, "date": (">=", since)}, ttl=ttl))
        rows = []
        for n, d in drivers.items():
            p = pos_by.get(n, {}).get("position")
            res = result.get(n)
            if res and res.get("position"):
                p = res["position"]
            gap = None
            if res:
                gap = "DNS" if res.get("dns") else "DSQ" if res.get("dsq") else "DNF" if res.get("dnf") else res.get("gap_to_leader")
            iv = intervals.get(n, {})
            rows.append({"position": p, "number": n, "code": d.get("name_acronym"), "name": d.get("full_name"),
                         "team": d.get("team_name"), "color": "#" + (d.get("team_colour") or "888888"),
                         "last_lap": last_lap.get(n, (0, None))[1], "best_lap": best_lap.get(n),
                         "laps": lap_count.get(n, 0),
                         "gap_to_leader": iv.get("gap_to_leader", gap), "interval": iv.get("interval"),
                         "compound": stints.get(n, {}).get("compound"), "stint": stints.get(n, {}).get("stint_number")})
        rows.sort(key=lambda r: (r["position"] is None, r["position"] or 99, r["number"]))
        rc = c.get("race_control", {"session_key": sk}, ttl=ttl)
        rc.sort(key=lambda r: r.get("date", ""))
        flags = [r for r in rc if r.get("category") in ("Flag", "SafetyCar")]
        weather = c.get("weather", {"session_key": sk}, ttl=ttl)
        track = flags[-1] if flags else None
        return jsonify({"label": "LIVE" if live else "HISTORICAL", "available": True,
                        "session": {"session_key": sk, "name": s.get("session_name"), "type": s.get("session_type"),
                                    "circuit": s.get("circuit_short_name"), "country": s.get("country_name"),
                                    "date_start": s["date_start"], "date_end": s["date_end"], "status": status},
                        "track_status": (track.get("flag") or track.get("message")) if track else None,
                        "total_laps": max(lap_count.values(), default=0), "leaderboard": rows,
                        "messages": rc[-15:][::-1], "weather": weather[-1] if weather else None,
                        "refreshed": now.isoformat()})

    # ------------------------------------------------------------------ telemetry
    def pick_lap(sk, dn, lap):
        laps = driver_laps(sk, dn)
        valid = [l for l in laps if l.get("lap_duration") and l.get("date_start")]
        if not valid:
            raise LookupError(f"No timed laps for driver {dn} in this session.")
        if str(lap) == "best":
            return min(valid, key=lambda l: l["lap_duration"])
        found = [l for l in valid if l["lap_number"] == int(lap)]
        if not found:
            raise LookupError(f"Lap {lap} not found for driver {dn}.")
        return found[0]

    def lap_trace(sk, dn, lap):
        l = pick_lap(sk, dn, lap)
        t0 = telemetry.parse_ts(l["date_start"])
        end = (t0 + timedelta(seconds=l["lap_duration"] + 1)).isoformat()
        rows = f1().get("car_data", {"session_key": sk, "driver_number": dn,
                                     "date": [(">=", t0.isoformat()), ("<", end)]}, ttl=3600)
        tr = telemetry.build_lap_trace(rows, l["date_start"], l["lap_duration"])
        if not tr:
            raise LookupError("No car telemetry available for that lap (OpenF1 may not cover it).")
        tr.update(lap_number=l["lap_number"], lap_time=l["lap_duration"], driver_number=dn)
        return tr

    def parse_spec(spec):
        try:
            d, l = spec.split(":")
            return int(d), l
        except Exception:
            raise ValueError("Use 'driver:lap' e.g. 1:best or 44:12")

    @app.get("/api/laps")
    def api_laps():
        sk, dn = to_int("session_key"), to_int("driver_number")
        return jsonify([{"lap_number": l["lap_number"], "lap_time": l.get("lap_duration"),
                         "s1": l.get("duration_sector_1"), "s2": l.get("duration_sector_2"),
                         "s3": l.get("duration_sector_3"), "pit_out": l.get("is_pit_out_lap")}
                        for l in driver_laps(sk, dn)])

    @app.get("/api/telemetry/lap")
    def api_tel_lap():
        sk = to_int("session_key")
        dn, lap = parse_spec(request.args.get("spec", ""))
        tr = lap_trace(sk, dn, lap)
        store().add("telemetry", "historical", f"Telemetry #{dn} lap {tr['lap_number']}", {"driver": dn, "lap": tr["lap_number"]}, sk)
        return jsonify({"label": "HISTORICAL", "trace": tr})

    @app.get("/api/telemetry/compare")
    def api_tel_cmp():
        sk = to_int("session_key")
        (da, la), (db, lb) = parse_spec(request.args.get("a", "")), parse_spec(request.args.get("b", ""))
        ta, tb = lap_trace(sk, da, la), lap_trace(sk, db, lb)
        cmp = telemetry.compare_traces(ta, tb)
        cmp.update(label="HISTORICAL", a_meta={"driver": da, "lap": ta["lap_number"], "lap_time": ta["lap_time"]},
                   b_meta={"driver": db, "lap": tb["lap_number"], "lap_time": tb["lap_time"]})
        store().add("telemetry", "historical", f"Lap compare #{da} L{ta['lap_number']} vs #{db} L{tb['lap_number']}", cmp["a_meta"] | {"b": cmp["b_meta"]}, sk)
        return jsonify(cmp)

    # ------------------------------------------------------------------ intelligence
    @app.get("/api/insights/compare")
    def api_insights():
        sk, a, b = to_int("session_key"), to_int("a"), to_int("b")
        if a == b:
            raise ValueError("Pick two different drivers.")
        dm = drivers_map(sk)
        for n in (a, b):
            if n not in dm:
                raise LookupError(f"Driver {n} not in this session.")
        stats = {}
        for n in (a, b):
            stats[n] = insights.driver_stats(driver_laps(sk, n), f1().get("stints", {"session_key": sk, "driver_number": n}, ttl=3600))
        name = lambda n: dm[n].get("name_acronym") or str(n)
        out = insights.compare(name(a), name(b), stats[a], stats[b])
        out["colors"] = {name(a): "#" + (dm[a].get("team_colour") or "e10600"), name(b): "#" + (dm[b].get("team_colour") or "999999")}
        store().add("comparison", "historical", f"{name(a)} vs {name(b)}", {"a": a, "b": b, "score": out["score"]}, sk)
        return jsonify(out)

    # ------------------------------------------------------------------ analytics
    def session_summary(sk):
        dm = drivers_map(sk)
        laps = f1().get("laps", {"session_key": sk}, ttl=3600)
        by = {}
        for l in laps:
            by.setdefault(l["driver_number"], []).append(l)
        out = []
        for n, ls in sorted(by.items()):
            cl = insights.clean_laps(ls)
            d = dm.get(n, {})
            out.append({"number": n, "code": d.get("name_acronym", str(n)), "team": d.get("team_name"),
                        "color": "#" + (d.get("team_colour") or "888888"),
                        "best": min((l["lap_duration"] for l in cl), default=None),
                        "median": st.median([l["lap_duration"] for l in cl]) if cl else None,
                        "laps": [{"n": l["lap_number"], "t": l["lap_duration"]} for l in cl]})
        return out

    @app.get("/api/analytics/session")
    def api_an_session():
        sk = to_int("session_key")
        data = session_summary(sk)
        store().add("session_view", "historical", f"Session {sk} analytics", {"drivers": len(data)}, sk)
        return jsonify({"label": "HISTORICAL", "session_key": sk, "drivers": data})

    @app.get("/api/history")
    def api_history():
        return jsonify({"items": store().list(request.args.get("kind"))})

    @app.delete("/api/history")
    def api_history_clear():
        store().clear()
        return jsonify({"cleared": True})

    # ------------------------------------------------------------------ exports
    @app.get("/api/export/laps.csv")
    def export_laps():
        sk = to_int("session_key")
        dm = drivers_map(sk)
        rows = [{"session_key": sk, "driver_number": l["driver_number"], "driver": dm.get(l["driver_number"], {}).get("name_acronym"),
                 "lap_number": l.get("lap_number"), "lap_duration": l.get("lap_duration"),
                 "sector_1": l.get("duration_sector_1"), "sector_2": l.get("duration_sector_2"),
                 "sector_3": l.get("duration_sector_3"), "st_speed": l.get("st_speed"),
                 "is_pit_out_lap": l.get("is_pit_out_lap"), "date_start": l.get("date_start")}
                for l in f1().get("laps", {"session_key": sk}, ttl=3600)]
        return csv_response(rows, f"apex_laps_{sk}.csv")

    @app.get("/api/export/results.csv")
    def export_results():
        sk = to_int("session_key")
        dm = drivers_map(sk)
        rows = [{**r, "driver": dm.get(r.get("driver_number"), {}).get("name_acronym")}
                for r in f1().get("session_result", {"session_key": sk}, ttl=3600)]
        return csv_response(rows, f"apex_results_{sk}.csv")

    @app.get("/api/export/telemetry.csv")
    def export_tel():
        sk = to_int("session_key")
        dn, lap = parse_spec(request.args.get("spec", ""))
        tr = lap_trace(sk, dn, lap)
        rows = [{"time_s": tr["t"][i], "distance_m_derived": tr["distance"][i], "speed_kph": tr["speed"][i],
                 "throttle_pct": tr["throttle"][i], "brake": tr["brake"][i], "gear": tr["gear"][i], "rpm": tr["rpm"][i],
                 "drs": tr["drs"][i]} for i in range(tr["samples"])]
        return csv_response(rows, f"apex_telemetry_{sk}_{dn}_lap{tr['lap_number']}.csv")

    @app.get("/api/export/history.csv")
    def export_history():
        return csv_response(store().list(), "apex_history.csv")

    @app.get("/api/export/simulation/<int:hid>.csv")
    def export_sim(hid):
        item = store().get(hid)
        if not item or item["kind"] != "simulation":
            raise LookupError("Simulation run not found.")
        rows = [{"source": "SIMULATED", **r} for r in item["payload"]["representative_run"]["classification"]]
        return csv_response(rows, f"apex_simulation_{hid}_classification.csv")

    @app.get("/api/export/simulation/<int:hid>/aggregate.csv")
    def export_sim_agg(hid):
        item = store().get(hid)
        if not item or item["kind"] != "simulation":
            raise LookupError("Simulation run not found.")
        return csv_response(({"source": "SIMULATED", **r} for r in item["payload"]["aggregate"]), f"apex_simulation_{hid}_monte_carlo.csv")

    # ------------------------------------------------------------------ simulation
    @app.get("/api/sim/defaults")
    def api_sim_defaults():
        return jsonify({"label": "SIMULATED", "model": sim.MODEL_LABEL, "config": sim.default_config(),
                        "styles": sim.STYLES, "compounds": {k: {"offset": v[0], "deg": v[1], "life": v[3]} for k, v in sim.COMPOUNDS.items()},
                        "weather": list(sim.WEATHER), "points": sim.POINTS})

    @app.post("/api/sim/run")
    def api_sim_run():
        if not request.is_json:
            raise ValueError("Send JSON.")
        result = sim.run_simulation(request.get_json())
        hid = store().add("simulation", "simulated", f"Sim {result['config']['laps']} laps x{result['runs']} ({result['config']['weather']})", result)
        result["id"] = hid
        return jsonify(result)

    @app.get("/api/sim/seed")
    def api_sim_seed():
        """Seed a simulation grid from real historical median clean-lap pace (clearly derived, not telemetry)."""
        sk = to_int("session_key")
        data = [d for d in session_summary(sk) if d["median"]]
        if len(data) < 2:
            raise LookupError("Not enough lap data in that session to seed a simulation.")
        field = st.median(d["median"] for d in data)
        drivers = []
        for d in data[:22]:
            skill = max(20.0, min(95.0, 50 + (field - d["median"]) / 0.012 / 4))   # compressed scale
            drivers.append({"code": d["code"], "name": d["code"], "team": d["team"] or "", "skill": round(skill, 1), "style": "balanced"})
        return jsonify({"label": "SIMULATED (seeded from historical pace)", "base_lap": round(min(d["best"] for d in data if d["best"]), 1), "drivers": drivers,
                        "note": "Skill = relative median clean-lap pace in the chosen session. It seeds a fictional simulation only."})

    # ------------------------------------------------------------------ replay
    @app.get("/api/replay/data")
    def api_replay_data():
        sk, s, e = to_int("session_key"), to_int("start_lap", False) or 1, to_int("end_lap", False) or 3
        data = replay.build_browser_replay(f1(), sk, s, e)
        store().add("replay", "historical", f"Browser replay session {sk} laps {s}-{e}", {"drivers": len(data["drivers"])}, sk)
        return jsonify(data)

    @app.get("/api/replay/desktop/status")
    def api_replay_status():
        return jsonify(replay.desktop_status(cfg["REPLAY_DIR"]))

    @app.post("/api/replay/desktop/launch")
    def api_replay_launch():
        if request.remote_addr not in ("127.0.0.1", "::1") or not request.is_json:
            return jsonify({"error": {"kind": "forbidden", "message": "Desktop launch is only allowed from localhost."}}), 403
        j = request.get_json()
        return jsonify(replay.launch_desktop(cfg["REPLAY_DIR"], int(j.get("year", 0)), int(j.get("round", 0)), j.get("flags")))

    return app
