# Copyright (c) 2026 Airbyte, Inc., all rights reserved.

"""The connector against the Sprout Social mock server."""

import json
import logging
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import pytest
import requests
from conftest import (
    CUSTOMER_ID,
    NOW,
    TODAY,
    config_for,
    days_ago,
    manifest,
    records,
    requests_to,
    run_read,
    source,
)

from airbyte_cdk.models import FailureType, Status
from components import FlattenListeningMetadata, SproutRecordExtractor

STREAMS = {
    "clients": ["customer_id"],
    "profiles": ["customer_profile_id"],
    "tags": ["tag_id"],
    "groups": ["group_id"],
    "users": ["id"],
    "topics": ["id"],
    "teams": ["id"],
    "queues": ["id"],
    "profile_analytics": ["customer_profile_id", "reporting_period"],
    "post_analytics": ["guid"],
    "messages": ["group_id", "guid"],
    "listening_messages": ["topic_id", "guid"],
    "listening_metrics": ["topic_id", "date", "network"],
    "cases": ["case_id"],
}
CURSORS = {
    "profile_analytics": "reporting_period",
    "post_analytics": "created_time",
    "messages": "created_time",
    "listening_messages": "created_time",
    "listening_metrics": "date",
    "cases": "updated_time",
}
FB = 2000002
LOGGER = logging.getLogger("airbyte")
TOPIC = "81391723128379"


def utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def window(filter_: str):
    """(start, end) of a "field.in(start..end)" filter, end inclusive."""
    start, end = filter_[filter_.index("(") + 1 : -1].split("..")
    return start, end


def response(body) -> requests.Response:
    r = requests.Response()
    r.status_code = 200
    r._content = json.dumps(body).encode()
    return r


# --- components ------------------------------------------------------------------


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"data": [{"id": 1}, {"id": 2}], "paging": {}}, [{"id": 1}, {"id": 2}]),
        ([{"id": "1"}], [{"id": "1"}]),  # the topics example is a bare array
        ({"data": None}, []),
        ({"error": "bad"}, []),
        ({"data": [{"id": 1}, "junk", None]}, [{"id": 1}]),
        ("text", []),
    ],
)
def test_extractor(body, expected):
    assert list(SproutRecordExtractor().extract_records(response(body))) == expected


def test_extractor_not_json():
    r = requests.Response()
    r.status_code = 200
    r._content = b"<html>"
    assert list(SproutRecordExtractor().extract_records(r)) == []


def test_flatten_listening_metadata():
    record = {"guid": "1", "listening_metadata": {"sentiment": "neutral", "explicit_label": False}}
    FlattenListeningMetadata().transform(record)
    assert record == {"guid": "1", "sentiment": "neutral", "explicit_label": False, "language": None}
    top_level = {"guid": "2", "sentiment": "positive", "language": "en", "explicit_label": True}
    FlattenListeningMetadata().transform(top_level)
    assert top_level == {"guid": "2", "sentiment": "positive", "language": "en", "explicit_label": True}


# --- spec, check, discover ----------------------------------------------------


def test_spec(mock):
    spec = source(config_for(mock)).spec(LOGGER).connectionSpecification
    assert spec["required"] == ["customer_id", "credentials", "start_date"]
    methods = {o["properties"]["auth_type"]["const"]: o for o in spec["properties"]["credentials"]["oneOf"]}
    assert methods["api_token"]["properties"]["api_token"]["airbyte_secret"]
    assert methods["oauth2"]["properties"]["client_secret"]["airbyte_secret"]
    assert spec["properties"]["api_url"]["airbyte_hidden"] and spec["properties"]["token_url"]["airbyte_hidden"]


def test_api_budget_matches_rate_limit():
    budget = manifest()["api_budget"]
    [policy] = budget["policies"]
    assert policy["rates"] == [{"limit": 58, "interval": "PT1M"}]
    assert budget["status_codes_for_ratelimit_hit"] == [429]


@pytest.mark.parametrize("auth", ["api_token", "oauth2"])
def test_check_succeeds(mock, auth):
    config = config_for(mock, auth)
    assert source(config).check(LOGGER, config).status == Status.SUCCEEDED
    assert requests_to(mock, "/metadata/customer/groups")[-1]["auth"] == ("oauth" if auth == "oauth2" else "api_token")


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"credentials": {"auth_type": "api_token", "api_token": "wrong"}}, "rejected the credentials"),
        ({"customer_id": 42}, "denied access"),
        ({"credentials": {"auth_type": "oauth2", "client_id": "mock-client-id", "client_secret": "wrong"}}, ""),
    ],
)
def test_check_fails(mock, overrides, message):
    config = config_for(mock, **overrides)
    result = source(config).check(LOGGER, config)
    assert result.status == Status.FAILED
    assert message in result.message


