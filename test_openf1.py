import pytest

from apex.openf1 import OpenF1Client, OpenF1Error
from tests.conftest import FakeHTTP, FakeResp, make_client


def test_query_operators_are_not_percent_encoded():
    qs = OpenF1Client.build_query({"session_key": 9158, "speed": (">=", 315), "date": [(">=", "2024-09-01T10:00:00+00:00"), ("<", "2024-09-01T11:00:00+00:00")],
                                   "driver_number": [1, 44], "skip": None})
    assert "session_key=9158" in qs and "speed>=315" in qs
    assert "date>=2024-09-01T10:00:00%2B00:00" in qs and "date<2024-09-01T11:00:00%2B00:00" in qs
    assert "driver_number=1&driver_number=44" in qs and "skip" not in qs


def test_ok_returns_list_and_sends_no_auth_without_credentials():
    http = FakeHTTP(gets=[FakeResp(200, [{"a": 1}])])
    c = make_client(http)
    assert c.get("sessions", {"year": 2024}) == [{"a": 1}]
    assert http.calls[0][2] == {}


def test_404_no_results_is_empty_list():
    c = make_client(FakeHTTP(gets=[FakeResp(404, {"detail": "No results found."})]))
    assert c.get("laps", {"session_key": 1}) == []


def test_403_without_credentials_explains_live_requires_account():
    c = make_client(FakeHTTP(gets=[FakeResp(403, {"detail": "Forbidden"})]))
    with pytest.raises(OpenF1Error) as e:
        c.get("sessions", {"session_key": "latest"})
    assert e.value.kind == "forbidden" and e.value.status == 403 and "sponsor" in e.value.message
    assert c.stats["errors"] == 1


def test_403_with_credentials_has_different_message_and_is_not_retried():
    http = FakeHTTP(gets=[FakeResp(403, {})], posts=[FakeResp(200, {"access_token": "T", "expires_in": "3600", "token_type": "bearer"})])
    c = make_client(http, username="u", password="p")
    with pytest.raises(OpenF1Error) as e:
        c.get("sessions")
    assert "even with credentials" in e.value.message
    assert len([x for x in http.calls if x[0] == "GET"]) == 1


def test_token_is_fetched_once_and_sent_as_bearer():
    http = FakeHTTP(gets=[FakeResp(200, []), FakeResp(200, [])], posts=[FakeResp(200, {"access_token": "TOK", "expires_in": "3600"})])
    c = make_client(http, username="u", password="p")
    c.get("sessions"); c.get("sessions")
    assert [x[0] for x in http.calls].count("POST") == 1
    assert http.calls[0][1] == "https://api.openf1.org/token" or http.calls[0][0] == "POST"
    gets = [x for x in http.calls if x[0] == "GET"]
    assert all(g[2]["Authorization"] == "Bearer TOK" for g in gets)
    assert http.calls[0][2] == {"username": "u", "password": "p"}


def test_401_refreshes_token_once_then_succeeds():
    http = FakeHTTP(gets=[FakeResp(401, {}), FakeResp(200, [{"ok": 1}])],
                    posts=[FakeResp(200, {"access_token": "A", "expires_in": "3600"}), FakeResp(200, {"access_token": "B", "expires_in": "3600"})])
    c = make_client(http, username="u", password="p")
    assert c.get("sessions") == [{"ok": 1}]
    assert [x[2].get("Authorization") for x in http.calls if x[0] == "GET"] == ["Bearer A", "Bearer B"]


def test_bad_credentials_raise_auth_error():
    c = make_client(FakeHTTP(posts=[FakeResp(401, {"detail": "bad"})]), username="u", password="x")
    with pytest.raises(OpenF1Error) as e:
        c.get("sessions")
    assert e.value.kind == "auth"


def test_429_honours_retry_after_then_succeeds():
    http = FakeHTTP(gets=[FakeResp(429, {}, {"Retry-After": "3"}), FakeResp(200, [{"x": 1}])])
    c = make_client(http)
    assert c.get("laps") == [{"x": 1}]
    assert 3.0 in c.sleeps


def test_429_exhausted_raises_rate_limit():
    http = FakeHTTP(gets=[FakeResp(429, {}) for _ in range(4)])
    c = make_client(http, max_retries=3)
    with pytest.raises(OpenF1Error) as e:
        c.get("laps")
    assert e.value.kind == "rate_limit"


def test_5xx_retries_then_succeeds_and_then_fails_cleanly():
    c = make_client(FakeHTTP(gets=[FakeResp(503, {}), FakeResp(200, [1])]))
    assert c.get("laps") == [1]
    c2 = make_client(FakeHTTP(gets=[FakeResp(500, {}) for _ in range(4)]), max_retries=3)
    with pytest.raises(OpenF1Error) as e:
        c2.get("laps")
    assert e.value.kind == "server"


def test_422_is_bad_request_and_not_retried():
    http = FakeHTTP(gets=[FakeResp(422, {"detail": "bad"})])
    with pytest.raises(OpenF1Error) as e:
        make_client(http).get("laps")
    assert e.value.kind == "bad_request" and len(http.calls) == 1


def test_cache_ttl_avoids_second_call():
    http = FakeHTTP(gets=[FakeResp(200, [1])])
    c = make_client(http)
    assert c.get("drivers", {"session_key": 1}, ttl=60) == [1]
    assert c.get("drivers", {"session_key": 1}, ttl=60) == [1]
    assert len(http.calls) == 1
