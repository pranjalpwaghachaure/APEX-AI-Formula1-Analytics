"""Race Replay.

Two separate things, both HISTORICAL:
  1. Browser replay built from OpenF1 `location` samples (approximate x/y track positions).
  2. Launcher for the upstream desktop viewer https://github.com/IAmTomShaw/f1-race-replay
     (Arcade + PySide6 + FastF1). It is a desktop app and cannot be embedded in a web page, so
     we start it as a separate local process from its own virtualenv (scripts/setup_replay.sh).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .telemetry import parse_ts

MAX_LAPS_WINDOW = 12


def build_browser_replay(client, session_key: int, start_lap: int, end_lap: int, hz: float = 1.0) -> dict:
    if end_lap < start_lap:
        raise ValueError("end_lap must be >= start_lap")
    if end_lap - start_lap + 1 > MAX_LAPS_WINDOW:
        raise ValueError(f"Replay window limited to {MAX_LAPS_WINDOW} laps to keep requests small.")
    drivers = client.get("drivers", {"session_key": session_key}, ttl=3600)
    laps = client.get("laps", {"session_key": session_key}, ttl=3600)
    if not drivers or not laps:
        raise LookupError("No driver/lap data for this session.")
    starts = [parse_ts(l["date_start"]) for l in laps if l.get("lap_number") == start_lap and l.get("date_start")]
    ends = [parse_ts(l["date_start"]).timestamp() + (l.get("lap_duration") or 95)
            for l in laps if l.get("lap_number") == end_lap and l.get("date_start")]
    if not starts or not ends:
        raise LookupError("Requested laps not found in this session.")
    t0 = min(starts)
    t0_ts, t1_ts = t0.timestamp(), max(ends)
    from datetime import datetime, timezone
    iso = lambda ts: datetime.fromtimestamp(ts, timezone.utc).isoformat()
    out, track = [], []
    step = max(1, int(round(3.7 / hz)))      # location is ~3.7 Hz
    for d in drivers:
        num = d["driver_number"]
        rows = client.get("location", {"session_key": session_key, "driver_number": num,
                                       "date": [(">=", iso(t0_ts)), ("<", iso(t1_ts))]}, ttl=3600)
        pts = []
        for r in rows[::step]:
            if r.get("x") is None or r.get("y") is None:
                continue
            pts.append([round(parse_ts(r["date"]).timestamp() - t0_ts, 2), int(r["x"]), int(r["y"])])
        if not pts:
            continue
        if len(pts) > len(track):
            track = [[p[1], p[2]] for p in pts]
        out.append({"number": num, "code": d.get("name_acronym"), "name": d.get("full_name"),
                    "team": d.get("team_name"), "color": "#" + (d.get("team_colour") or "888888"), "points": pts})
    if not out:
        raise LookupError("OpenF1 returned no location data for that window.")
    # outline = one driver's path over the first lap of the window
    first_lap_pts = max(out, key=lambda o: len(o["points"]))["points"]
    cut = next((i for i, p in enumerate(first_lap_pts) if p[0] > 130), len(first_lap_pts))
    return {"label": "HISTORICAL REPLAY", "source": "OpenF1 location (approximate positions)",
            "session_key": session_key, "start_lap": start_lap, "end_lap": end_lap,
            "duration": round(t1_ts - t0_ts, 1), "hz": hz, "drivers": out,
            "track": [[p[1], p[2]] for p in first_lap_pts[:cut]]}


# ---------- desktop viewer (upstream) ----------
def desktop_paths(replay_dir: str):
    root = Path(replay_dir)
    venv_py = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return root, root / "main.py", venv_py


def desktop_status(replay_dir: str) -> dict:
    root, main, py = desktop_paths(replay_dir)
    return {"installed": main.exists(), "venv_ready": py.exists(), "path": str(root),
            "setup_command": "bash scripts/setup_replay.sh", "upstream": "https://github.com/IAmTomShaw/f1-race-replay"}


def launch_desktop(replay_dir: str, year: int, round_no: int, flags: list[str] | None = None) -> dict:
    st = desktop_status(replay_dir)
    if not (st["installed"] and st["venv_ready"]):
        raise FileNotFoundError("Desktop replay not installed. Run: bash scripts/setup_replay.sh")
    allowed = {"--sprint", "--qualifying", "--sprint-qualifying", "--fp1", "--fp2", "--fp3", "--no-hud", "--refresh-data"}
    flags = [f for f in (flags or []) if f in allowed]
    if not (1950 <= int(year) <= 2100 and 1 <= int(round_no) <= 30):
        raise ValueError("Invalid year/round.")
    root, main, py = desktop_paths(replay_dir)
    cmd = [str(py), str(main), "--viewer", "--year", str(int(year)), "--round", str(int(round_no)), *flags]
    proc = subprocess.Popen(cmd, cwd=str(root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    return {"started": True, "pid": proc.pid, "command": " ".join(cmd[1:]),
            "note": "First load downloads and caches FastF1 data and can take several minutes."}