def test_discover(mock):
    catalog = source(config_for(mock)).discover(LOGGER, config_for(mock))
    streams = {s.name: s for s in catalog.streams}
    assert set(streams) == set(STREAMS)
    for name, key in STREAMS.items():
        assert streams[name].source_defined_primary_key == [[k] for k in key], name
    for name, cursor in CURSORS.items():
        assert streams[name].default_cursor_field == [cursor], name


# --- metadata --------------------------------------------------------------------


def test_metadata_streams(mock):
    output = run_read(config_for(mock), "clients", "profiles", "tags", "groups", "users", "topics", "teams", "queues")
    assert not output.errors
    dataset = mock.state.dataset
    assert records(output, "clients") == [{"customer_id": CUSTOMER_ID, "name": dataset.customer_name}]
    # Airbyte messages leave out null values.
    for name in ("profiles", "topics", "tags", "groups", "users", "teams", "queues"):
        expected = [{k: v for k, v in row.items() if v is not None} for row in getattr(dataset, name)()]
        assert records(output, name) == expected, name


def test_metadata_with_oauth(mock):
    output = run_read(config_for(mock, "oauth2"), "groups", "users")
    assert not output.errors and records(output, "users")
    assert requests_to(mock, "/v1/token"), "the token endpoint was called"
    assert {e["auth"] for e in requests_to(mock, "/users")} == {"oauth"}
    token_request = requests_to(mock, "/v1/token")[0]["body"]
    assert token_request == {"grant_type": "client_credentials", "client_id": "mock-client-id",
                             "client_secret": "***", "scope": "organization_id"}


# --- profile analytics ------------------------------------------------------------


def test_profile_analytics(mock):
    output = run_read(config_for(mock, start_date=days_ago(9)), "profile_analytics")
    assert not output.errors
    rows = records(output, "profile_analytics")
    # Bluesky (2000009) and Google My Business (2000010) have no profile analytics: the API
    # answers 400 "Customer Profiles not a supported type", and the connector skips them.
    profiles = [p["customer_profile_id"] for p in mock.state.dataset.profiles()][:-2]
    assert Counter(r["customer_profile_id"] for r in rows) == {p: 10 for p in profiles}
    skipped = sorted(m.log.message for m in output.logs if "not a supported type" in m.log.message)
    assert skipped == [f"Skipping a profile the analytics endpoints don't support: "
                       f"Customer Profiles not a supported type: [{p}]" for p in (2000009, 2000010)]
    assert {r["reporting_period"] for r in rows} == {days_ago(d) for d in range(10)}
    assert all(set(r) == {"customer_profile_id", "reporting_period", "metrics"} for r in rows)
    fb = next(r for r in rows if r["customer_profile_id"] == FB)
    assert "impressions" in fb["metrics"] and "lifetime_snapshot.followers_count" in fb["metrics"]


def test_profile_analytics_selected_profiles_and_metrics(mock):
    config = config_for(mock, profile_ids=[FB, 2000001], profile_metrics=["impressions"])
    rows = records(run_read(config, "profile_analytics"), "profile_analytics")
    assert {r["customer_profile_id"] for r in rows} == {FB, 2000001}
    assert all(set(r["metrics"]) <= {"impressions"} for r in rows)
    bodies = [e["body"] for e in requests_to(mock, "/analytics/profiles")]
    assert all(b["metrics"] == ["impressions"] for b in bodies)


def test_profile_analytics_windows_of_at_most_a_year(mock):
    config = config_for(mock, start_date=days_ago(800), profile_ids=[FB])
    output = run_read(config, "profile_analytics")
    assert not output.errors
    windows = sorted(window(e["body"]["filters"][1]) for e in requests_to(mock, "/analytics/profiles"))
    assert len(windows) == 3
    assert windows[0][0] == days_ago(800) and windows[-1][1] == TODAY.isoformat()
    for (start, end), (next_start, _) in zip(windows, windows[1:]):
        assert date.fromisoformat(next_start) == date.fromisoformat(end) + timedelta(days=1)
    for start, end in windows:
        assert (date.fromisoformat(end) - date.fromisoformat(start)).days < 366
    assert len(records(output, "profile_analytics")) == 801


