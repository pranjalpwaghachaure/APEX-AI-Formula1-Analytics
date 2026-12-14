"""Central configuration. Reads a local .env (no extra dependency) then os.environ."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _load_env_file():
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split("#", 1)[0].strip().strip('"').strip("'")
        os.environ.setdefault(k.strip(), v)


_load_env_file()


class Config:
    OPENF1_USERNAME = os.environ.get("OPENF1_USERNAME", "").strip()
    OPENF1_PASSWORD = os.environ.get("OPENF1_PASSWORD", "").strip()
    OPENF1_MIN_INTERVAL = float(os.environ.get("OPENF1_MIN_INTERVAL", "0.35") or 0.35)
    OPENF1_TIMEOUT = float(os.environ.get("OPENF1_TIMEOUT", "20") or 20)
    DB_PATH = os.environ.get("APEX_DB", str(ROOT / "instance" / "apex.db"))
    REPLAY_DIR = os.environ.get("APEX_REPLAY_DIR", str(ROOT / "vendor" / "f1-race-replay"))
    PORT = int(os.environ.get("APEX_PORT", "5000") or 5000)
    TESTING = False
