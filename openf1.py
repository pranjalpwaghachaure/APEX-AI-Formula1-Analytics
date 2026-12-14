"""OpenF1 client.

Follows https://openf1.org/docs/ and https://openf1.org/auth.html:
  * Base URL  https://api.openf1.org/v1/<endpoint>
  * Historical data (2023+) is free and needs NO auth.
  * Real-time data requires a paid/sponsor account. Auth = POST /token
    (form-encoded username+password) -> bearer token valid for 1 hour.
  * Filters are plain query params with operators, e.g. date>=2024-09-01&speed>=315.
    Operators must NOT be percent-encoded, so we build the query string by hand.
  * No-results comes back as HTTP 404 {"detail": "No results found."} -> treated as [].
Rate limits are not documented, so we throttle client-side and honour Retry-After.
"""
from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import quote

import requests

BASE_URL = "https://api.openf1.org/v1"
TOKEN_URL = "https://api.openf1.org/token"
USER_AGENT = "apex-ai-f1/1.0 (+local Flask app)"


class OpenF1Error(Exception):
    """Normalised API failure. `kind` drives UI messaging."""

    def __init__(self, kind: str, message: str, status: int | None = None,
                 retry_after: float | None = None, body: str = ""):
        super().__init__(message)
        self.kind = kind            # auth | forbidden | rate_limit | bad_request | server | network | not_found
        self.message = message
        self.status = status
        self.retry_after = retry_after
        self.body = body[:300]

    def to_dict(self):
        return {"kind": self.kind, "message": self.message, "status": self.status,
                "retry_after": self.retry_after}