def test_unknown_metric_is_a_config_error(mock):
    output = run_read(config_for(mock, profile_metrics=["nope"], profile_ids=[FB]), "profile_analytics",
                      expecting_exception=True)
    error = output.errors[0].trace.error
    assert error.failure_type == FailureType.config_error
    assert error.message.startswith("Sprout Social rejected the request: Invalid metrics: nope.")


# --- post analytics ---------------------------------------------------------------


def test_post_analytics_guid_cursor(busy):
    config = config_for(busy, start_date=days_ago(60), profile_ids=[FB])
    output = run_read(config, "post_analytics")
    assert not output.errors
    rows = records(output, "post_analytics")
    dataset = busy.state.dataset
    start = datetime.fromisoformat(days_ago(60)).replace(tzinfo=timezone.utc)
    expected = {p["guid"] for p in dataset.posts([FB], start, NOW + timedelta(seconds=1))}
    assert len(expected) > 300
    assert [r["guid"] for r in rows] and {r["guid"] for r in rows} == expected
    assert len(rows) == len(expected)

    calls = requests_to(busy, "/analytics/posts")
    assert all("page" not in e["body"] and e["body"]["sort"] == ["guid:asc"] for e in calls)
    cursors = [[f for f in e["body"]["filters"] if f.startswith("guid.gt(")] for e in calls]
    assert sum(1 for c in cursors if c) >= 3  # it paged
    # Each window starts without a guid filter.
    assert sum(1 for c in cursors if not c) == len({window(e["body"]["filters"][1]) for e in calls})


def test_post_analytics_skips_unsupported_profiles(mock):
    output = run_read(config_for(mock, start_date=days_ago(9)), "post_analytics")
    assert not output.errors
    rows = records(output, "post_analytics")
    assert 2000010 not in {r["customer_profile_id"] for r in rows}
    assert {r["customer_profile_id"] for r in rows} >= {FB, 2000009}


def test_post_analytics_fields_and_metrics(mock):
    rows = records(run_read(config_for(mock, profile_ids=[FB]), "post_analytics"), "post_analytics")
    row = rows[0]
    assert row["customer_profile_id"] == FB and row["network"] == "FACEBOOK"
    assert {"tags", "sent_by"} <= set(row["internal"])
    assert "lifetime.impressions" in row["metrics"]
    assert not any(k.startswith("_") for r in rows for k in r)


# --- messages -----------------------------------------------------------------------


def test_messages(busy):
    output = run_read(config_for(busy, start_date=days_ago(9)), "messages")
    assert not output.errors
    rows = records(output, "messages")
    dataset = busy.state.dataset
    start = datetime.fromisoformat(days_ago(9)).replace(tzinfo=timezone.utc)
    for group in (100001, 100002):
        expected = {m["guid"] for m in dataset.messages(group, start, NOW + timedelta(seconds=1))}
        got = [r["guid"] for r in rows if r["group_id"] == group]
        assert sorted(got) == sorted(expected), group
    calls = requests_to(busy, "/messages")
    assert any("page_cursor" in e["body"] for e in calls)
    assert all(e["body"]["limit"] == 100 and e["body"]["timezone"] == "UTC" for e in calls)
    for e in calls:
        start_, end_ = window(e["body"]["filters"][1])
        assert utc(end_ + "Z") - utc(start_ + "Z") < timedelta(days=7)


# --- listening ------------------------------------------------------------------------


def test_listening_messages(busy):
    output = run_read(config_for(busy, start_date=days_ago(2), topic_ids=[TOPIC]), "listening_messages")
    assert not output.errors
    rows = records(output, "listening_messages")
    start = datetime.fromisoformat(days_ago(2)).replace(tzinfo=timezone.utc)
    expected = {m["guid"] for m in busy.state.dataset.listening(TOPIC, start, NOW + timedelta(seconds=1))
                if m["network"] != "REDDIT"}
    assert {r["guid"] for r in rows} == expected and len(rows) == len(expected)
    assert {r["topic_id"] for r in rows} == {TOPIC}
    assert all("listening_metadata" not in r and "sentiment" in r for r in rows)
    pages = [e["body"].get("page", 1) for e in requests_to(busy, "/messages")]
    assert max(pages) > 1


