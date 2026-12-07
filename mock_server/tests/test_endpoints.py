"""Endpoint behaviour: request validation, filters, fields and paging."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from conftest import C, CUSTOMER

UTC = timezone.utc
PROFILES = C + "/analytics/profiles"
POSTS = C + "/analytics/posts"
MESSAGES = C + "/messages"
TOPIC = "81391723128379"
LMESSAGES = C + f"/listening/topics/{TOPIC}/messages"
LMETRICS = C + f"/listening/topics/{TOPIC}/metrics"
CASES = C + "/cases/filter"
FB, X, BSKY, GMB = 2000002, 2000001, 2000009, 2000010


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# --- metadata


def test_client(client):
    assert client.get("/v1/metadata/client").data == [{"customer_id": CUSTOMER, "name": "Mock Coffee Co."}]


@pytest.mark.parametrize("path, key", [
    ("", "customer_profile_id"), ("/tags", "tag_id"), ("/groups", "group_id"), ("/users", "id"),
    ("/topics", "id"), ("/teams", "id"), ("/queues", "id"),
])
def test_metadata(client, path, key):
    r = client.get(C + "/metadata/customer" + path)
    assert r.status == 200 and "paging" not in r.body
    assert r.data and all(key in row for row in r.data)


def test_profiles_have_groups_that_exist(client):
    groups = {g["group_id"] for g in client.get(C + "/metadata/customer/groups").data}
    for profile in client.get(C + "/metadata/customer").data:
        assert set(profile["groups"]) <= groups


# --- profile analytics


def profiles_body(ids=(FB,), period="2026-11-01..2026-11-30", metrics=("impressions", "followers_gained"), **kw):
    return {"filters": [f"customer_profile_id.eq({', '.join(map(str, ids))})", f"reporting_period.in({period})"],
            "metrics": list(metrics), **kw}


def test_profile_analytics_rows(client):
    r = client.post(PROFILES, profiles_body(ids=(FB, X)))
    assert r.status == 200
    assert r.body["paging"] == {"current_page": 1, "total_pages": 1}
    assert len(r.data) == 60
    first = r.data[0]
    assert first["dimensions"] == {"reporting_period.by(day)": "2026-11-01", "customer_profile_id": FB}
    assert set(first["metrics"]) <= {"impressions", "followers_gained"}


def test_profile_analytics_exclusive_end(client):
    assert len(client.post(PROFILES, profiles_body(period="2026-11-01...2026-11-30")).data) == 29


def test_profile_analytics_no_future_days(client):
    days = {row["dimensions"]["reporting_period.by(day)"] for row in
            client.post(PROFILES, profiles_body(period="2026-12-01..2026-12-31")).data}
    assert max(days) == "2026-12-06"


def test_profile_analytics_unsupported_networks(client):
    # No "Owned Profile Metrics" table in the docs for Google My Business and Bluesky. The
    # message is the live API's.
    r = client.post(PROFILES, profiles_body(ids=(FB, GMB, BSKY)))
    assert r.status == 400
    assert r.body["error"] == f"Customer Profiles not a supported type: [{GMB}, {BSKY}]"


def test_profile_analytics_paging(client):
    body = profiles_body(ids=(FB, X), limit=25)
    first = client.post(PROFILES, body)
    assert first.body["paging"] == {"current_page": 1, "total_pages": 3}
    last = client.post(PROFILES, {**body, "page": 3})
    assert len(last.data) == 10
    assert client.post(PROFILES, {**body, "page": 4}).status == 400


@pytest.mark.parametrize("body, status", [
    (profiles_body(period="2025-01-01..2026-01-02"), 400),
    (profiles_body(metrics=("nope",)), 400),
    (profiles_body(metrics=()), 400),
    ({"filters": ["reporting_period.in(2026-11-01..2026-11-02)"], "metrics": ["impressions"]}, 400),
    ({"filters": [f"customer_profile_id.eq({FB})"], "metrics": ["impressions"]}, 400),
    (profiles_body(ids=(FB, 42)), 403),
    (profiles_body(ids=range(101)), 400),
    (profiles_body(limit=0), 400),
    (profiles_body(page="1"), 400),
    ({**profiles_body(), "filters": profiles_body()["filters"] + ["foo.eq(1)"]}, 400),
])
def test_profile_analytics_validation(client, body, status):
    r = client.post(PROFILES, body)
    assert r.status == status and r.error


# --- post analytics


def posts_body(created="2026-10-01..2026-12-06T23:59:59", ids=(FB,), **kw):
    return {"filters": [f"customer_profile_id.eq({', '.join(map(str, ids))})", f"created_time.in({created})"], **kw}


def test_posts_without_fields_return_guid_only(client):
    r = client.post(POSTS, posts_body())
    assert r.data and all(list(row) == ["guid"] for row in r.data)


def test_posts_fields_and_metrics(client):
    r = client.post(POSTS, posts_body(fields=["created_time", "from.name", "internal", "internal.sent_by.email"],
                                      metrics=["lifetime.impressions", "lifetime.likes"], limit=3))
    row = r.data[0]
    assert set(row) == {"created_time", "from", "internal", "metrics"}
    assert set(row["from"]) == {"name"}
    assert set(row["internal"]) == {"tags", "sent_by"}
    assert set(row["internal"]["sent_by"]) == {"id", "email"}
    assert set(row["metrics"]) <= {"lifetime.impressions", "lifetime.likes"}


def test_posts_parent_field_returns_whole_object(client):
    row = client.post(POSTS, posts_body(fields=["from.name", "from"], limit=1)).data[0]
    assert set(row["from"]) == {"guid", "name", "profile_picture", "screen_name"}


@pytest.mark.parametrize("body", [
    posts_body(fields=["nope"]),
    posts_body(fields=["case_id"]),  # messages-only field
    posts_body(fields="guid"),
    posts_body(metrics=["impressions"]),  # a profile metric
    posts_body(limit=101),
    posts_body(sort=["text:asc"]),
    posts_body(sort=["created_time:up"]),
    posts_body(timezone="Mars/Olympus"),
    {"filters": [f"customer_profile_id.eq({FB})"]},
    {"filters": ["created_time.in(2026-11-01..2026-11-02)"]},
])
def test_posts_validation(client, body):
    assert client.post(POSTS, body).status == 400


def test_posts_default_sort_is_newest_first(client):
    times = [row["created_time"] for row in client.post(POSTS, posts_body(fields=["created_time"])).data]
    assert times == sorted(times, reverse=True)


def walk_pages(client, path, body):
    rows, page = [], 1
    while True:
        r = client.post(path, {**body, "page": page})
        assert r.status == 200, r.body
        rows += r.data
        if r.body["paging"]["current_page"] >= r.body["paging"]["total_pages"]:
            return rows
        page += 1


def walk_guid_cursor(client, body):
    rows, requests = [], 0
    while True:
        filters = body["filters"] + ([f"guid.gt({rows[-1]['guid']})"] if rows else [])
        r = client.post(POSTS, {**body, "filters": filters, "sort": ["guid:asc"]})
        requests += 1
        assert r.status == 200, r.body
        assert r.body["paging"]["current_page"] == 1
        if not r.data:
            return rows, requests
        rows += r.data


def test_posts_page_and_guid_cursor_return_the_same_posts(client):
    body = posts_body(ids=(FB, X), fields=["guid", "created_time"], limit=20)
    paged = walk_pages(client, POSTS, body)
    cursor, requests = walk_guid_cursor(client, body)
    assert len({p["guid"] for p in paged}) == len(paged)
    assert [p["guid"] for p in cursor] == sorted(p["guid"] for p in paged)
    assert requests == len(paged) // 20 + 1 + (0 if len(paged) % 20 else 0)


def test_posts_guid_cursor_descending(client):
    body = posts_body(fields=["guid"], limit=5)
    first = client.post(POSTS, {**body, "sort": ["guid:desc"]}).data
    last = first[-1]["guid"]
    nxt = client.post(POSTS, {**body, "sort": ["guid:desc"], "filters": body["filters"] + [f"guid.lt({last})"]}).data
    assert nxt[0]["guid"] < last


def test_posts_guid_cursor_paging_describes_whole_set(client):
    body = posts_body(fields=["guid"], limit=5, sort=["guid:asc"])
    full = client.post(POSTS, body).body["paging"]
    first = client.post(POSTS, body).data
    after = client.post(POSTS, {**body, "filters": body["filters"] + [f"guid.gt({first[-1]['guid']})"]})
    assert after.body["paging"] == full


@pytest.mark.parametrize("extra, kw", [
    (["guid.gte(a)"], {"sort": ["guid:asc"]}),
    (["guid.gt(a)"], {"sort": ["guid:desc"]}),
    (["guid.gt(a)"], {"sort": ["created_time:asc"]}),
    (["guid.gt(a)"], {"sort": ["guid:asc"], "page": 1}),
    (["guid.gt(a)", "guid.lt(z)"], {"sort": ["guid:asc"]}),
    (["guid.gt(a), post_type.eq(TWEET)"], {"sort": ["guid:asc"]}),
    (["guid.in(a..z)"], {"sort": ["guid:asc"]}),
])
def test_posts_guid_cursor_rules(client, extra, kw):
    body = posts_body()
    r = client.post(POSTS, {**body, "filters": body["filters"] + extra, **kw})
    assert r.status == 400


def test_posts_guid_equality_and_tag_filters(client):
    rows = client.post(POSTS, posts_body(fields=["guid", "internal.tags.id"], limit=100)).data
    target = rows[0]["guid"]
    only = client.post(POSTS, {**posts_body(fields=["guid"]), "filters": posts_body()["filters"] + [f"guid.eq({target})"]}).data
    assert [r["guid"] for r in only] == [target]
    tagged = client.post(POSTS, {**posts_body(fields=["internal.tags.id"], limit=100),
                                 "filters": posts_body()["filters"] + ["internal.tags.id.eq(300001)"]}).data
    assert tagged and all({"id": 300001} in r["internal"]["tags"] for r in tagged)
    assert len(tagged) < len(rows)


def test_posts_timezone_shifts_the_window(client):
    body = posts_body(created="2026-11-10..2026-11-10", fields=["created_time"], limit=100)
    utc = {r["created_time"] for r in client.post(POSTS, body).data}
    chicago = client.post(POSTS, {**body, "timezone": "America/Chicago"}).data
    start = datetime(2026, 11, 10, tzinfo=ZoneInfo("America/Chicago"))
    assert all(start <= ts(r["created_time"]) < start + timedelta(days=1) for r in chicago)
    assert utc != {r["created_time"] for r in chicago}


def test_posts_unsupported_networks(client):
    # Google My Business has no "Post Metrics" table in the docs; Bluesky has one.
    r = client.post(POSTS, posts_body(ids=(GMB,), created="2026-11-20..2026-12-06"))
    assert r.status == 400 and r.body["error"] == f"Customer Profiles not a supported type: [{GMB}]"
    assert client.post(POSTS, posts_body(ids=(BSKY,), created="2026-11-20..2026-12-06")).status == 200


def test_posts_result_cap(client):
    ids = range(2000001, 2000010)  # every profile but Google My Business
    r = client.post(POSTS, posts_body(ids=ids, created="2024-01-01..2026-12-06", limit=1))
    assert r.body["paging"]["total_pages"] == 10_000


def test_posts_metrics_unavailable_for_network_are_omitted(client):
    row = client.post(POSTS, posts_body(ids=(BSKY,), created="2026-11-20..2026-12-06",
                                        metrics=["lifetime.video_view_time"], limit=1)).data[0]
    assert row["metrics"] == {}


# --- messages


def messages_body(group=100001, created="2026-11-25..2026-12-06T23:59:59", **kw):
    return {"filters": [f"group_id.eq({group})", f"created_time.in({created})"], **kw}


def walk_cursor(client, path, body):
    rows, r = [], client.post(path, body)
    while True:
        assert r.status == 200, r.body
        rows += r.data
        if "paging" not in r.body:
            return rows
        r = client.post(path, {**body, "page_cursor": r.body["paging"]["next_cursor"]})


def test_messages_cursor_walk(client):
    body = messages_body(fields=["guid", "created_time", "customer_profile_id"], sort=["created_time:asc"], limit=25)
    rows = walk_cursor(client, MESSAGES, body)
    assert len(rows) > 50
    assert len({r["guid"] for r in rows}) == len(rows)
    times = [r["created_time"] for r in rows]
    assert times == sorted(times)
    groups = {p["customer_profile_id"]: p["groups"] for p in client.get(C + "/metadata/customer").data}
    assert all(100001 in groups[r["customer_profile_id"]] for r in rows)
    everything = client.post(MESSAGES, {**body, "limit": 100})
    assert len(rows) <= 100 or "paging" in everything.body


def test_messages_default_sort_desc_and_limit(client):
    r = client.post(MESSAGES, messages_body(fields=["created_time"]))
    assert len(r.data) == 50
    times = [row["created_time"] for row in r.data]
    assert times == sorted(times, reverse=True)


def test_messages_guid_only_without_fields(client):
    assert all(list(r) == ["guid"] for r in client.post(MESSAGES, messages_body()).data)


def test_messages_fields(client):
    rows = client.post(MESSAGES, messages_body(fields=["inbox_permalink", "case_id", "activity_metadata", "language_code",
                                                      "post_category"], limit=100)).data
    assert all(r["inbox_permalink"].startswith("https://app.sproutsocial.com/inbox/100001/") for r in rows)
    assert any(r.get("case_id") for r in rows)
    assert {r["post_category"] for r in rows} >= {"POST", "COMMENT"}


@pytest.mark.parametrize("body, status", [
    ({"filters": ["created_time.in(2026-11-01..2026-11-02)"]}, 400),
    (messages_body(group="100001, 100002"), 400),
    (messages_body(group=999), 403),
    ({"filters": messages_body()["filters"] + ["customer_profile_id.eq(2000002)"]}, 400),  # FB is in group 100002 only
    ({"filters": messages_body()["filters"] + ["customer_profile_id.eq(42)"]}, 403),
    ({"filters": ["group_id.eq(100001)"]}, 400),
    (messages_body(page=1), 400),
    (messages_body(limit=101), 400),
    (messages_body(fields=["is_boosted"]), 400),  # posts-only field
    (messages_body(sort=["guid:asc"]), 400),
    ({"filters": messages_body()["filters"] + ["action_last_update_time.in(2026-11-01..2026-11-30)"]}, 400),
    ({"filters": messages_body()["filters"] + ["message_id.eq(x:1)"]}, 400),
    ({}, 400),
])
def test_messages_validation(client, body, status):
    r = client.post(MESSAGES, body)
    assert r.status == status, r.body


def test_messages_invalid_cursor(client):
    body = messages_body(limit=10)
    cursor = client.post(MESSAGES, body).body["paging"]["next_cursor"]
    assert client.post(MESSAGES, {**body, "page_cursor": "nope"}).error == "Invalid page_cursor"
    assert client.post(MESSAGES, {**body, "page_cursor": cursor[:-2] + "xx"}).status == 400
    assert client.post(MESSAGES, {**body, "limit": 20, "page_cursor": cursor}).status == 400


def test_messages_filters(client):
    body = messages_body(fields=["post_type", "internal.tags.id", "language_code", "from.guid"], limit=100)
    rows = walk_cursor(client, MESSAGES, {**body, "filters": body["filters"] + ["post_type.eq(TWEET, THREADS_REPLY)"]})
    assert rows and {r["post_type"] for r in rows} <= {"TWEET", "THREADS_REPLY"}
    rows = walk_cursor(client, MESSAGES, {**body, "filters": body["filters"] + ["tag_id.eq(300002)"]})
    assert rows and all({"id": 300002} in r["internal"]["tags"] for r in rows)
    rows = walk_cursor(client, MESSAGES, {**body, "filters": body["filters"] + ["language_code.eq(pt)"]})
    assert rows and {r["language_code"] for r in rows} == {"pt"}


def test_messages_action_last_update_time(client):
    body = messages_body(fields=["activity_metadata", "post_category"], limit=100)
    rows = walk_cursor(client, MESSAGES, {**body, "filters": body["filters"] + ["action_last_update_time.in(2026-11-28..2026-12-06)"]})
    assert rows and all(r["activity_metadata"] for r in rows)
    start = datetime(2026, 11, 28, tzinfo=UTC)
    assert all(ts(r["activity_metadata"][0]["time"]) >= start for r in rows)


def test_messages_by_id(client):
    rows = client.post(MESSAGES, messages_body(fields=["guid", "text"], limit=3)).data
    guids = ", ".join(r["guid"] for r in rows)
    found = client.post(MESSAGES, {"filters": [f"message_id.eq({guids}, nope:1)"], "fields": ["guid", "text"]}).data
    assert sorted(found, key=lambda r: r["guid"]) == sorted(rows, key=lambda r: r["guid"])


# --- listening


def listening_body(created="2026-12-01..2026-12-01", **kw):
    return {"filters": [f"created_time.in({created})", "network.neq(TWITTER)"], "fields": ["created_time", "network", "sentiment", "language"], **kw}


def test_listening_messages(client):
    r = client.post(LMESSAGES, listening_body(metrics=["likes", "messages_count"], limit=5))
    row = r.data[0]
    assert set(row) == {"guid", "created_time", "network", "listening_metadata", "metrics"}
    assert set(row["listening_metadata"]) == {"sentiment", "language"}
    assert row["metrics"]["messages_count"] == 1
    assert r.body["paging"]["current_page"] == 1 and r.body["paging"]["total_pages"] > 1


def test_listening_messages_paging_excludes_reddit_and_x(client):
    body = listening_body(sort=["created_time:asc"], limit=7)
    rows = walk_pages(client, LMESSAGES, body)
    assert len({r["guid"] for r in rows}) == len(rows)
    assert not {r["network"] for r in rows} & {"REDDIT", "TWITTER"}
    assert [r["created_time"] for r in rows] == sorted(r["created_time"] for r in rows)
    assert client.post(LMESSAGES, {**body, "page": 999}).status == 400


def test_listening_messages_filters(client):
    body = listening_body(fields=["network", "explicit_label", "text"], limit=100)
    rows = client.post(LMESSAGES, {**body, "filters": body["filters"] + ["network.eq(INSTAGRAM, YOUTUBE)"]}).data
    assert rows and {r["network"] for r in rows} <= {"INSTAGRAM", "YOUTUBE"}
    rows = client.post(LMESSAGES, {**body, "filters": body["filters"] + ["explicit_label.exists(false), explicit_label.eq(false)"]}).data
    assert rows and all(r["listening_metadata"]["explicit_label"] is False for r in rows)
    rows = client.post(LMESSAGES, {**body, "metrics": ["likes"], "filters": body["filters"] + ["likes.gt(400)"]}).data
    assert rows and all(r["metrics"]["likes"] > 400 for r in rows)
    rows = client.post(LMESSAGES, {**body, "filters": body["filters"] + ["profile.eq(2000001)"]}).data
    assert rows == []


@pytest.mark.parametrize("body, status", [
    ({"filters": ["created_time.in(2026-12-01..2026-12-01)"]}, 400),
    (listening_body(fields=[]), 400),
    (listening_body(fields=["customer_profile_id"]), 400),
    (listening_body(metrics=["lifetime.likes"]), 400),
    ({**listening_body(), "filters": []}, 400),
    # The live API requires a network or a profile filter on messages.
    ({**listening_body(), "filters": ["created_time.in(2026-12-01..2026-12-01)"]}, 400),
    ({**listening_body(), "filters": ["created_time.in(2026-12-01..2026-12-01)", "profile.eq(1)"]}, 200),
    ({**listening_body(), "filters": ["created_time.in(2026-12-01..2026-12-01)", "guid.gt(1)"]}, 400),
])
def test_listening_messages_validation(client, body, status):
    assert client.post(LMESSAGES, body).status == status


def test_unknown_topic(client):
    assert client.post(C + "/listening/topics/1/messages", listening_body()).status == 403
    assert client.post(C + "/listening/topics/1/metrics", {"metrics": ["likes"]}).status == 403


def test_listening_metrics_by_day_and_network(client):
    r = client.post(LMETRICS, {"filters": ["created_time.in(2026-11-28..2026-11-30)"], "timezone": "America/Chicago",
                               "metrics": ["messages_count", "likes", "authors_count"],
                               "dimensions": ["created_time.by(day)", "network"]})
    assert r.status == 200 and r.body["paging"] == {}
    days = {row["dimensions"]["created_time"] for row in r.data}
    assert days == {f"2026-11-{d}T00:00:00-06:00" for d in (28, 29, 30)}
    assert all(isinstance(v, float) for row in r.data for v in row["metrics"].values())
    assert "REDDIT" in {row["dimensions"]["network"] for row in r.data}


def test_listening_metrics_match_messages(client):
    filters = ["created_time.in(2026-12-01..2026-12-01)", "network.neq(REDDIT)"]
    total = client.post(LMETRICS, {"filters": filters, "metrics": ["messages_count", "likes"]}).data
    rows = walk_pages(client, LMESSAGES, {"filters": filters, "fields": ["guid"], "metrics": ["likes"], "limit": 100})
    assert total[0]["metrics"] == {"messages_count": float(len(rows)), "likes": float(sum(r["metrics"]["likes"] for r in rows))}


def test_listening_metrics_by_month_and_sentiment(client):
    r = client.post(LMETRICS, {"filters": ["created_time.in(2026-10-15..2026-11-14)"], "metrics": ["message_count"],
                               "dimensions": ["created_time.by(month)", "sentiment"]})
    assert {row["dimensions"]["created_time"] for row in r.data} == {"2026-10-01T00:00:00+00:00", "2026-11-01T00:00:00+00:00"}
    assert {row["dimensions"]["sentiment"] for row in r.data} <= {"positive", "neutral", "negative", "unclassified"}


@pytest.mark.parametrize("body", [
    {"filters": ["created_time.in(2026-12-01..2026-12-01)"]},
    {"filters": ["created_time.in(2026-12-01..2026-12-01)"], "metrics": ["nope"]},
    {"filters": ["created_time.in(2026-12-01..2026-12-01)"], "metrics": ["likes"], "dimensions": ["text"]},
    {"filters": ["created_time.in(2026-12-01..2026-12-01)"], "metrics": ["likes"], "page": 1},
])
def test_listening_metrics_validation(client, body):
    assert client.post(LMETRICS, body).status == 400


# --- cases


def cases_body(updated="2026-11-29..2026-12-05T23:59:59", **kw):
    return {"filters": [f"updated_time.in({updated})"], **kw}


def test_cases_by_updated_time(client):
    rows = walk_cursor(client, CASES, cases_body(sort=["updated_time:asc"], limit=10))
    assert len(rows) > 10 and len({r["case_id"] for r in rows}) == len(rows)
    chicago = ZoneInfo("America/Chicago")
    start, end = datetime(2026, 11, 29, tzinfo=chicago), datetime(2026, 12, 6, tzinfo=chicago)
    updated = [ts(r["updated_time"]) for r in rows]
    assert all(start <= u < end for u in updated)
    assert updated == sorted(updated)
    assert not any(k.startswith("_") for r in rows for k in r)


def test_cases_default_sort_created_desc(client):
    rows = client.post(CASES, cases_body()).data
    created = [r["created_time"] for r in rows]
    assert created == sorted(created, reverse=True)


def test_cases_filters(client):
    body = cases_body(limit=100)
    rows = walk_cursor(client, CASES, {**body, "filters": body["filters"] + ["status.eq(OPEN, ON_HOLD)", "type.eq(SUPPORT, GENERAL)"]})
    assert rows and {r["status"] for r in rows} <= {"OPEN", "ON_HOLD"} and {r["type"] for r in rows} <= {"support", "general"}
    queue = rows[0]["queue_id"]
    rows = walk_cursor(client, CASES, {**body, "filters": body["filters"] + [f"queue_id.eq({queue})"]})
    assert rows and {r["queue_id"] for r in rows} == {queue}


def test_cases_by_created_and_by_id(client):
    rows = client.post(CASES, {"filters": ["created_time.in(2026-12-01..2026-12-03)"], "limit": 5}).data
    ids = [r["case_id"] for r in rows]
    found = client.post(CASES, {"filters": [f"case_id.eq({', '.join(ids)}, 1)"], "limit": 100}).data
    assert sorted(r["case_id"] for r in found) == sorted(ids)


def test_cases_message_link(client):
    case = client.post(CASES, cases_body(limit=1)).data[0]
    guid = case["messages"][0]["guid"]
    message = client.post(MESSAGES, {"filters": [f"message_id.eq({guid})"], "fields": ["case_id"]}).data[0]
    assert message["case_id"] == case["case_id"]
    by_message = client.post(CASES, {"filters": cases_body()["filters"] + [f"message_id.eq({guid})"]}).data
    assert [c["case_id"] for c in by_message] == [case["case_id"]]


@pytest.mark.parametrize("body", [
    {},
    {"filters": ["status.eq(OPEN)"]},
    cases_body(updated="2026-11-20..2026-11-28"),
    {"filters": ["created_time.in(2026-11-20..2026-11-21)", "updated_time.in(2026-11-19..2026-11-22)"]},
    {"filters": ["case_id.eq(1)", "status.eq(OPEN)"]},
    cases_body(page=1),
    cases_body(limit=101),
    cases_body(sort=["priority:asc"]),
    {"filters": ["updated_time.in(2026-11-20..2026-11-21)", "nope.eq(1)"]},
])
def test_cases_validation(client, body):
    assert client.post(CASES, body).status == 400


def test_posts_at_most_50_per_response(client):
    # "Pagination is based on 50 messages per response", while limit takes up to 100.
    body = posts_body(ids=(FB, X), created="2026-01-01..2026-12-06", limit=100)
    r = client.post(POSTS, body)
    assert len(r.data) == 50
    cursor = client.post(POSTS, {**body, "sort": ["guid:asc"]})
    assert len(cursor.data) == 50


def test_listening_metrics_default_limit_is_50(client):
    body = {"filters": ["created_time.in(2026-11-01..2026-11-30)"], "metrics": ["messages_count"],
            "dimensions": ["created_time.by(day)", "network"]}
    assert len(client.post(LMETRICS, body).data) == 50
    assert len(client.post(LMETRICS, {**body, "limit": 1000}).data) > 50