class OpenF1Client:
    def __init__(self, username: str = "", password: str = "", min_interval: float = 0.35,
                 timeout: float = 20, max_retries: int = 3, session: requests.Session | None = None,
                 sleep=time.sleep, clock=time.time):
        self.username, self.password = username, password
        self.min_interval, self.timeout, self.max_retries = min_interval, timeout, max_retries
        self.http = session or requests.Session()
        self.http.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})
        self._sleep, self._clock = sleep, clock
        self._token: str | None = None
        self._token_exp = 0.0
        self._last_call = 0.0
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[float, Any]] = {}
        self.stats = {"requests": 0, "errors": 0, "last_status": None, "last_error": None}

    # ---------- auth ----------
    @property
    def has_credentials(self) -> bool:
        return bool(self.username and self.password)

    @property
    def authenticated(self) -> bool:
        return bool(self._token and self._clock() < self._token_exp)

    def _fetch_token(self) -> str:
        if not self.has_credentials:
            raise OpenF1Error("auth", "No OpenF1 credentials configured.")
        try:
            r = self.http.post(TOKEN_URL, data={"username": self.username, "password": self.password},
                               timeout=self.timeout)
        except requests.RequestException as e:
            raise OpenF1Error("network", f"Could not reach OpenF1 token endpoint: {e}") from e
        if r.status_code != 200:
            raise OpenF1Error("auth", f"OpenF1 rejected the credentials (HTTP {r.status_code}).",
                              status=r.status_code, body=r.text)
        try:
            j = r.json()
            tok, ttl = j["access_token"], float(j.get("expires_in", 3600))
        except Exception as e:
            raise OpenF1Error("auth", "Unexpected token response from OpenF1.", body=r.text) from e
        self._token, self._token_exp = tok, self._clock() + max(ttl - 60, 30)  # refresh 1 min early
        return tok

    def _auth_headers(self) -> dict:
        if not self.has_credentials:
            return {}
        if not self.authenticated:
            self._fetch_token()
        return {"Authorization": f"Bearer {self._token}"}

    # ---------- query building ----------
    @staticmethod
    def build_query(params: dict | None) -> str:
        """value may be 'x', a list (repeated param), or (op, value) e.g. ('>=', '2024-01-01')."""
        parts: list[str] = []
        for key, val in (params or {}).items():
            if val is None:
                continue
            vals = val if isinstance(val, list) else [val]
            for v in vals:
                op = "="
                if isinstance(v, tuple):
                    op, v = v
                parts.append(f"{quote(str(key), safe='_')}{op}{quote(str(v), safe=':-_.')}")
        return "&".join(parts)

    # ---------- core request ----------
    def _throttle(self):
        with self._lock:
            wait = self.min_interval - (self._clock() - self._last_call)
            if wait > 0:
                self._sleep(wait)
            self._last_call = self._clock()

    def get(self, endpoint: str, params: dict | None = None, ttl: float = 0) -> list[dict]:
        qs = self.build_query(params)
        url = f"{BASE_URL}/{endpoint}" + (f"?{qs}" if qs else "")
        if ttl:
            hit = self._cache.get(url)
            if hit and self._clock() - hit[0] < ttl:
                return hit[1]
        data = self._request(url)
        if ttl:
            self._cache[url] = (self._clock(), data)
        return data

    def _request(self, url: str) -> list[dict]:
        refreshed = False
        last: OpenF1Error | None = None
        for attempt in range(self.max_retries + 1):
            try:
                headers = self._auth_headers()
            except OpenF1Error as e:
                self._record(e)
                raise
            self._throttle()
            self.stats["requests"] += 1
            try:
                r = self.http.get(url, headers=headers, timeout=self.timeout)
            except requests.Timeout as e:
                last = OpenF1Error("network", "OpenF1 request timed out.")
            except requests.RequestException as e:
                last = OpenF1Error("network", f"Network error talking to OpenF1: {e}")
            else:
                self.stats["last_status"] = r.status_code
                s = r.status_code
                if s == 200:
                    try:
                        j = r.json()
                    except ValueError as e:
                        raise self._record(OpenF1Error("server", "OpenF1 returned invalid JSON.", s, body=r.text)) from e
                    return j if isinstance(j, list) else [j]
                if s == 404:     # OpenF1 uses 404 for "no results"
                    return []
                if s == 401 and self.has_credentials and not refreshed:
                    self._token, refreshed = None, True   # expired token -> refresh once, retry
                    continue
                if s == 429:
                    ra = _retry_after(r)
                    last = OpenF1Error("rate_limit", "OpenF1 rate limit hit.", s, ra, r.text)
                    if attempt < self.max_retries:
                        self._sleep(min(ra if ra is not None else 2 ** attempt, 30))
                        continue
                    raise self._record(last)
                if s in (401, 403):
                    raise self._record(self._access_error(s, r.text))
                if s == 422:
                    raise self._record(OpenF1Error("bad_request", "OpenF1 rejected the query parameters.", s, body=r.text))
                if s >= 500:
                    last = OpenF1Error("server", f"OpenF1 server error (HTTP {s}).", s, body=r.text)
                else:
                    raise self._record(OpenF1Error("bad_request", f"Unexpected OpenF1 response (HTTP {s}).", s, body=r.text))
            if attempt < self.max_retries:
                self._sleep(min(2 ** attempt * 0.5, 8))
        raise self._record(last or OpenF1Error("network", "OpenF1 request failed."))

    def _access_error(self, status: int, body: str) -> OpenF1Error:
        if status == 401:
            msg = ("OpenF1 says the token/credentials are invalid." if self.has_credentials
                   else "OpenF1 requires authentication for this request.")
            return OpenF1Error("auth", msg, status, body=body)
        if self.has_credentials:
            msg = "Access forbidden (403) even with credentials - the account may lack this access, or the request is blocked."
        else:
            msg = ("Access forbidden (403). Real-time/live OpenF1 data needs an authenticated sponsor account; "
                   "historical data (2023+) is free. Add credentials in .env, or use historical mode.")
        return OpenF1Error("forbidden", msg, status, body=body)

    def _record(self, err: OpenF1Error) -> OpenF1Error:
        self.stats["errors"] += 1
        self.stats["last_error"] = err.to_dict()
        return err

    # ---------- diagnostics ----------
    def probe(self, endpoint: str = "sessions", params: dict | None = None) -> dict:
        """Single raw request (no retries) returning status/headers/body for debugging 403s."""
        url = f"{BASE_URL}/{endpoint}?{self.build_query(params or {'year': 2024, 'session_name': 'Race'})}"
        try:
            hdr = self._auth_headers()
            r = self.http.get(url, headers=hdr, timeout=self.timeout)
            return {"url": url, "status": r.status_code, "authenticated": bool(hdr),
                    "server": r.headers.get("server"), "retry_after": r.headers.get("retry-after"),
                    "content_type": r.headers.get("content-type"), "body": r.text[:400]}
        except (requests.RequestException, OpenF1Error) as e:
            return {"url": url, "error": str(e)}


def _retry_after(r) -> float | None:
    v = r.headers.get("Retry-After")
    try:
        return float(v) if v is not None else None
    except ValueError:
        return None