def test_listening_metrics(mock):
    # 21 days x 8 networks per topic: more rows than the API's default limit of 50 per
    # response, so the windows must be short enough (5 days) to lose none.
    output = run_read(config_for(mock, start_date=days_ago(20)), "listening_metrics")
    rows = records(output, "listening_metrics")
    assert {r["topic_id"] for r in rows} == {"81391723128379", "81391723128380"}
    assert {r["date"] for r in rows} == {days_ago(d) for d in range(21)}
    keys = [(r["topic_id"], r["date"], r["network"]) for r in rows]
    assert len(keys) == len(set(keys))
    start = datetime.fromisoformat(days_ago(20)).replace(tzinfo=timezone.utc)
    messages = mock.state.dataset.listening(TOPIC, start, NOW + timedelta(seconds=1))
    # REDDIT isn't in the default network filter.
    assert sum(r["metrics"]["messages_count"] for r in rows if r["topic_id"] == TOPIC) == len(
        [m for m in messages if m["network"] != "REDDIT"])
    assert "REDDIT" not in {r["network"] for r in rows}


def test_listening_network_filter(mock):
    # The live API rejects Listening message requests without a network or profile filter.
    run_read(config_for(mock, start_date=days_ago(1), topic_ids=[TOPIC]), "listening_messages")
    run_read(config_for(mock, start_date=days_ago(1), topic_ids=[TOPIC]), "listening_metrics")
    default = "network.eq(FACEBOOK,INSTAGRAM,YOUTUBE,LINKEDIN,TUMBLR,WWW,TIKTOK,BLUESKY)"
    for suffix in ("/messages", "/metrics"):
        sent = [e for e in requests_to(mock, suffix) if "/listening/" in e["path"]]
        assert sent and all(default in e["body"]["filters"] for e in sent)

    mock.state.reset()
    config = config_for(mock, start_date=days_ago(1), topic_ids=[TOPIC], listening_networks=["INSTAGRAM", "REDDIT"])
    rows = records(run_read(config, "listening_metrics"), "listening_metrics")
    assert rows and {r["network"] for r in rows} <= {"INSTAGRAM", "REDDIT"}
    rows = records(run_read(config, "listening_messages"), "listening_messages")
    assert rows and {r["network"] for r in rows} == {"INSTAGRAM"}


# --- cases --------------------------------------------------------------------------


def test_cases(mock):
    output = run_read(config_for(mock, start_date=days_ago(20)), "cases")
    assert not output.errors
    rows = records(output, "cases")
    ids = [r["case_id"] for r in rows]
    assert ids and len(ids) == len(set(ids))
    start = datetime.fromisoformat(days_ago(20)).replace(tzinfo=timezone.utc)
    assert all(start <= utc(r["updated_time"]) <= NOW for r in rows)
    calls = requests_to(mock, "/cases/filter")
    assert all(e["body"]["timezone"] == "UTC" for e in calls)
    for e in calls:
        start_, end_ = window(e["body"]["filters"][0])
        assert utc(end_ + "Z") - utc(start_ + "Z") < timedelta(days=7)


# --- incremental ----------------------------------------------------------------------


@pytest.mark.parametrize("stream", ["post_analytics", "messages", "cases", "profile_analytics"])
def test_incremental_resumes_from_state_minus_lookback(mock, stream):
    config = config_for(mock, start_date=days_ago(30), lookback_days=3, profile_ids=[FB])
    first = run_read(config, stream)
    assert not first.errors and records(first, stream)
    state = [first.state_messages[-1].state]
    mock.state.reset()
    second = run_read(config, stream, state=state)
    assert not second.errors
    path = {"post_analytics": "/analytics/posts", "messages": "/messages", "cases": "/cases/filter",
            "profile_analytics": "/analytics/profiles"}[stream]
    starts = []
    for e in requests_to(mock, path):
        [range_filter] = [f for f in e["body"]["filters"] if ".in(" in f]
        starts.append(window(range_filter)[0])
    earliest = min(starts)[:10]
    assert days_ago(5) <= earliest <= days_ago(2), earliest
    assert len(records(second, stream)) < len(records(first, stream))


# --- errors -------------------------------------------------------------------------


@pytest.mark.parametrize("status", [429, 202, 500, 503])
def test_transient_errors_are_retried(mock, status):
    mock.state.faults.clear()
    from sprout_mock.server import parse_fault

    mock.state.faults.append(parse_fault({"status": status, "path": "/metadata/customer/users$"}))
    output = run_read(config_for(mock), "users")
    assert not output.errors
    assert len(records(output, "users")) == 5
    assert [e["status"] for e in requests_to(mock, "/users")] == [status, 200]


def test_expired_credentials_mid_sync_are_a_config_error(mock):
    from sprout_mock.server import parse_fault

    mock.state.faults.append(parse_fault({"status": 401, "path": "/metadata/customer/teams$"}))
    output = run_read(config_for(mock), "teams", expecting_exception=True)
    assert output.errors[0].trace.error.failure_type == FailureType.config_error
