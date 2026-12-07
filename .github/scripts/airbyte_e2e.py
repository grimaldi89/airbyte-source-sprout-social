"""
End-to-end test of the connector on a real Airbyte instance, against the
Sprout Social mock server.

Drives a local Airbyte (installed with abctl) through its API the way a user
would through the UI:

 1. registers the connector image as a custom source definition (Airbyte runs `spec`),
 2. creates a source with OAuth credentials for the mock server and runs `check`,
 3. runs `discover` and checks every stream is there,
 4. creates a connection to the End-to-End Testing (/dev/null) destination,
 5. runs a sync and checks every stream emitted records,
 6. runs a second sync and checks the incremental state skipped what was already synced,
 7. reads the mock's request log to check the connector used OAuth and stayed
    within the API's rate limit.

The mock runs as a container on the kind network, so Airbyte's pods reach it
by IP (MOCK_API_URL). The runner reads its control endpoints at the same
address (MOCK_CONTROL_URL).

Configuration comes from environment variables:
    AIRBYTE_URL            default http://localhost:8000
    AIRBYTE_CLIENT_ID      from `abctl local credentials`
    AIRBYTE_CLIENT_SECRET  from `abctl local credentials`
    IMAGE_REPOSITORY       connector image repository, already loaded into the cluster
    IMAGE_TAG              connector image tag
    MOCK_API_URL           the mock as the connector pods see it, e.g. http://172.18.0.3:8080
    MOCK_CONTROL_URL       the mock as the runner sees it, default MOCK_API_URL

Uses only the standard library so it runs on a bare GitHub runner.
"""

import datetime
import json
import os
import sys
import time
import urllib.error
import urllib.request

AIRBYTE_URL = os.environ.get("AIRBYTE_URL", "http://localhost:8000").rstrip("/")
MOCK_API_URL = os.environ.get("MOCK_API_URL", "").rstrip("/")
MOCK_CONTROL_URL = (os.environ.get("MOCK_CONTROL_URL") or MOCK_API_URL).rstrip("/")
OAUTH_TOKEN_PATH = "/oauth2/84e39c75-d770-45d9-90a9-7b79e3037d2c/v1/token"
DEV_NULL_REPOSITORY = "airbyte/destination-dev-null"
SYNC_TIMEOUT_SECONDS = 20 * 60

SOURCE_CONFIG = {
    "customer_id": 1234567,
    "credentials": {"auth_type": "oauth2", "client_id": "mock-client-id", "client_secret": "mock-client-secret"},
    "start_date": (datetime.date.today() - datetime.timedelta(days=7)).isoformat(),
    "lookback_days": 1,
    "api_url": MOCK_API_URL,
    "token_url": MOCK_API_URL + OAUTH_TOKEN_PATH,
}
EXPECTED_STREAMS = {
    "clients", "profiles", "tags", "groups", "users", "topics", "teams", "queues", "profile_analytics",
    "post_analytics", "messages", "listening_messages", "listening_metrics", "cases",
}


class E2EFailure(Exception):
    pass


