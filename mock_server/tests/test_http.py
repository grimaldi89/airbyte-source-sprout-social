"""Auth, errors, headers, rate limits and the control endpoints."""

import time

import pytest
from conftest import C, CUSTOMER

GROUPS = C + "/metadata/customer/groups"


def test_response_headers(client):
    r = client.get(GROUPS)
    assert r.status == 200
    assert r.headers["X-Sprout-API-Version"] == "1.1"
    assert r.headers["X-Sprout-Server-Version"].startswith("1.1.")
    assert len(r.headers["X-Sprout-Request-ID"]) == 36


@pytest.mark.parametrize("token, error", [
    (None, "Missing Authorization header"),
    ("wrong", "Invalid access token"),
    ("a.b.c", "Invalid access token"),
])
def test_401(client, token, error):
    r = client.get(GROUPS, token=token)
    assert r.status == 401 and r.error == error


def test_non_bearer_scheme(client):
    r = client.get(GROUPS, token=None, headers={"Authorization": "Basic abc"})
    assert r.status == 401


def test_403_other_customer(client):
    assert client.get("/v1/999/metadata/customer").status == 403
    assert client.post("/v1/999/messages", {}).status == 403


def test_404(client):
    assert client.get(C + "/metadata/nothing").status == 404
    assert client.get("/v1/abc/metadata/customer").status == 404
    assert client.get("/").status == 404


def test_405(client):
    r = client.post(GROUPS, {})
    assert r.status == 405 and r.headers["Allow"] == "GET"
    assert client.get(C + "/messages").status == 405


def test_415(client):
    assert client.post(C + "/messages", raw=b"x=1", content_type="application/x-www-form-urlencoded").status == 415
    assert client.get(GROUPS, headers={"Accept": "text/html"}).status == 415


def test_400_body(client):
    assert client.post(C + "/messages", raw=b"{nope").error == "Request body is not valid JSON"
    assert client.post(C + "/messages", [1]).error == "Request body must be a JSON object"


def test_trailing_slash(client):
    assert client.get(GROUPS + "/").status == 200


# --- oauth


def test_oauth_token_works_as_bearer(client):
    r = client.token()
    assert r.status == 200
    assert r.body["token_type"] == "Bearer" and r.body["expires_in"] == 3600
    assert client.get(GROUPS, token=r.body["access_token"]).status == 200
    log = client.get("/_mock/requests?path=groups", token=None).body["data"]
    assert log[-1]["auth"] == "oauth"


@pytest.mark.parametrize("form, status, error", [
    ({"client_secret": "wrong"}, 401, "invalid_client"),
    ({"client_id": "wrong"}, 401, "invalid_client"),
    ({"grant_type": "password"}, 400, "unsupported_grant_type"),
    ({"scope": "other"}, 400, "invalid_scope"),
])
def test_oauth_errors(client, form, status, error):
    r = client.token(**form)
    assert (r.status, r.error) == (status, error)


def test_oauth_basic_auth(client):
    import base64
    basic = base64.b64encode(b"mock-client-id:mock-client-secret").decode()
    r = client.request("POST", "/oauth2/84e39c75-d770-45d9-90a9-7b79e3037d2c/v1/token",
                       raw=b"grant_type=client_credentials&scope=organization_id", token=None,
                       content_type="application/x-www-form-urlencoded", headers={"Authorization": f"Basic {basic}"})
    assert r.status == 200


def test_oauth_token_needs_form(client):
    r = client.post("/oauth2/84e39c75-d770-45d9-90a9-7b79e3037d2c/v1/token", {"client_id": "x"}, token=None)
    assert r.status == 415


def test_token_signed_by_another_server_is_rejected(client, make_client):
    other = make_client(rate_limit=0)
    token = other.token().body["access_token"]
    assert client.get(GROUPS, token=token).status == 401


def test_token_expires(make_client):
    c = make_client(rate_limit=0, token_ttl=1)
    token = c.token().body["access_token"]
    assert c.get(GROUPS, token=token).status == 200
    time.sleep(1.1)
    r = c.get(GROUPS, token=token)
    assert r.status == 401 and r.error == "Access token expired"


