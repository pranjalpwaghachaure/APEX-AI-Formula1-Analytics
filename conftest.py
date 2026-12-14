import json
from datetime import datetime, timedelta, timezone

import pytest

from apex import create_app
from apex.openf1 import OpenF1Client


class FakeResp:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._b, self.headers = status, body, headers or {}
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
        if self._b is None:
            raise ValueError("no json")
        return self._b


class FakeHTTP:
    """Scripted requests.Session stand-in. Responses are consumed in order."""
    def __init__(self, gets=(), posts=()):
        self.headers, self.gets, self.posts, self.calls = {}, list(gets), list(posts), []

    def get(self, url, headers=None, timeout=None):
        self.calls.append(("GET", url, dict(headers or {})))
        return self.gets.pop(0)

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, data))
        return self.posts.pop(0)


def make_client(http, **kw):
    sleeps = []
    c = OpenF1Client(session=http, sleep=sleeps.append, min_interval=0, **kw)
    c.sleeps = sleeps
    return c


# ---------------- synthetic OpenF1 universe for route tests ----------------
T0 = datetime(2024, 9, 1, 13, 0, tzinfo=timezone.utc)
ISO = lambda d: d.isoformat()
DRIVERS = [(1, "VER", "Max Verstappen", "Red Bull Racing", "3671C6"), (4, "NOR", "Lando Norris", "McLaren", "FF8000"),
           (16, "LEC", "Charles Leclerc", "Ferrari", "E80020")]


class FakeOpenF1(OpenF1Client):
    def __init__(self, creds=False):
        super().__init__("u" if creds else "", "p" if creds else "", min_interval=0)
        self.log = []

    def get(self, endpoint, params=None, ttl=0):
        self.log.append((endpoint, params))
        p = params or {}
        fn = getattr(self, "_" + endpoint, None)
        return fn(p) if fn else []

    def _sessions(self, p):
        base = {"circuit_short_name": "Monza", "country_name": "Italy", "meeting_key": 1, "location": "Monza",
                "is_cancelled": False, "year": 2024}
        s = {**base, "session_key": 9000, "session_name": "Race", "session_type": "Race",
             "date_start": ISO(T0), "date_end": ISO(T0 + timedelta(hours=2))}
        q = {**base, "session_key": 8999, "session_name": "Qualifying", "session_type": "Qualifying",
             "date_start": ISO(T0 - timedelta(days=1)), "date_end": ISO(T0 - timedelta(days=1) + timedelta(hours=1))}
        if p.get("session_key") in (9000, "latest"):
            return [s]
        return [s, q]

    def _drivers(self, p):
        return [{"driver_number": n, "name_acronym": a, "full_name": f, "team_name": t, "team_colour": c, "session_key": 9000}
                for n, a, f, t, c in DRIVERS]

    def _position(self, p):
        return [{"driver_number": n, "position": i + 1, "date": ISO(T0 + timedelta(minutes=5))} for i, (n, *_) in enumerate(DRIVERS)]

    def _session_result(self, p):
        return [{"driver_number": n, "position": i + 1, "gap_to_leader": 0 if i == 0 else 3.4 * i, "dnf": False, "dns": False, "dsq": False}
                for i, (n, *_) in enumerate(DRIVERS)]

    def _laps(self, p):
        out = []
        drivers = [p["driver_number"]] if "driver_number" in p else [d[0] for d in DRIVERS]
        for n in drivers:
            base = 82 + (n % 5) * 0.2
            for lap in range(1, 21):
                out.append({"driver_number": n, "lap_number": lap, "lap_duration": None if lap == 1 else base + lap * 0.03 + (0.1 * (lap % 3)),
                            "date_start": ISO(T0 + timedelta(seconds=90 * (lap - 1))), "is_pit_out_lap": lap == 1,
                            "duration_sector_1": 25.0, "duration_sector_2": 30.0, "duration_sector_3": 27.0, "st_speed": 310 + n % 7})
        return out

    def _stints(self, p):
        ns = [p["driver_number"]] if "driver_number" in p else [d[0] for d in DRIVERS]
        return [{"driver_number": n, "stint_number": 1, "lap_start": 1, "lap_end": 20, "compound": "MEDIUM", "tyre_age_at_start": 0} for n in ns]

    def _race_control(self, p):
        return [{"date": ISO(T0), "category": "Flag", "flag": "GREEN", "message": "GREEN LIGHT - PIT EXIT OPEN", "lap_number": 1},
                {"date": ISO(T0 + timedelta(minutes=30)), "category": "Flag", "flag": "CHEQUERED", "message": "CHEQUERED FLAG", "lap_number": 20}]

    def _weather(self, p):
        return [{"air_temperature": 24, "track_temperature": 38, "humidity": 50, "wind_speed": 2.1, "rainfall": 0}]

    def _intervals(self, p):
        return []

    def _car_data(self, p):
        d = p["date"]
        start = datetime.fromisoformat(d[0][1])
        return [{"date": ISO(start + timedelta(seconds=i * 0.27)), "speed": 100 + (i % 200), "throttle": (i * 7) % 101,
                 "brake": 100 if i % 50 < 5 else 0, "n_gear": 1 + (i % 8), "rpm": 9000 + i, "drs": 0} for i in range(330)]

    def _location(self, p):
        import math
        start = datetime.fromisoformat(p["date"][0][1])
        n = p["driver_number"]
        return [{"date": ISO(start + timedelta(seconds=i * 0.27)), "x": int(5000 * math.cos(i / 40 + n * 0.1)),
                 "y": int(3000 * math.sin(i / 40 + n * 0.1)), "z": 0} for i in range(1200)]


@pytest.fixture
def app(tmp_path):
    return create_app({"TESTING": True, "DB_PATH": ":memory:", "REPLAY_DIR": str(tmp_path / "nope")}, client=FakeOpenF1())


@pytest.fixture
def web(app):
    return app.test_client()