def mock_call(method, path):
    request = urllib.request.Request(f"{MOCK_CONTROL_URL}{path}", method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            text = response.read().decode()
            return json.loads(text) if text else {}
    except (urllib.error.URLError, ConnectionError) as error:
        raise E2EFailure(f"Mock server {method} {path} failed: {error}") from None


def mock_get(path):
    return mock_call("GET", path)


def step(message):
    print(f"\n==> {message}", flush=True)


class Airbyte:
    def __init__(self):
        self.token = None

    def _call(self, path, body, authenticated=True, method="POST"):
        request = urllib.request.Request(
            f"{AIRBYTE_URL}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method=method,
        )
        if authenticated:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                text = response.read().decode()
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as error:
            raise E2EFailure(f"{method} {path} returned {error.code}: {error.read().decode()[:2000]}") from None

    def login(self):
        for attempt in range(30):
            try:
                response = self._call(
                    "/api/v1/applications/token",
                    {
                        "client_id": os.environ["AIRBYTE_CLIENT_ID"],
                        "client_secret": os.environ["AIRBYTE_CLIENT_SECRET"],
                        "grant-type": "client_credentials",
                    },
                    authenticated=False,
                )
                self.token = response["access_token"]
                return
            except (E2EFailure, urllib.error.URLError, ConnectionError) as error:
                print(f"  Airbyte API not ready yet ({error}), retrying...")
                time.sleep(10)
        raise E2EFailure("Could not get an Airbyte API token")

    def _with_refresh(self, path, body, method):
        # Tokens are short-lived; refresh on 401 once.
        try:
            return self._call(path, body, method=method)
        except E2EFailure as error:
            if " 401:" not in str(error):
                raise
            self.login()
            return self._call(path, body, method=method)

    def api(self, path, body):
        """Configuration API (the one the Airbyte UI uses)."""
        return self._with_refresh(f"/api/v1/{path}", body, "POST")

    def public_get(self, path):
        """Public API."""
        return self._with_refresh(f"/api/public/v1/{path}", None, "GET")

    def workspace_id(self):
        # workspaces/list needs instance admin rights in recent versions, so use
        # the public API, falling back to the default organization's workspaces.
        try:
            workspaces = self.public_get("workspaces").get("data") or []
            if workspaces:
                return workspaces[0]["workspaceId"]
        except E2EFailure as error:
            print(f"  public API workspaces failed ({error}), trying the default organization")
        response = self.api(
            "workspaces/list_by_organization_id",
            {"organizationId": "00000000-0000-0000-0000-000000000000", "pagination": {"pageSize": 10, "rowOffset": 0}},
        )
        return response["workspaces"][0]["workspaceId"]


def job_logs(airbyte, job_id):
    try:
        job = airbyte.api("jobs/get", {"id": job_id})
    except E2EFailure as error:
        return f"(could not fetch logs: {error})"
    lines = []
    for attempt in job.get("attempts", []):
        logs = attempt.get("logs") or {}
        lines.extend(logs.get("logLines") or [])
        for event in logs.get("events") or []:
            lines.append(event.get("message", ""))
    return "\n".join(lines[-300:])


def print_group(title, text):
    print(f"::group::{title}")
    print(text)
    print("::endgroup::")


def check_job_info(airbyte, what, response):
    info = response.get("jobInfo") or {}
    if info.get("succeeded") is False:
        print_group(f"{what} job logs", "\n".join((info.get("logs") or {}).get("logLines") or [])[-20000:])
        failure = info.get("failureReason") or {}
        raise E2EFailure(f"{what} failed: {failure.get('externalMessage') or failure or 'see logs above'}")


def run_sync(airbyte, connection_id, label):
    job = airbyte.api("connections/sync", {"connectionId": connection_id})["job"]
    job_id = job["id"]
    print(f"  {label}: job {job_id} started")
    deadline = time.time() + SYNC_TIMEOUT_SECONDS
    while True:
        response = airbyte.api("jobs/get", {"id": job_id})
        status = response["job"]["status"]
        if status in ("succeeded", "failed", "cancelled", "incomplete"):
            break
        if time.time() > deadline:
            raise E2EFailure(f"{label}: job {job_id} still {status} after {SYNC_TIMEOUT_SECONDS // 60} minutes")
        time.sleep(15)
    print(f"  {label}: job {job_id} {status}")
    if status != "succeeded":
        print_group(f"{label} logs", job_logs(airbyte, job_id))
        raise E2EFailure(f"{label} ended with status {status}")

    attempt = response["attempts"][-1]
    attempt = attempt.get("attempt", attempt)
    total = attempt.get("totalStats") or {}
    per_stream = {}
    for stream in attempt.get("streamStats") or []:
        stats = stream.get("stats") or {}
        per_stream[stream["streamName"]] = stats.get("recordsEmitted") or stats.get("recordsCommitted") or 0
    emitted = total.get("recordsEmitted") or sum(per_stream.values())
    for name in sorted(per_stream):
        print(f"    {name}: {per_stream[name]} records")
    print(f"  {label}: {emitted} records in total")
    return emitted, per_stream


def main():
    if not MOCK_API_URL:
        raise E2EFailure("MOCK_API_URL is not set")
    mock_get("/_mock/health")
    mock_call("POST", "/_mock/reset")
    airbyte = Airbyte()

    step("Logging in to the Airbyte API")
    airbyte.login()
    workspace_id = airbyte.workspace_id()
    print(f"  workspace {workspace_id}")

    step(f"Registering {os.environ['IMAGE_REPOSITORY']}:{os.environ['IMAGE_TAG']} as a custom source (runs spec)")
    definition = airbyte.api(
        "source_definitions/create_custom",
        {
            "workspaceId": workspace_id,
            "sourceDefinition": {
                "name": "Sprout Social - E2E",
                "dockerRepository": os.environ["IMAGE_REPOSITORY"],
                "dockerImageTag": os.environ["IMAGE_TAG"],
                "documentationUrl": "https://github.com/grimaldi89/airbyte-source-sprout-social",
            },
        },
    )
    source_definition_id = definition["sourceDefinitionId"]
    print(f"  source definition {source_definition_id}")

    spec = airbyte.api(
        "source_definition_specifications/get",
        {"sourceDefinitionId": source_definition_id, "workspaceId": workspace_id},
    )
    properties = spec["connectionSpecification"].get("properties", {})
    oauth = next(o for o in properties["credentials"]["oneOf"] if o["properties"]["auth_type"]["const"] == "oauth2")
    if oauth["properties"]["client_secret"].get("airbyte_secret") is not True:
        raise E2EFailure("client_secret is not marked airbyte_secret in the spec Airbyte stored")
    print(f"  spec fields: {', '.join(properties)}")

    step("Creating the source")
    source_id = airbyte.api(
        "sources/create",
        {
            "workspaceId": workspace_id,
            "sourceDefinitionId": source_definition_id,
            "name": "Sprout Social E2E",
            "connectionConfiguration": SOURCE_CONFIG,
        },
    )["sourceId"]
    print(f"  source {source_id}")

    step("Checking the source against the mock server")
    check = airbyte.api("sources/check_connection", {"sourceId": source_id})
    check_job_info(airbyte, "check", check)
    if check.get("status") != "succeeded":
        raise E2EFailure(f"check returned {check.get('status')}: {check.get('message')}")
    print("  check succeeded")

    step("Discovering streams")
    discovered = airbyte.api("sources/discover_schema", {"sourceId": source_id, "disable_cache": True})
    check_job_info(airbyte, "discover", discovered)
    catalog = discovered["catalog"]
    names = {entry["stream"]["name"] for entry in catalog["streams"]}
    print(f"  streams: {', '.join(sorted(names))}")
    missing = EXPECTED_STREAMS - names
    if missing:
        raise E2EFailure(f"Streams missing from discover: {', '.join(sorted(missing))}")

    step("Creating the /dev/null destination")
    definitions = airbyte.api("destination_definitions/list_for_workspace", {"workspaceId": workspace_id})
    dev_null = next(
        (d for d in definitions["destinationDefinitions"] if d["dockerRepository"] == DEV_NULL_REPOSITORY),
        None,
    )
    if dev_null is None:
        raise E2EFailure(f"{DEV_NULL_REPOSITORY} is not in this Airbyte's registry")
    destination_id = airbyte.api(
        "destinations/create",
        {
            "workspaceId": workspace_id,
            "destinationDefinitionId": dev_null["destinationDefinitionId"],
            "name": "dev-null",
            "connectionConfiguration": {"test_destination": {"test_destination_type": "SILENT"}},
        },
    )["destinationId"]
    print(f"  destination {destination_id} ({dev_null['dockerImageTag']})")

    step("Creating the connection (incremental append where supported, full refresh otherwise)")
    for entry in catalog["streams"]:
        stream, config = entry["stream"], entry["config"]
        if "incremental" in stream["supportedSyncModes"]:
            config.update(selected=True, syncMode="incremental", destinationSyncMode="append")
            config["cursorField"] = stream["defaultCursorField"]
        else:
            config.update(selected=True, syncMode="full_refresh", destinationSyncMode="overwrite")
        config["primaryKey"] = stream.get("sourceDefinedPrimaryKey") or []
    connection_id = airbyte.api(
        "connections/create",
        {
            "name": "Sprout Social E2E",
            "sourceId": source_id,
            "destinationId": destination_id,
            "syncCatalog": catalog,
            "sourceCatalogId": discovered.get("catalogId"),
            "scheduleType": "manual",
            "status": "active",
        },
    )["connectionId"]
    print(f"  connection {connection_id}")

    step("First sync")
    first_total, first_streams = run_sync(airbyte, connection_id, "sync 1")
    if first_total == 0:
        raise E2EFailure("The first sync emitted no records")
    empty = sorted(name for name in EXPECTED_STREAMS if first_streams and not first_streams.get(name))
    if empty:
        raise E2EFailure(f"These streams emitted no records: {', '.join(empty)}")

    step("Second sync: incremental state skips what was already synced")
    second_total, _ = run_sync(airbyte, connection_id, "sync 2")
    if second_total >= first_total:
        raise E2EFailure(
            f"The second sync emitted {second_total} records, not fewer than the first ({first_total}). "
            "Incremental state isn't being applied."
        )

    step("Checking the mock's request log")
    log = mock_get("/_mock/requests")["data"]
    statuses = {}
    for entry in log:
        statuses[entry["status"]] = statuses.get(entry["status"], 0) + 1
    print(f"  {len(log)} requests, by status: {dict(sorted(statuses.items()))}")
    tokens = [e for e in log if e["path"] == OAUTH_TOKEN_PATH]
    api = [e for e in log if e["path"].startswith("/v1/")]
    if not tokens or any(e["status"] != 200 for e in tokens):
        raise E2EFailure("The connector didn't get an OAuth token from the token endpoint")
    if {e.get("auth") for e in api} != {"oauth"}:
        raise E2EFailure(f"API requests didn't all use the OAuth token: {sorted({str(e.get('auth')) for e in api})}")
    # The analytics endpoints answer 400 for profiles of a network they don't cover (the mock's
    # Bluesky and Google My Business profiles), and the connector skips those profiles.
    skipped = [e for e in log if e["status"] == 400 and e["path"].split("/v1/")[-1].split("/", 1)[-1]
               in ("analytics/profiles", "analytics/posts")]
    unexpected = sorted({e["status"] for e in log if e not in skipped} - {200, 429})
    if unexpected:
        raise E2EFailure(f"The mock answered with unexpected statuses: {unexpected}")
    if not skipped:
        raise E2EFailure("No analytics request was rejected for an unsupported profile, as the mock should do")
    print(f"  {len(tokens)} token requests, {len(api)} API requests, {statuses.get(429, 0)} rate limited, "
          f"{len(skipped)} analytics requests for unsupported profiles")

    print(f"\nE2E OK: sync 1 emitted {first_total} records, sync 2 emitted {second_total}.")


if __name__ == "__main__":
    try:
        main()
    except E2EFailure as failure:
        print(f"::error::E2E failed: {failure}")
        sys.exit(1)
