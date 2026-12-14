#!/usr/bin/env python3
"""Diagnose OpenF1 access problems (incl. HTTP 403). Run from the project folder:
    python scripts/diagnose_openf1.py
Prints the raw status, headers and body snippet for a few requests, with and without auth.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from config import Config  # noqa: E402
from apex.openf1 import OpenF1Client, OpenF1Error  # noqa: E402


def show(title, d):
    print(f"\n== {title}")
    for k, v in d.items():
        print(f"  {k}: {v}")


def main():
    free = OpenF1Client()
    show("1) Historical, no auth (should be 200 - free data)", free.probe("sessions", {"year": 2024, "session_name": "Race"}))
    show("2) 'latest' session, no auth (live-style request)", free.probe("sessions", {"session_key": "latest"}))
    if Config.OPENF1_USERNAME and Config.OPENF1_PASSWORD:
        c = OpenF1Client(Config.OPENF1_USERNAME, Config.OPENF1_PASSWORD)
        try:
            c._fetch_token()
            print("\n== 3) Token request: OK (bearer token acquired, valid ~1h)")
        except OpenF1Error as e:
            print(f"\n== 3) Token request FAILED: {e.message} (HTTP {e.status}) body={e.body!r}")
            return
        show("4) 'latest' session WITH auth", c.probe("sessions", {"session_key": "latest"}))
    else:
        print("\n== 3) No credentials in .env - skipping authenticated checks.")
    print("\nInterpretation: 200 = fine; 401 = bad/missing token; 403 = not permitted (live data needs a sponsor "
          "account, or a proxy/VPN/firewall is blocking the request); 429 = slow down (client already backs off); "
          "404 with 'No results found' = valid query, no data.")


if __name__ == "__main__":
    main()
