# Copyright (c) 2026 Airbyte, Inc., all rights reserved.

import os
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, List, Mapping, Optional

import pytest
import yaml

# Required for the declarative source to load the custom components in components.py
os.environ.setdefault("AIRBYTE_ENABLE_UNSAFE_CODE", "true")


def _connector_dir() -> Path:
    ci_path = Path("/airbyte/integration_code/source_declarative_manifest")
    if ci_path.exists():
        return ci_path
    return Path(__file__).resolve().parent.parent


CONNECTOR_DIR = _connector_dir()
REPO_DIR = Path(__file__).resolve().parents[2]
sys.path.append(str(CONNECTOR_DIR))
# The tests run the connector against the Sprout Social mock server.
sys.path.append(str(REPO_DIR / "mock_server"))

from airbyte_cdk.models import AirbyteStateMessage, ConfiguredAirbyteCatalog, SyncMode  # noqa: E402
from airbyte_cdk.sources.declarative.yaml_declarative_source import YamlDeclarativeSource  # noqa: E402
from airbyte_cdk.test.catalog_builder import CatalogBuilder  # noqa: E402
from airbyte_cdk.test.entrypoint_wrapper import EntrypointOutput, read  # noqa: E402
from sprout_mock.data import Dataset  # noqa: E402
from sprout_mock.server import OAUTH_TOKEN_PATH, Config, MockServer, make_server  # noqa: E402

# The mock's clock is frozen when the tests start. The connector reads up to
# the real now, so it sees exactly the data that existed at NOW.
NOW = datetime.now(timezone.utc).replace(microsecond=0)
TODAY = NOW.date()
CUSTOMER_ID = 1234567

INCREMENTAL = {"profile_analytics", "post_analytics", "messages", "listening_messages", "listening_metrics", "cases"}


def days_ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


class TestSource(YamlDeclarativeSource):
    """The connector without its API budget, which would make the tests wait for minutes."""

    def _read_and_parse_yaml_file(self, path_to_yaml_file: str) -> Any:
        manifest = super()._read_and_parse_yaml_file(path_to_yaml_file)
        manifest.pop("api_budget", None)
        return manifest


def manifest() -> Mapping[str, Any]:
    return yaml.safe_load((CONNECTOR_DIR / "manifest.yaml").read_text())


def source(config: Mapping[str, Any], catalog: Optional[ConfiguredAirbyteCatalog] = None,
           state: Optional[List[AirbyteStateMessage]] = None) -> YamlDeclarativeSource:
    return TestSource(path_to_yaml=str(CONNECTOR_DIR / "manifest.yaml"), catalog=catalog or CatalogBuilder().build(),
                      config=config, state=state or [])


def run_read(config: Mapping[str, Any], *streams: str, state: Optional[List[AirbyteStateMessage]] = None,
             expecting_exception: bool = False) -> EntrypointOutput:
    builder = CatalogBuilder()
    for name in streams:
        builder = builder.with_stream(name, SyncMode.incremental if name in INCREMENTAL else SyncMode.full_refresh)
    catalog = builder.build()
    return read(source(config, catalog, state), config, catalog, state, expecting_exception=expecting_exception)


def records(output: EntrypointOutput, stream: str) -> List[Mapping[str, Any]]:
    return [message.record.data for message in output.records if message.record.stream == stream]


def start_mock(volume: float = 1.0, **config: Any) -> MockServer:
    server = make_server(dataset=Dataset(now=lambda: NOW, volume=volume),
                         config=Config(quiet=True, **{"rate_limit": 0, **config}))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def config_for(server: MockServer, auth: str = "api_token", **overrides: Any) -> Mapping[str, Any]:
    credentials = ({"auth_type": "api_token", "api_token": "mock-api-token"} if auth == "api_token" else
                   {"auth_type": "oauth2", "client_id": "mock-client-id", "client_secret": "mock-client-secret"})
    return {
        "customer_id": CUSTOMER_ID,
        "credentials": credentials,
        "start_date": days_ago(10),
        "lookback_days": 3,
        "api_url": server.url,
        "token_url": server.url + OAUTH_TOKEN_PATH,
        **overrides,
    }


def requests_to(server: MockServer, suffix: str) -> List[Mapping[str, Any]]:
    with server.state.lock:
        return [entry for entry in server.state.requests if entry["path"].endswith(suffix)]


@pytest.fixture(scope="session")
def _shared_mock() -> Iterator[MockServer]:
    server = start_mock()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def mock(_shared_mock: MockServer) -> MockServer:
    _shared_mock.state.reset()
    return _shared_mock


@pytest.fixture(scope="session")
def busy_mock() -> Iterator[MockServer]:
    """Five times the data: enough for several pages per request window."""
    server = start_mock(volume=5)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def busy(busy_mock: MockServer) -> MockServer:
    busy_mock.state.reset()
    return busy_mock
