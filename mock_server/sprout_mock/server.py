"""HTTP server that imitates the Sprout Social API.

Endpoints, request validation, paging, auth and rate limits follow the public
API docs. Where the docs are silent or contradict themselves, the choice made
here is noted next to the code and in the README.

Besides the API, a few control endpoints let tests drive the mock:

- ``GET /_mock/health``
- ``GET /_mock/requests`` (``?path=<regex>``), ``DELETE /_mock/requests``: the request log.
- ``GET /_mock/faults``, ``POST /_mock/faults``, ``DELETE /_mock/faults``: queued
  error responses, served instead of the real answer to the next matching requests.
- ``POST /_mock/reset``: clears the log, the faults and the rate limit buckets.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import filters as F
from .data import ALL_POST_METRICS, ALL_PROFILE_METRICS, METRICS, TOPIC_METRICS, UTC, Dataset, days_between

API_VERSION = "1.1"
SERVER_VERSION = "1.1.3018"
OAUTH_TOKEN_PATH = "/oauth2/84e39c75-d770-45d9-90a9-7b79e3037d2c/v1/token"
RESULT_CAP = 10_000
GMB_DAYS = 30
POSTS_PER_RESPONSE = 50
TOPIC_METRICS_DEFAULT_LIMIT = 50


class ApiError(Exception):
    def __init__(self, status: int, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or {}


def bad_request(message: str) -> ApiError:
    return ApiError(400, message)


# --- fields ----------------------------------------------------------------

MESSAGE_FIELDS = {
    "content_category", "created_time", "from.guid", "from.name", "from.profile_picture",
    "from.screen_name", "guid", "customer_profile_id", "internal.tags.id", "internal.sent_by.id",
    "internal.sent_by.email", "internal.sent_by.first_name", "internal.sent_by.last_name",
    "post_type", "post_category", "network", "perma_link", "profile_guid", "text", "title",
    "clickthrough_link.name", "clickthrough_link.long", "clickthrough_link.short", "hashtags",
    "visual_media",
}
POSTS_ONLY_FIELDS = {"pinterest.board_name", "is_boosted"}
MESSAGES_ONLY_FIELDS = {
    "inbox_permalink", "activity_metadata", "case_id", "language_code", "publishing_post_id",
    "review_ratings", "facebook.video_tracking_info",
}
LISTENING_FIELDS = {
    "content_category", "created_time", "from.guid", "from.name", "from.profile_picture",
    "from.screen_name", "from.profile_url", "from.followers_count", "guid", "network", "perma_link",
    "profile_guid", "text", "title", "hashtags", "visual_media", "sentiment", "sentiment_raw",
    "language", "location.city", "location.province", "location.country", "source.name",
    "source.url", "parent_message_id", "explicit_label", "explicit_probability", "mentions",
    "emoticons", "keywords", "related_words", "document.theme_ids",
}
# Arrays of maps whose inner keys aren't listed in the docs: any sub-path is accepted.
OPEN_FIELDS = {"visual_media", "activity_metadata", "review_ratings", "facebook.video_tracking_info"}
# The docs' listening example nests these under listening_metadata, while the
# field table lists them top-level. The mock follows the example.
LISTENING_METADATA = {"sentiment", "explicit_label", "language"}
LISTENING_DIMENSIONS = {
    "created_time.by(day)", "created_time.by(month)", "visual_media.media_type", "distribution_type",
    "network", "sentiment", "language", "explicit_label", "location.city", "location.province",
    "location.country",
}


def field_tree(fields: Any, allowed: set[str], *, shorthand: dict[str, list[str]] | None = None) -> dict:
    """Validate a ``fields`` list and turn it into a nested projection tree."""
    if not isinstance(fields, list) or not all(isinstance(f, str) and f for f in fields):
        raise bad_request("fields must be a list of field names")
    tree: dict = {}
    for name in fields:
        name = name.strip()
        expanded = (shorthand or {}).get(name, [name])
        valid = (name in allowed
                 or any(a.startswith(name + ".") for a in allowed)
                 or any(name.startswith(o + ".") for o in OPEN_FIELDS if o in allowed))
        if not valid:
            raise bad_request(f"Invalid field: {name}")
        for path in expanded:
            # An empty node means "the whole value": a requested parent wins
            # over its children, whatever the order.
            node = tree
            for part in path.split("."):
                if node.get(part) == {}:
                    break
                node = node.setdefault(part, {})
            else:
                node.clear()
    return tree


def project(value: Any, tree: dict) -> Any:
    if not tree or value is None:
        return value
    if isinstance(value, list):
        return [project(v, tree) for v in value]
    if isinstance(value, dict):
        return {k: project(value[k], sub) for k, sub in tree.items() if k in value}
    return value


def public(record: dict) -> dict:
    return {k: v for k, v in record.items() if not k.startswith("_")}


def resolve(record: Any, path: str) -> Any:
    """Value at a dotted path; lists along the way are flattened."""
    values, is_list = [record], False
    for part in path.split("."):
        nxt = []
        for v in values:
            if isinstance(v, list):
                is_list = True
                nxt.extend(x.get(part) for x in v if isinstance(x, dict))
            elif isinstance(v, dict):
                nxt.append(v.get(part))
            else:
                nxt.append(None)
        values = nxt
    flat = []
    for v in values:
        if isinstance(v, list):
            is_list = True
            flat.extend(v)
        else:
            flat.append(v)
    if is_list:
        return [v for v in flat if v is not None]
    return flat[0] if flat else None


# --- request helpers --------------------------------------------------------


def get_timezone(body: dict, default: str = "UTC") -> tzinfo:
    name = body.get("timezone", default)
    if not isinstance(name, str):
        raise bad_request("timezone must be a string")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise bad_request(f"Invalid timezone: {name}") from None


def get_int(body: dict, key: str, default: int, low: int, high: int) -> int:
    value = body.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise bad_request(f"{key} must be an integer")
    if not low <= value <= high:
        raise bad_request(f"{key} must be between {low} and {high}")
    return value


def get_list(body: dict, key: str, *, required: bool = False) -> list[str]:
    value = body.get(key)
    if value is None:
        if required:
            raise bad_request(f"{key} is required")
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise bad_request(f"{key} must be a list of strings")
    if required and not value:
        raise bad_request(f"{key} must not be empty")
    return [v.strip() for v in value]


def get_sort(body: dict, allowed: set[str], default: str) -> list[tuple[str, bool]]:
    """Sort as [(field, descending)]."""
    out = []
    for entry in get_list(body, "sort") or [default]:
        name, _, direction = entry.partition(":")
        direction = direction.strip().lower() or "asc"
        if name.strip() not in allowed or direction not in ("asc", "desc"):
            raise bad_request(f"Invalid sort: {entry}")
        out.append((name.strip(), direction == "desc"))
    return out


def sort_records(records: list[dict], sort: list[tuple[str, bool]], getter: Callable[[dict, str], Any]) -> list[dict]:
    for name, descending in reversed(sort):
        records.sort(key=lambda r: (getter(r, name) is None, getter(r, name) or 0), reverse=descending)
    return records


def single_range(groups: list[F.Group], name: str, tz: tzinfo, *, required: bool, max_days: int | None = None) -> F.TimeRange | None:
    conditions = F.conditions_for(groups, name)
    if not conditions:
        if required:
            raise bad_request(f"A {name}.in(start..end) filter is required")
        return None
    if len(conditions) > 1:
        raise bad_request(f"Only one {name} filter is allowed")
    window = F.time_range(conditions[0], tz)
    if max_days is not None and window.length > timedelta(days=max_days):
        raise bad_request(f"{name} range must not be longer than {max_days} days")
    return window


def int_args(condition: F.Condition) -> list[int]:
    try:
        return [int(a) for a in condition.args]
    except ValueError:
        raise bad_request(f"Expected integer ids in {condition}") from None


def check_filter_fields(groups: list[F.Group], allowed: Callable[[str], bool]) -> None:
    for group in groups:
        for c in group:
            if not allowed(c.field):
                raise bad_request(f"Unsupported filter field: {c.field}")


def page_paging(total: int, page: int, limit: int) -> tuple[int, int, int]:
    """(start, end, total_pages) of a page; 10k results at most."""
    total = min(total, RESULT_CAP)
    total_pages = max(1, math.ceil(total / limit))
    if page > total_pages:
        raise bad_request(f"Requested page {page} is greater than total_pages {total_pages}")
    start = (page - 1) * limit
    return start, min(start + limit, total), total_pages


# --- state -------------------------------------------------------------------


class TokenBucket:
    def __init__(self, capacity: int, refill_per_second: float):
        self.capacity = capacity
        self.refill = refill_per_second
        self.tokens = float(capacity)
        self.updated = time.monotonic()

    def take(self) -> tuple[bool, int]:
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.refill)
        self.updated = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True, int(self.tokens)
        return False, 0


@dataclass
class Config:
    api_tokens: set[str] = field(default_factory=lambda: {"mock-api-token"})
    client_id: str = "mock-client-id"
    client_secret: str = "mock-client-secret"
    token_ttl: int = 3600
    rate_limit: int = 60  # requests per minute; 0 disables
    secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    log_size: int = 10_000
    quiet: bool = False


@dataclass
class Fault:
    status: int
    body: Any
    headers: dict[str, str]
    path: re.Pattern | None
    method: str | None
    times: int
    delay: float

    def describe(self) -> dict:
        return {"status": self.status, "body": self.body, "headers": self.headers,
                "path": self.path.pattern if self.path else None, "method": self.method,
                "times": self.times, "delay": self.delay}


class MockState:
    def __init__(self, dataset: Dataset, config: Config):
        self.dataset = dataset
        self.config = config
        self.lock = threading.Lock()
        self.buckets: dict[str, TokenBucket] = {}
        self.faults: list[Fault] = []
        self.requests: deque[dict] = deque(maxlen=config.log_size)
        self.request_count = 0

    # tokens
    def _sign(self, data: bytes) -> str:
        return b64(hmac.new(self.config.secret, data, hashlib.sha256).digest())

    def issue_token(self, client_id: str) -> tuple[str, int]:
        now = int(time.time())
        header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        payload = b64(json.dumps({
            "iss": "sprout-mock", "sub": client_id, "scp": ["organization_id"],
            "customer_id": self.dataset.customer_id, "iat": now, "exp": now + self.config.token_ttl,
        }).encode())
        signing_input = f"{header}.{payload}".encode()
        return f"{header}.{payload}.{self._sign(signing_input)}", self.config.token_ttl

    def authenticate(self, authorization: str | None) -> str:
        """Return the kind of credential, or raise 401."""
        if not authorization:
            raise ApiError(401, "Missing Authorization header")
        scheme, _, token = authorization.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            raise ApiError(401, "Authorization header must be: Bearer <token>")
        if token in self.config.api_tokens:
            return "api_token"
        parts = token.split(".")
        if len(parts) == 3:
            expected = self._sign(f"{parts[0]}.{parts[1]}".encode())
            if hmac.compare_digest(expected, parts[2]):
                payload = json.loads(unb64(parts[1]))
                if payload["exp"] <= time.time():
                    raise ApiError(401, "Access token expired")
                return "oauth"
        raise ApiError(401, "Invalid access token")

    # page cursors: signed, bound to the request they were issued for
    def make_cursor(self, offset: int, fingerprint: str) -> str:
        data = b64(json.dumps({"o": offset, "f": fingerprint}).encode())
        return f"{data}.{self._sign(data.encode())[:22]}"

    def read_cursor(self, cursor: Any, fingerprint: str) -> int:
        if not isinstance(cursor, str) or "." not in cursor:
            raise bad_request("Invalid page_cursor")
        data, _, sig = cursor.rpartition(".")
        if not hmac.compare_digest(self._sign(data.encode())[:22], sig):
            raise bad_request("Invalid page_cursor")
        decoded = json.loads(unb64(data))
        if decoded.get("f") != fingerprint:
            raise bad_request("Invalid page_cursor: it belongs to a different request")
        return int(decoded["o"])

    def rate_limit(self, key: str) -> tuple[bool, int]:
        if self.config.rate_limit <= 0:
            return True, self.config.rate_limit
        with self.lock:
            bucket = self.buckets.get(key)
            if bucket is None:
                bucket = self.buckets[key] = TokenBucket(self.config.rate_limit, self.config.rate_limit / 60)
            return bucket.take()

    def next_fault(self, method: str, path: str) -> Fault | None:
        with self.lock:
            for fault in self.faults:
                if (fault.method is None or fault.method == method) and (fault.path is None or fault.path.search(path)):
                    fault.times -= 1
                    if fault.times <= 0:
                        self.faults.remove(fault)
                    return fault
        return None

    def log(self, entry: dict) -> None:
        with self.lock:
            self.request_count += 1
            entry["seq"] = self.request_count
            self.requests.append(entry)

    def reset(self) -> None:
        with self.lock:
            self.faults.clear()
            self.requests.clear()
            self.buckets.clear()


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise bad_request("Invalid page_cursor") from None


def fingerprint(body: dict) -> str:
    rest = {k: v for k, v in body.items() if k != "page_cursor"}
    return hashlib.sha256(json.dumps(rest, sort_keys=True).encode()).hexdigest()[:16]


# --- the API -------------------------------------------------------------------


class SproutApi:
    """Endpoint logic, independent of HTTP."""

    def __init__(self, state: MockState):
        self.state = state

    @property
    def data(self) -> Dataset:
        return self.state.dataset

    def now(self) -> datetime:
        return self.data.now()

    def _customer_profiles(self) -> dict[int, dict]:
        return {p["customer_profile_id"]: p for p in self.data.profiles()}

    def _profile_ids(self, groups: list[F.Group]) -> list[int]:
        conditions = F.conditions_for(groups, "customer_profile_id")
        if len(conditions) != 1 or conditions[0].op != "eq":
            raise bad_request("A single customer_profile_id.eq(...) filter is required")
        ids = int_args(conditions[0])
        if len(ids) > 100:
            raise bad_request("customer_profile_id: at most 100 profiles per request")
        known = self._customer_profiles()
        denied = [i for i in ids if i not in known]
        if denied:
            raise ApiError(403, f"Access denied to profiles: {', '.join(map(str, denied))}")
        return list(dict.fromkeys(ids))

    def _check_analytics_support(self, ids: list[int], kind: str) -> None:
        # The live API rejects a profile whose network the analytics endpoint doesn't cover,
        # with this message. The mock uses the docs' per-network metric tables: no "Owned
        # Profile Metrics" table (Bluesky, Google My Business) means no profile analytics,
        # no "Post Metrics" table (Google My Business) means no post analytics.
        unsupported = [i for i in ids if kind not in METRICS.get(self.data.network_of(i).metrics_name or "", {})]
        if unsupported:
            raise bad_request(f"Customer Profiles not a supported type: [{', '.join(map(str, unsupported))}]")

    # metadata
    def metadata(self, kind: str) -> dict:
        d = self.data
        rows = {
            "customer": d.profiles, "tags": d.tags, "groups": d.groups, "users": d.users,
            "topics": d.topics, "teams": d.teams, "queues": d.queues,
        }[kind]()
        return {"data": rows}

    # analytics
    def profile_analytics(self, body: dict) -> dict:
        groups = F.parse_filters(body.get("filters"))
        check_filter_fields(groups, lambda f: f in ("customer_profile_id", "reporting_period"))
        ids = self._profile_ids(groups)
        self._check_analytics_support(ids, "profile")
        conditions = F.conditions_for(groups, "reporting_period")
        if len(conditions) != 1:
            raise bad_request("A single reporting_period.in(start..end) filter is required")
        period = F.time_range(conditions[0], UTC)
        if period.length > timedelta(days=366):
            raise bad_request("reporting_period must not be longer than 1 year")
        metrics = get_list(body, "metrics", required=True)
        unknown = [m for m in metrics if m not in ALL_PROFILE_METRICS]
        if unknown:
            raise bad_request(f"Invalid metrics: {', '.join(unknown)}")
        page = get_int(body, "page", 1, 1, 10**6)
        limit = get_int(body, "limit", 1000, 1, 1000)

        today = self.now().date()
        days = [d for d in days_between(period.start, period.end) if self.data.first_day <= d <= today]
        rows = [(day, pid) for day in days for pid in ids]
        start, end, total_pages = page_paging(len(rows), page, limit)
        data = [{"dimensions": {"reporting_period.by(day)": day.isoformat(), "customer_profile_id": pid},
                 "metrics": self.data.profile_day_metrics(pid, day, metrics)}
                for day, pid in rows[start:end]]
        return {"data": data, "paging": {"current_page": page, "total_pages": total_pages}}

    def post_analytics(self, body: dict) -> dict:
        groups = F.parse_filters(body.get("filters"))
        allowed_fields = MESSAGE_FIELDS | POSTS_ONLY_FIELDS
        check_filter_fields(groups, lambda f: f in allowed_fields or f in ("tag_id",)
                            or any(a.startswith(f + ".") for a in allowed_fields))
        tz = get_timezone(body)
        ids = self._profile_ids(groups)
        self._check_analytics_support(ids, "post")
        window = single_range(groups, "created_time", tz, required=True)
        metrics = get_list(body, "metrics")
        unknown = [m for m in metrics if m not in ALL_POST_METRICS]
        if unknown:
            raise bad_request(f"Invalid metrics: {', '.join(unknown)}")
        tree = field_tree(body["fields"], allowed_fields, shorthand={"internal": ["internal.tags.id", "internal.sent_by.id"]}) \
            if "fields" in body else {"guid": {}}
        # The docs give limit as an option, with 100 as example value, but also say "pagination
        # is based on 50 messages per response": the mock accepts up to 100 and returns at most
        # 50 posts per response, so clients can't take a short page for the last one.
        limit = min(get_int(body, "limit", 50, 1, 100), POSTS_PER_RESPONSE)
        sort = get_sort(body, {"created_time", "guid"}, "created_time:desc")
        cursor = self._guid_cursor(groups, sort, body)

        records = self.data.posts(ids, window.start, window.end)
        aliases = {"created_time": "_created", "tag_id": "internal.tags.id"}
        others = [g for g in groups if g is not cursor]
        records = [r for r in records if F.matches(others, lambda f, r=r: resolve(r, aliases.get(f, f)), tz)]
        total = len(records)

        def getter(r: dict, name: str) -> Any:
            return r["_created"] if name == "created_time" else r[name]

        if cursor is not None:
            # The cursor's sort fully determines the order; paging describes the whole set.
            condition = cursor[0]
            descending = condition.op == "lt"
            records = [r for r in records if F.evaluate(condition, r["guid"], tz)]
            records.sort(key=lambda r: r["guid"], reverse=descending)
            page_records = records[:limit]
            paging = {"current_page": 1, "total_pages": max(1, math.ceil(min(total, RESULT_CAP) / limit))}
        else:
            page = get_int(body, "page", 1, 1, 10**6)
            records = sort_records(records, sort, getter)
            start, end, total_pages = page_paging(total, page, limit)
            page_records = records[start:end]
            paging = {"current_page": page, "total_pages": total_pages}

        data = []
        for record in page_records:
            out = project(public(record), tree)
            if metrics:
                out["metrics"] = self.data.post_metrics(record, metrics)
            data.append(out)
        return {"data": data, "paging": paging}

    def _guid_cursor(self, groups: list[F.Group], sort: list[tuple[str, bool]], body: dict) -> F.Group | None:
        ranges = [(g, c) for g in groups for c in g if c.field == "guid" and c.op in ("gt", "gte", "lt", "lte", "in")]
        if not ranges:
            return None
        if len(ranges) > 1:
            raise bad_request("Only one guid range filter is allowed: guid.gt(<last guid>) with sort guid:asc")
        group, condition = ranges[0]
        if len(group) > 1:
            raise bad_request("A guid range filter can't be combined with other filters in the same OR group")
        if "page" in body:
            raise bad_request("A guid cursor request can't use page")
        expected = {"gt": ("guid", False), "lt": ("guid", True)}.get(condition.op)
        if expected is None or not sort or sort[0] != expected:
            raise bad_request("guid cursor requires guid.gt(...) with sort guid:asc, or guid.lt(...) with sort guid:desc")
        return group

    # messages
    def messages(self, body: dict) -> dict:
        groups = F.parse_filters(body.get("filters"))
        if not groups:
            raise bad_request("filters are required")
        aliases = {"created_time": "_created", "action_last_update_time": "_action_last_update",
                   "tag_id": "internal.tags.id", "message_id": "guid", "group_id": "_group_id"}
        filter_fields = {"group_id", "customer_profile_id", "message_id", "created_time",
                         "action_last_update_time", "post_type", "tag_id", "language_code", "from.guid"}
        check_filter_fields(groups, lambda f: f in filter_fields)
        if "page" in body:
            raise bad_request("Index-based paging is not supported by the messages endpoint: use page_cursor")
        tz = get_timezone(body)
        limit = get_int(body, "limit", 50, 1, 100)
        sort = get_sort(body, {"created_time"}, "created_time:desc")
        has_group = bool(F.conditions_for(groups, "group_id"))
        allowed_fields = MESSAGE_FIELDS | MESSAGES_ONLY_FIELDS
        if "fields" in body:
            tree = field_tree(body["fields"], allowed_fields,
                              shorthand={"internal": ["internal.tags.id", "internal.sent_by.id"]})
        else:
            tree = {"guid": {}}

        message_ids = F.conditions_for(groups, "message_id")
        if message_ids:
            if len(groups) != 1 or len(groups[0]) != 1 or message_ids[0].op != "eq":
                raise bad_request("message_id.eq(...) must be used exclusively of all other filters")
            guids = list(dict.fromkeys(message_ids[0].args))
            if len(guids) > 100:
                raise bad_request("message_id: at most 100 messages per request")
            records = [r for r in map(self.data.message_by_guid, guids) if r is not None]
        else:
            if not has_group:
                # The docs make group_id required unless message_id is used.
                raise bad_request("A group_id.eq(<one group id>) filter is required")
            group_conditions = F.conditions_for(groups, "group_id")
            if len(group_conditions) != 1 or group_conditions[0].op != "eq" or len(group_conditions[0].args) != 1:
                raise bad_request("group_id.eq(...) takes exactly one group id")
            group_id = int_args(group_conditions[0])[0]
            if group_id not in {g["group_id"] for g in self.data.groups()}:
                raise ApiError(403, f"Access denied to group {group_id}")
            in_group = set(self.data.group_profiles(group_id))
            for c in F.conditions_for(groups, "customer_profile_id"):
                ids = int_args(c)
                denied = [i for i in ids if i not in self._customer_profiles()]
                if denied:
                    raise ApiError(403, f"Access denied to profiles: {', '.join(map(str, denied))}")
                outside = [i for i in ids if i not in in_group]
                if outside:
                    raise bad_request(f"Profiles {', '.join(map(str, outside))} don't belong to group {group_id}")
            # created_time isn't marked required in the docs, but the default
            # range isn't documented either: the mock requires it.
            window = single_range(groups, "created_time", tz, required=True)
            action = single_range(groups, "action_last_update_time", tz, required=False)
            if action and action.start < window.start:
                raise bad_request("action_last_update_time range can't be before the created_time range")
            records = self.data.messages(group_id, window.start, window.end)
        gmb_since = self.now() - timedelta(days=GMB_DAYS)
        records = [r for r in records if not (r["network"] == "GOOGLE_MY_BUSINESS" and r["_created"] < gmb_since)]
        records = [r for r in records if F.matches(groups, lambda f, r=r: resolve(r, aliases.get(f, f)), tz)]
        records.sort(key=lambda r: (r["_created"], r["guid"]), reverse=sort[0][1])
        return self._cursor_page(body, records, limit, lambda r: project(public(r), tree))

    def _cursor_page(self, body: dict, records: list[dict], limit: int, render: Callable[[dict], dict]) -> dict:
        fp = fingerprint(body)
        offset = self.state.read_cursor(body["page_cursor"], fp) if "page_cursor" in body else 0
        page = records[offset:offset + limit]
        out: dict[str, Any] = {"data": [render(r) for r in page]}
        if offset + limit < len(records):
            out["paging"] = {"next_cursor": self.state.make_cursor(offset + limit, fp)}
        return out

    # listening
    def _topic(self, topic_id: str) -> dict:
        topic = next((t for t in self.data.topics() if t["id"] == topic_id), None)
        if topic is None:
            raise ApiError(403, f"Access denied to topic {topic_id}")
        return topic

    def _listening_records(self, topic_id: str, body: dict, tz: tzinfo) -> tuple[list[F.Group], list[dict]]:
        groups = F.parse_filters(body.get("filters"))
        for g in groups:
            for c in g:
                if c.field == "guid" and c.op in ("gt", "gte", "lt", "lte", "in"):
                    raise bad_request("guid range filters are not supported on listening endpoints")
        window = single_range(groups, "created_time", tz, required=True)
        records = self.data.listening(topic_id, window.start, window.end)
        aliases = {"created_time": "_created", "profile": "_profile"}

        def getter(r: dict, f: str) -> Any:
            if f in r.get("_metrics", {}):
                return r["_metrics"][f]
            return resolve(r, aliases.get(f, f))

        records = [r for r in records if F.matches(groups, lambda f, r=r: getter(r, f), tz)]
        return groups, records

    @staticmethod
    def _message_metrics(record: dict, metrics: list[str]) -> dict:
        m = record["_metrics"]
        values = {
            **m,
            "from.followers_count": record["from"]["followers_count"],
            "authors_count": 1,
            "positive_sentiments_count": int(record["sentiment"] == "positive"),
            "neutral_sentiments_count": int(record["sentiment"] == "neutral"),
            "negative_sentiments_count": int(record["sentiment"] == "negative"),
            "messages_count": 1,
            "message_count": 1,
        }
        return {k: values[k] for k in metrics if k in values}

    def listening_messages(self, topic_id: str, body: dict) -> dict:
        self._topic(topic_id)
        tz = get_timezone(body)
        fields = get_list(body, "fields", required=True)
        tree = field_tree(fields, LISTENING_FIELDS)
        metrics = get_list(body, "metrics")
        unknown = [m for m in metrics if m not in TOPIC_METRICS]
        if unknown:
            raise bad_request(f"Invalid metrics: {', '.join(unknown)}")
        limit = get_int(body, "limit", 50, 1, 100)
        page = get_int(body, "page", 1, 1, 10**6)
        sort = get_sort(body, {"created_time"} | TOPIC_METRICS, "created_time:desc")
        groups, records = self._listening_records(topic_id, body, tz)
        # The real API rejects message requests without one of these filters
        # (seen against the live API; every docs example has one).
        if not any(c.field in ("network", "profile") for g in groups for c in g):
            raise bad_request("Listening Messages requests must have a network or a profile filter")
        # The docs say message-level data from Reddit isn't available.
        records = [r for r in records if r["network"] != "REDDIT"]
        records = sort_records(records, sort, lambda r, f: r["_created"] if f == "created_time"
                               else self._message_metrics(r, [f]).get(f))
        start, end, total_pages = page_paging(len(records), page, limit)
        data = []
        for record in records[start:end]:
            out = project(public(record), tree)
            # guid is always returned, as in the docs' example.
            out = {"guid": record["guid"], **out}
            meta = {k: out.pop(k) for k in list(out) if k in LISTENING_METADATA}
            if meta:
                out["listening_metadata"] = meta
            if metrics:
                out["metrics"] = self._message_metrics(record, metrics)
            data.append(out)
        return {"data": data, "paging": {"current_page": page, "total_pages": total_pages}}

    def listening_metrics(self, topic_id: str, body: dict) -> dict:
        self._topic(topic_id)
        tz = get_timezone(body)
        metrics = get_list(body, "metrics", required=True)
        unknown = [m for m in metrics if m not in TOPIC_METRICS]
        if unknown:
            raise bad_request(f"Invalid metrics: {', '.join(unknown)}")
        dimensions = get_list(body, "dimensions")
        bad = [d for d in dimensions if d not in LISTENING_DIMENSIONS]
        if bad:
            raise bad_request(f"Invalid dimensions: {', '.join(bad)}")
        if "page" in body or "page_cursor" in body:
            raise bad_request("The metrics endpoint doesn't support paging")
        # The docs don't give the default; other clients say 50. Rows past it are dropped.
        limit = get_int(body, "limit", TOPIC_METRICS_DEFAULT_LIMIT, 1, RESULT_CAP)
        _, records = self._listening_records(topic_id, body, tz)

        def key_of(record: dict) -> tuple:
            values = []
            for d in dimensions:
                if d.startswith("created_time.by("):
                    local = record["_created"].astimezone(tz)
                    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
                    if d.endswith("(month)"):
                        start = start.replace(day=1)
                    # Re-localize: midnight may have a different offset than the message.
                    start = datetime(start.year, start.month, start.day, tzinfo=tz)
                    values.append(start.isoformat())
                elif d == "visual_media.media_type":
                    media = resolve(record, d)
                    values.append(media[0] if media else None)
                elif d == "distribution_type":
                    values.append("ORIGINAL" if record["parent_message_id"] is None else "REPLY")
                else:
                    values.append(resolve(record, d))
            return tuple(values)

        buckets: dict[tuple, list[dict]] = {}
        for record in sorted(records, key=lambda r: r["_created"]):
            buckets.setdefault(key_of(record), []).append(record)
        names = [d.split(".by(")[0] for d in dimensions]
        data = []
        for key, members in buckets.items():
            values: dict[str, float] = {}
            for metric in metrics:
                if metric == "authors_count":
                    values[metric] = float(len({m["from"]["guid"] for m in members}))
                else:
                    values[metric] = float(sum(self._message_metrics(m, [metric]).get(metric, 0) for m in members))
            data.append({"dimensions": dict(zip(names, key)), "metrics": values})
        return {"data": data[:limit], "paging": {}}

    # cases
    def cases(self, body: dict) -> dict:
        groups = F.parse_filters(body.get("filters"))
        if not groups:
            raise bad_request("At least one filter is required: case_id, or a date filter of at most one week")
        filter_fields = {"case_id", "created_time", "latest_activity_time", "updated_time", "queue_id", "type",
                         "priority", "status", "message_id", "tag_id", "assigned_by", "created_by", "assigned_to"}
        check_filter_fields(groups, lambda f: f in filter_fields)
        if "page" in body:
            raise bad_request("Index-based paging is not supported by the cases endpoint: use page_cursor")
        tz = get_timezone(body, "America/Chicago")
        limit = get_int(body, "limit", 50, 1, 100)
        sort = get_sort(body, {"created_time", "updated_time"}, "created_time:desc")
        aliases = {"created_time": "_created", "updated_time": "_updated", "latest_activity_time": "_latest_activity",
                   "message_id": "messages.guid", "tag_id": "tags.tag_id"}

        case_ids = F.conditions_for(groups, "case_id")
        if case_ids:
            if len(groups) != 1 or len(groups[0]) != 1 or case_ids[0].op != "eq":
                raise bad_request("case_id.eq(...) must be used exclusively of all other filters")
            ids = list(dict.fromkeys(case_ids[0].args))
            if len(ids) > 100:
                raise bad_request("case_id: at most 100 cases per request")
            records = [c for c in map(self.data.case_by_id, ids) if c is not None]
        else:
            created = single_range(groups, "created_time", tz, required=False, max_days=7)
            updated = single_range(groups, "updated_time", tz, required=False, max_days=7)
            latest = single_range(groups, "latest_activity_time", tz, required=False, max_days=7)
            if not (created or updated or latest):
                raise bad_request("A created_time, updated_time or latest_activity_time filter is required")
            for name, window in (("updated_time", updated), ("latest_activity_time", latest)):
                if created and window and window.start < created.start:
                    raise bad_request(f"{name} range can't be before the created_time range")
            if created:
                start, end = created.start, created.end
            else:
                # Cases change for up to 4 days after they open (data.py), and
                # message replies up to 10 hours after that.
                window = updated or latest
                start, end = window.start - timedelta(days=5), window.end
            records = self.data.cases_created(start, end)
        records = [r for r in records if F.matches(groups, lambda f, r=r: resolve(r, aliases.get(f, f)), tz)]
        records.sort(key=lambda r: r["case_id"])
        sort_records(records, sort, lambda r, f: r["_created"] if f == "created_time" else r["_updated"])
        return self._cursor_page(body, records, limit, public)

    # oauth
    def token(self, form: dict[str, str], basic: tuple[str, str] | None) -> dict:
        client_id = form.get("client_id") or (basic[0] if basic else None)
        client_secret = form.get("client_secret") or (basic[1] if basic else None)
        if form.get("grant_type") != "client_credentials":
            raise ApiError(400, "unsupported_grant_type")
        if not (client_id and client_secret
                and hmac.compare_digest(client_id, self.state.config.client_id)
                and hmac.compare_digest(client_secret, self.state.config.client_secret)):
            raise ApiError(401, "invalid_client")
        if "organization_id" not in (form.get("scope") or "").split():
            raise ApiError(400, "invalid_scope")
        token, ttl = self.state.issue_token(client_id)
        return {"token_type": "Bearer", "expires_in": ttl, "access_token": token, "scope": "organization_id"}


# --- HTTP ---------------------------------------------------------------------

V1 = r"/v1/(?P<cid>[^/]+)"
ROUTES: list[tuple[re.Pattern, dict[str, str]]] = [
    (re.compile(r"/v1/metadata/client"), {"GET": "client"}),
    (re.compile(V1 + r"/metadata/(?P<kind>customer)"), {"GET": "metadata"}),
    (re.compile(V1 + r"/metadata/customer/(?P<kind>tags|groups|users|topics|teams|queues)"), {"GET": "metadata"}),
    (re.compile(V1 + r"/analytics/profiles"), {"POST": "profile_analytics"}),
    (re.compile(V1 + r"/analytics/posts"), {"POST": "post_analytics"}),
    (re.compile(V1 + r"/messages"), {"POST": "messages"}),
    (re.compile(V1 + r"/listening/topics/(?P<topic>[^/]+)/messages"), {"POST": "listening_messages"}),
    (re.compile(V1 + r"/listening/topics/(?P<topic>[^/]+)/metrics"), {"POST": "listening_metrics"}),
    (re.compile(V1 + r"/cases/filter"), {"POST": "cases"}),
    (re.compile(re.escape(OAUTH_TOKEN_PATH)), {"POST": "token"}),
]


class Handler(BaseHTTPRequestHandler):
    server: "MockServer"
    protocol_version = "HTTP/1.1"
    server_version = "sprout-mock"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # The container healthcheck polls /_mock/health: keep it out of the log.
        if not self.server.state.config.quiet and not self.path.startswith("/_mock/health"):
            super().log_message(format, *args)

    def do_GET(self) -> None:
        self.handle_any("GET")

    def do_POST(self) -> None:
        self.handle_any("POST")

    def do_PUT(self) -> None:
        self.handle_any("PUT")

    def do_PATCH(self) -> None:
        self.handle_any("PATCH")

    def do_DELETE(self) -> None:
        self.handle_any("DELETE")

    def do_HEAD(self) -> None:
        self.handle_any("HEAD")

    # --- plumbing

    def read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def send_json(self, status: int, payload: Any, headers: dict[str, str] | None = None) -> None:
        body = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def handle_any(self, method: str) -> None:
        state = self.server.state
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        raw = self.read_body()
        request_id = str(uuid.uuid4())
        headers = {"X-Sprout-Request-ID": request_id, "X-Sprout-API-Version": API_VERSION,
                   "X-Sprout-Server-Version": SERVER_VERSION}
        if path.startswith("/_mock"):
            self.control(method, path, url.query, raw)
            return
        entry: dict[str, Any] = {"time": datetime.now(UTC).isoformat(), "method": method, "path": path,
                                 "query": url.query, "request_id": request_id,
                                 "content_type": self.headers.get("Content-Type"), "body": log_body(path, raw)}
        status, payload = 500, None
        try:
            status, payload = self.dispatch(method, path, raw, headers, entry)
        except ApiError as exc:
            status, payload = exc.status, {"error": exc.message}
            headers.update(exc.headers)
        except F.FilterError as exc:
            status, payload = 400, {"error": str(exc)}
        except Exception as exc:  # pragma: no cover - a bug in the mock
            status, payload = 500, {"error": f"Mock server error: {exc!r}"}
            self.log_error("Unhandled error: %r", exc)
        entry["status"] = status
        state.log(entry)
        self.send_json(status, payload, headers)

    def dispatch(self, method: str, path: str, raw: bytes, headers: dict[str, str], entry: dict) -> tuple[int, Any]:
        state = self.server.state
        for pattern, methods in ROUTES:
            match = pattern.fullmatch(path)
            if match:
                break
        else:
            raise ApiError(404, f"Not found: {path}")

        fault = state.next_fault(method, path)
        if fault is not None:
            entry["fault"] = True
            if fault.delay:
                time.sleep(fault.delay)
            headers.update(fault.headers)
            return fault.status, fault.body

        if method not in methods:
            raise ApiError(405, f"Method {method} not allowed", {"Allow": ", ".join(methods)})
        name = methods[method]
        api = SproutApi(state)

        if name == "token":
            content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if content_type != "application/x-www-form-urlencoded":
                raise ApiError(415, "Content-Type must be application/x-www-form-urlencoded")
            form = {k: v[-1] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}
            return 200, api.token(form, basic_auth(self.headers.get("Authorization")))

        accept = (self.headers.get("Accept") or "*/*").lower()
        if not any(a in accept for a in ("application/json", "*/*", "application/*")):
            raise ApiError(415, "Accept must allow application/json")
        entry["auth"] = state.authenticate(self.headers.get("Authorization"))

        allowed, remaining = state.rate_limit(entry["auth"])
        if state.config.rate_limit > 0:
            headers["X-RateLimit-Limit"] = str(state.config.rate_limit)
            headers["X-RateLimit-Remaining"] = str(remaining)
        if not allowed:
            raise ApiError(429, f"Rate limit exceeded: {state.config.rate_limit} requests per minute")

        cid = match.groupdict().get("cid")
        if cid is not None:
            if not cid.isdigit():
                raise ApiError(404, f"Not found: {path}")
            if int(cid) != state.dataset.customer_id:
                raise ApiError(403, f"Access denied to customer {cid}")

        if name == "client":
            return 200, {"data": state.dataset.clients()}
        if name == "metadata":
            return 200, api.metadata(match["kind"])

        content_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            raise ApiError(415, "Content-Type must be application/json")
        try:
            body = json.loads(raw or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise bad_request("Request body is not valid JSON") from None
        if not isinstance(body, dict):
            raise bad_request("Request body must be a JSON object")
        if name in ("listening_messages", "listening_metrics"):
            return 200, getattr(api, name)(match["topic"], body)
        return 200, getattr(api, name)(body)

    # --- control endpoints

    def control(self, method: str, path: str, query: str, raw: bytes) -> None:
        state = self.server.state
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            self.send_json(400, {"error": "invalid JSON"})
            return
        if path == "/_mock/health" and method == "GET":
            self.send_json(200, {"status": "ok", "customer_id": state.dataset.customer_id,
                                 "now": state.dataset.now().isoformat()})
        elif path == "/_mock/requests" and method == "GET":
            params = parse_qs(query)
            pattern = re.compile(params["path"][0]) if "path" in params else None
            with state.lock:
                entries = [e for e in state.requests if pattern is None or pattern.search(e["path"])]
            self.send_json(200, {"data": entries, "total": len(entries)})
        elif path == "/_mock/requests" and method == "DELETE":
            with state.lock:
                state.requests.clear()
            self.send_json(204, None)
        elif path == "/_mock/faults" and method == "GET":
            with state.lock:
                self.send_json(200, {"data": [f.describe() for f in state.faults]})
        elif path == "/_mock/faults" and method == "POST":
            try:
                specs = body if isinstance(body, list) else [body]
                faults = [parse_fault(s) for s in specs]
            except (TypeError, ValueError, re.error) as exc:
                self.send_json(400, {"error": f"invalid fault: {exc}"})
                return
            with state.lock:
                state.faults.extend(faults)
            self.send_json(201, {"data": [f.describe() for f in faults]})
        elif path == "/_mock/faults" and method == "DELETE":
            with state.lock:
                state.faults.clear()
            self.send_json(204, None)
        elif path == "/_mock/reset" and method == "POST":
            state.reset()
            self.send_json(204, None)
        else:
            self.send_json(404, {"error": f"Not found: {path}"})


def parse_fault(spec: Any) -> Fault:
    if not isinstance(spec, dict) or not isinstance(spec.get("status"), int):
        raise ValueError("each fault needs an integer status")
    status = spec["status"]
    default_body = {} if status < 400 else {"error": HTTPStatus(status).phrase if status in HTTPStatus._value2member_map_ else "Injected fault"}
    return Fault(
        status=status,
        body=spec.get("body", default_body),
        headers={str(k): str(v) for k, v in (spec.get("headers") or {}).items()},
        path=re.compile(spec["path"]) if spec.get("path") else None,
        method=spec["method"].upper() if spec.get("method") else None,
        times=int(spec.get("times", 1)),
        delay=float(spec.get("delay", 0)),
    )


def basic_auth(header: str | None) -> tuple[str, str] | None:
    if not header or not header.lower().startswith("basic "):
        return None
    try:
        user, _, password = base64.b64decode(header[6:]).decode().partition(":")
    except ValueError:
        return None
    return user, password


def log_body(path: str, raw: bytes) -> Any:
    if not raw:
        return None
    if path == OAUTH_TOKEN_PATH:
        form = {k: v[-1] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}
        if "client_secret" in form:
            form["client_secret"] = "***"
        return form
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return raw[:1000].decode("utf-8", "replace")


class MockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], state: MockState):
        super().__init__(address, Handler)
        self.state = state

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}"


def make_server(host: str = "127.0.0.1", port: int = 0, dataset: Dataset | None = None,
                config: Config | None = None) -> MockServer:
    return MockServer((host, port), MockState(dataset or Dataset(), config or Config()))
