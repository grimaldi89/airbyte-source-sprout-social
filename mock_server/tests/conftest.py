from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import pytest

from sprout_mock.data import Dataset
from sprout_mock.server import OAUTH_TOKEN_PATH, Config, make_server

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
CUSTOMER = 1234567
C = f"/v1/{CUSTOMER}"
TOKEN = "mock-api-token"


@dataclass
class Response:
    status: int
    body: Any
    headers: dict[str, str]

    @property
    def data(self) -> list:
        return self.body["data"]

    @property
    def error(self) -> str | None:
        return self.body.get("error") if isinstance(self.body, dict) else None


class Client:
    def __init__(self, url: str):
        self.url = url

    def request(self, method: str, path: str, body: Any = None, *, token: str | None = TOKEN,
                raw: bytes | None = None, content_type: str = "application/json",
                headers: dict[str, str] | None = None) -> Response:
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.url + path, data=data, method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if data is not None:
            req.add_header("Content-Type", content_type)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req) as r:
                return Response(r.status, json.loads(r.read() or b"null"), dict(r.headers))
        except urllib.error.HTTPError as e:
            return Response(e.code, json.loads(e.read() or b"null"), dict(e.headers))

    def get(self, path: str, **kw: Any) -> Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw: Any) -> Response:
        return self.request("POST", path, body, **kw)

    def token(self, **form: str) -> Response:
        fields = {"client_id": "mock-client-id", "client_secret": "mock-client-secret",
                  "grant_type": "client_credentials", "scope": "organization_id", **form}
        raw = "&".join(f"{k}={v}" for k, v in fields.items()).encode()
        return self.request("POST", OAUTH_TOKEN_PATH, raw=raw, token=None,
                            content_type="application/x-www-form-urlencoded")


def start(config: Config | None = None, dataset: Dataset | None = None):
    server = make_server(dataset=dataset or Dataset(now=lambda: NOW),
                         config=config or Config(quiet=True, rate_limit=0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="session")
def server():
    srv = start()
    yield srv
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def client(server) -> Client:
    server.state.reset()
    return Client(server.url)


@pytest.fixture
def make_client():
    """A client for a server with its own config (rate limits, token ttl...)."""
    servers = []

    def factory(**config: Any) -> Client:
        srv = start(Config(quiet=True, **config))
        servers.append(srv)
        return Client(srv.url)

    yield factory
    for srv in servers:
        srv.shutdown()
        srv.server_close()