# --- rate limit


def test_rate_limit(make_client):
    c = make_client(rate_limit=3)
    remaining = [c.get(GROUPS).headers["X-RateLimit-Remaining"] for _ in range(3)]
    assert remaining == ["2", "1", "0"]
    r = c.get(GROUPS)
    assert r.status == 429 and r.headers["X-RateLimit-Limit"] == "3"


def test_rate_limit_refills_one_per_second(monkeypatch):
    from sprout_mock import server

    clock = [1000.0]
    monkeypatch.setattr(server.time, "monotonic", lambda: clock[0])
    bucket = server.TokenBucket(60, 1)
    assert all(bucket.take()[0] for _ in range(60))
    assert bucket.take() == (False, 0)
    clock[0] += 0.5
    assert bucket.take()[0] is False
    clock[0] += 0.5
    assert bucket.take() == (True, 0)
    clock[0] += 3600
    assert bucket.take() == (True, 59)  # never above capacity


def test_no_rate_limit_headers_when_disabled(client):
    assert "X-RateLimit-Limit" not in client.get(GROUPS).headers


# --- control endpoints


def test_health(client):
    r = client.get("/_mock/health", token=None)
    assert r.body["customer_id"] == CUSTOMER and r.body["now"].startswith("2026-12-06")


def test_faults_are_served_in_order_then_consumed(client):
    r = client.post("/_mock/faults", [
        {"status": 202, "path": "groups"},
        {"status": 500, "path": "groups", "body": {"error": "boom"}, "headers": {"X-Test": "1"}},
    ], token=None)
    assert r.status == 201
    assert len(client.get("/_mock/faults", token=None).data) == 2
    first = client.get(GROUPS)
    assert first.status == 202 and first.body == {}
    second = client.get(GROUPS)
    assert (second.status, second.error, second.headers["X-Test"]) == (500, "boom", "1")
    assert client.get(GROUPS).status == 200
    assert client.get("/_mock/faults", token=None).data == []


def test_fault_filters_by_method_and_path(client):
    client.post("/_mock/faults", {"status": 503, "method": "POST", "path": "/messages$", "times": 2}, token=None)
    assert client.get(GROUPS).status == 200
    assert client.post(C + "/messages", {}).status == 503
    assert client.post(C + "/messages", {}).status == 503
    assert client.post(C + "/messages", {}).status == 400


def test_fault_happens_before_auth(client):
    client.post("/_mock/faults", {"status": 500}, token=None)
    assert client.get(GROUPS, token="bad").status == 500


def test_invalid_fault(client):
    assert client.post("/_mock/faults", {"status": "x"}, token=None).status == 400
    assert client.post("/_mock/faults", {"status": 500, "path": "("}, token=None).status == 400


def test_delete_faults(client):
    client.post("/_mock/faults", {"status": 500}, token=None)
    assert client.request("DELETE", "/_mock/faults", token=None).status == 204
    assert client.get(GROUPS).status == 200


def test_request_log(client):
    client.post(C + "/messages", {"filters": ["group_id.eq(100001)"]})
    client.get(GROUPS, token="bad")
    log = client.get("/_mock/requests", token=None).body
    assert log["total"] == 2
    first, second = log["data"]
    assert first["method"] == "POST" and first["body"] == {"filters": ["group_id.eq(100001)"]}
    assert first["status"] == 400 and first["auth"] == "api_token"
    assert second["status"] == 401
    assert client.get("/_mock/requests?path=groups", token=None).body["total"] == 1
    client.request("DELETE", "/_mock/requests", token=None)
    assert client.get("/_mock/requests", token=None).body["total"] == 0


def test_request_log_hides_client_secret(client):
    client.token()
    [entry] = client.get("/_mock/requests", token=None).data
    assert entry["body"]["client_secret"] == "***"


def test_reset(client):
    client.get(GROUPS)
    client.post("/_mock/faults", {"status": 500}, token=None)
    assert client.post("/_mock/reset", token=None).status == 204
    assert client.get("/_mock/requests", token=None).body["total"] == 0
    assert client.get(GROUPS).status == 200
