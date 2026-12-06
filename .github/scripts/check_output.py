"""
Validate the Airbyte protocol messages a connector command wrote to a JSONL file.

Usage:
    check_output.py spec <file>
    check_output.py discover <file>
    check_output.py check <file>
    check_output.py check-fails <file>
    check_output.py read <file>

Exits with status 1 and prints GitHub Actions error annotations when a check fails.
"""

import json
import sys
from collections import Counter

# Every stream of the connector, with its cursor field (None: full refresh only).
STREAMS = {
    "clients": None,
    "profiles": None,
    "tags": None,
    "groups": None,
    "users": None,
    "topics": None,
    "teams": None,
    "queues": None,
    "profile_analytics": "reporting_period",
    "post_analytics": "created_time",
    "messages": "created_time",
    "listening_messages": "created_time",
    "listening_metrics": "date",
    "cases": "updated_time",
}


def load(path):
    messages = []
    with open(path) as file:
        for line in file:
            line = line.strip()
            if line.startswith("{"):
                try:
                    messages.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return messages


def errors_in(messages):
    return [
        m["trace"]["error"]
        for m in messages
        if m.get("type") == "TRACE" and m.get("trace", {}).get("type") == "ERROR"
    ]


def fail(reason, messages=()):
    print(f"::error::{reason}")
    for error in errors_in(messages):
        print(f"  {error.get('failure_type')}: {error.get('message')}")
        if error.get("internal_message"):
            print(f"    {error['internal_message']}")
    sys.exit(1)


def only(messages, message_type):
    found = [m for m in messages if m.get("type") == message_type]
    if len(found) != 1:
        fail(f"Expected exactly one {message_type} message, got {len(found)}", messages)
    return found[0]


def check_spec(messages):
    spec = only(messages, "SPEC")["spec"]["connectionSpecification"]
    properties = spec.get("properties", {})
    for field in ("customer_id", "credentials", "start_date"):
        if field not in spec.get("required", []):
            fail(f"{field} must be a required field")
    methods = {}
    for option in properties.get("credentials", {}).get("oneOf", []):
        methods[option["properties"]["auth_type"]["const"]] = option["properties"]
    if set(methods) != {"api_token", "oauth2"}:
        fail(f"credentials must offer api_token and oauth2, got {sorted(methods)}")
    for method, secret_fields in {"api_token": ["api_token"], "oauth2": ["client_id", "client_secret"]}.items():
        for field in secret_fields:
            if methods[method].get(field, {}).get("airbyte_secret") is not True:
                fail(f"credentials.{field} must be marked airbyte_secret so Airbyte masks it")
    for field in ("api_url", "token_url"):
        if properties.get(field, {}).get("airbyte_hidden") is not True:
            fail(f"{field} must be hidden (airbyte_hidden)")
    print(f"spec OK: {len(properties)} fields: {', '.join(properties)}")


def check_discover(messages):
    streams = {s["name"]: s for s in only(messages, "CATALOG")["catalog"]["streams"]}
    if set(streams) != set(STREAMS):
        fail(f"Unexpected streams. Missing: {sorted(set(STREAMS) - set(streams))}, "
             f"extra: {sorted(set(streams) - set(STREAMS))}")
    for name, stream in streams.items():
        if not stream.get("json_schema", {}).get("properties"):
            fail(f"Stream {name} has no schema properties")
        if not stream.get("source_defined_primary_key"):
            fail(f"Stream {name} has no primary key")
        cursor = STREAMS[name]
        incremental = "incremental" in stream.get("supported_sync_modes", [])
        if cursor and (not incremental or stream.get("default_cursor_field") != [cursor]):
            fail(f"Stream {name} should be incremental on {cursor}, got {stream.get('default_cursor_field')}")
        if not cursor and incremental:
            fail(f"Stream {name} should be full refresh only")
    print(f"discover OK: {', '.join(streams)}")


def connection_status(messages):
    return only(messages, "CONNECTION_STATUS")["connectionStatus"]


def check_check(messages):
    status = connection_status(messages)
    if status["status"] != "SUCCEEDED":
        fail(f"check failed: {status.get('message')}", messages)
    print("check OK: SUCCEEDED")


def check_check_fails(messages):
    status = connection_status(messages)
    if status["status"] != "FAILED":
        fail("check with invalid credentials should fail but succeeded")
    print(f"check with invalid credentials OK: FAILED ({status.get('message', '')[:200]})")


def check_read(messages):
    errors = errors_in(messages)
    if errors:
        fail(f"read emitted {len(errors)} error(s)", messages)
    records = Counter(m["record"]["stream"] for m in messages if m.get("type") == "RECORD")
    empty = sorted(set(STREAMS) - set(records))
    if empty:
        fail(f"These streams returned no records: {', '.join(empty)}")
    states = Counter(m["state"]["stream"]["stream_descriptor"]["name"]
                     for m in messages if m.get("type") == "STATE" and m["state"].get("type") == "STREAM")
    stateless = sorted(name for name, cursor in STREAMS.items() if cursor and not states.get(name))
    if stateless:
        fail(f"These incremental streams emitted no state: {', '.join(stateless)}")
    for stream, count in sorted(records.items()):
        print(f"  {stream}: {count} records")
    print(f"read OK: {sum(records.values())} records, {sum(states.values())} state messages")


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        sys.exit(2)
    command, path = argv[1:]
    messages = load(path)
    if not messages:
        fail(f"{path} contains no Airbyte messages")
    checks = {
        "spec": lambda: check_spec(messages),
        "discover": lambda: check_discover(messages),
        "check": lambda: check_check(messages),
        "check-fails": lambda: check_check_fails(messages),
        "read": lambda: check_read(messages),
    }
    if command not in checks:
        print(__doc__)
        sys.exit(2)
    checks[command]()


if __name__ == "__main__":
    main(sys.argv)
