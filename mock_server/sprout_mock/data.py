"""Deterministic fake data for one Sprout Social customer.

Nothing is stored: every record is derived from a hash of the seed and the
record's coordinates (profile, day, index...), so any date range can be served,
and the same request always returns the same data. Only "now" moves: records
created after now don't exist yet, lifetime post metrics keep growing for a week
after a post is published, and cases get updated over the days after they open.
That is what makes incremental syncs and lookback windows testable.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from importlib import resources
from typing import Any, Callable, Iterator

UTC = timezone.utc

# Per-network profile and post metrics from the "Metrics and Fields" section of
# the API docs: {network: {"profile"|"post": {metric_key: availability}}}.
METRICS: dict[str, dict[str, dict[str, str]]] = json.loads(
    resources.files(__package__).joinpath("metrics.json").read_text(encoding="utf-8")
)
ALL_PROFILE_METRICS = {k for n in METRICS.values() for k in n.get("profile", {})}
ALL_POST_METRICS = {k for n in METRICS.values() for k in n.get("post", {})}

# Topic metrics, from the "Topic Metrics" table. The docs' metrics example uses
# "message_count", the table "messages_count": both are accepted.
TOPIC_METRICS = {
    "engagements", "likes", "replies", "shares_count", "quote_count", "reshare_count",
    "repost_count", "from.followers_count", "authors_count", "positive_sentiments_count",
    "neutral_sentiments_count", "negative_sentiments_count", "impressions",
    "messages_count", "message_count",
}


@dataclass(frozen=True)
class Network:
    network_type: str  # as in /metadata/customer
    metrics_name: str | None  # section of the metrics tables
    network: str  # as in message "network" fields
    prefix: str  # guid prefix
    post_type: str
    inbound_types: tuple[str, ...]
    timezone: str = "UTC"


NETWORKS = [
    Network("twitter", "X", "TWITTER", "x", "TWEET", ("TWITTER_DIRECT_MESSAGE", "RETWEET_COMMENT")),
    Network("facebook", "Facebook", "FACEBOOK", "fb", "FACEBOOK_POST", ("FBCR_COMMENT", "FACEBOOK_MESSENGER_PM"), "America/Los_Angeles"),
    Network("fb_instagram_account", "Instagram", "INSTAGRAM", "ig", "INSTAGRAM_MEDIA", ("INSTAGRAM_GRAPH_COMMENT", "INSTAGRAM_DIRECT_MESSAGE"), "America/Los_Angeles"),
    Network("linkedin_company", "LinkedIn", "LINKEDIN", "li", "LINKEDIN_COMPANY_UPDATE", ("LINKEDIN_COMPANY_COMMENT",)),
    Network("youtube", "YouTube", "YOUTUBE", "yt", "YOUTUBE_VIDEO", ("YOUTUBE_COMMENT",), "America/Los_Angeles"),
    Network("pinterest", "Pinterest", "PINTEREST", "pin", "PINTEREST_PIN", ()),
    Network("threads", "Threads", "THREADS", "th", "THREADS_POST", ("THREADS_REPLY",)),
    Network("tiktok", "TikTok", "TIKTOK", "tt", "TIKTOK_VIDEO", ("TIKTOK_VIDEO_COMMENT",)),
    Network("bluesky", "Bluesky", "BLUESKY", "bsky", "BLUESKY_POST", ()),
    Network("google_my_business", None, "GOOGLE_MY_BUSINESS", "gmb", "GOOGLE_MY_BUSINESS_POST", ("GOOGLE_MY_BUSINESS_REVIEW",)),
]
NETWORK_BY_TYPE = {n.network_type: n for n in NETWORKS}

POST_CATEGORY = {
    "DIRECT_MESSAGE": "PRIVATE_MESSAGE", "MESSENGER_PM": "PRIVATE_MESSAGE",
    "COMMENT": "COMMENT", "REPLY": "COMMENT", "REVIEW": "REVIEW",
}
CONTENT_CATEGORIES = ["text", "photo", "video", "link", "album", "poll"]
WORDS = ("coffee launch summer sale support thanks order shipping delay love new "
         "product feedback store question price review team event city").split()
# The docs say X data is not available in Listening.
LISTENING_NETWORKS = ["INSTAGRAM", "FACEBOOK", "YOUTUBE", "LINKEDIN", "TIKTOK", "REDDIT", "WWW", "BLUESKY"]
SENTIMENTS = ["positive", "neutral", "negative", "unclassified"]
LANGUAGES = ["en", "pt", "es", "fr"]
LOCATIONS = [("Chicago", "Illinois", "United States"), ("São Paulo", "São Paulo", "Brazil"),
             ("Toronto", "Ontario", "Canada"), ("London", "England", "United Kingdom")]
CASE_TYPES = ["general", "support", "lead", "question", "feedback", None]
CASE_PRIORITIES = ["HIGH", "LOW", "CRITICAL", "MEDIUM", "UNDEFINED"]
# Case ids encode the day the case opened (days since this epoch * 100000 + a
# hash), so a case can be found by id without scanning the whole history.
CASE_EPOCH = date(2000, 1, 1)


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def days_between(start: datetime, end: datetime) -> Iterator[date]:
    """Days that overlap [start, end)."""
    day = start.astimezone(UTC).date()
    while datetime.combine(day, time.min, UTC) < end:
        yield day
        day += timedelta(days=1)


@dataclass
class Dataset:
    customer_id: int = 1234567
    customer_name: str = "Mock Coffee Co."
    seed: str = "sprout-mock"
    # Data exists from this many days before now.
    history_days: int = 3 * 365
    # Multiplies how many messages each day has.
    volume: float = 1.0
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    # --- helpers -------------------------------------------------------------

    def rng(self, *keys: Any) -> random.Random:
        digest = hashlib.sha256("|".join(map(str, (self.seed, *keys))).encode()).hexdigest()
        return random.Random(int(digest[:16], 16))

    @property
    def first_day(self) -> date:
        return self.now().date() - timedelta(days=self.history_days)

    def _count(self, *keys: Any, low: int, high: int) -> int:
        n = self.rng("count", *keys).randint(low, high)
        return max(0, round(n * self.volume)) if high > 0 else 0

    def _text(self, *keys: Any, words: int = 8) -> str:
        r = self.rng("text", *keys)
        return " ".join(r.choice(WORDS) for _ in range(words)).capitalize() + "."

    # --- metadata ------------------------------------------------------------

    def clients(self) -> list[dict]:
        return [{"customer_id": self.customer_id, "name": self.customer_name}]

    def groups(self) -> list[dict]:
        return [{"group_id": 100001, "name": "Brand US"}, {"group_id": 100002, "name": "Brand Brasil"}]

    def profiles(self) -> list[dict]:
        out = []
        for i, net in enumerate(NETWORKS):
            groups = [100001] if i % 3 == 0 else [100002] if i % 3 == 1 else [100001, 100002]
            profile = {
                "customer_profile_id": 2000001 + i,
                "network_type": net.network_type,
                "name": f"Mock Coffee {net.metrics_name or 'Store'}",
                "native_name": None if net.network_type == "google_my_business" else f"mockcoffee_{net.prefix}",
                "native_id": str(4279396000 + i * 7919),
                "groups": groups,
            }
            if net.network_type == "google_my_business":
                profile["network_metadata"] = {"store_code": "872-P", "address": "1308 Centerville Rd, Wilmington, DE, 19808"}
            out.append(profile)
        return out

    def profile(self, profile_id: int) -> dict | None:
        return next((p for p in self.profiles() if p["customer_profile_id"] == profile_id), None)

    def network_of(self, profile_id: int) -> Network:
        return NETWORK_BY_TYPE[self.profile(profile_id)["network_type"]]

    def tags(self) -> list[dict]:
        specs = [("Complaint", "LABEL", True, None), ("Praise", "LABEL", True, None),
                 ("Summer Campaign", "CAMPAIGN", True, [100001]), ("Black Friday", "CAMPAIGN", False, [100001, 100002]),
                 ("Lead", "LABEL", True, [100002]), ("Archived label", "LABEL", False, None)]
        return [{"tag_id": 300001 + i, "any_group": groups is None, "active": active, "text": text,
                 "type": kind, "groups": groups or []}
                for i, (text, kind, active, groups) in enumerate(specs)]

    def users(self) -> list[dict]:
        names = ["Ana Souza", "Ben Carter", "Chloe Park", "Diego Lima", "Emma Stone"]
        return [{"id": 1155550 + i, "name": n, "email": f"{n.split()[0].lower()}@example.com"}
                for i, n in enumerate(names)]

    def topics(self) -> list[dict]:
        return [
            {"id": "81391723128379", "name": "Mock Coffee Brand", "description": "Brand mentions",
             "group_id": 100001, "topic_type": "BRAND_HEALTH",
             "theme_groups": [{"name": "Complaints", "themes": [
                 {"id": "018085b6-1dc3-43eb-ab28-3c430c0d2412", "name": "Shipping delays"}]}],
             "availability_time": 1600895454244},
            {"id": "81391723128380", "name": "Coffee Industry", "description": "",
             "group_id": 100002, "topic_type": "INDUSTRY_INSIGHTS", "theme_groups": [],
             "availability_time": 1650895454244},
        ]

    def teams(self) -> list[dict]:
        return [{"id": "1234", "name": "Support Team", "description": "Answers customer questions"},
                {"id": "1235", "name": "Sales Team", "description": "Handles leads"}]

    def queues(self) -> list[dict]:
        return [{"id": "5678", "name": "Support", "description": "Support cases", "associated_teams": ["1234"]},
                {"id": "5679", "name": "Sales", "description": "Leads", "associated_teams": ["1235"]},
                {"id": "5680", "name": "Escalations", "description": "", "associated_teams": ["1234", "1235"]}]

    # --- owned posts and inbox messages ---------------------------------------

    def _sender(self, *keys: Any) -> dict:
        user = self.rng("sender", *keys).choice(self.users())
        first, last = user["name"].split()
        return {"id": user["id"], "email": user["email"], "first_name": first, "last_name": last}

    def _tags_for(self, *keys: Any) -> list[dict]:
        r = self.rng("tags", *keys)
        return [{"id": t["tag_id"]} for t in self.tags() if r.random() < 0.25]

    def posts_on(self, profile_id: int, day: date) -> list[dict]:
        """Posts sent by a profile on a day, as full records (all fields)."""
        net = self.network_of(profile_id)
        if day < self.first_day:
            return []
        n = self._count("posts", profile_id, day, low=0, high=1 if net.metrics_name is None else 3)
        profile = self.profile(profile_id)
        out = []
        for i in range(n):
            r = self.rng("post", profile_id, day, i)
            created = datetime.combine(day, time.min, UTC) + timedelta(seconds=r.randint(0, 86399))
            if created > self.now():
                continue
            guid = f"{net.prefix}:{profile['native_id']}_{day:%Y%m%d}{i:02d}"
            category = r.choice(CONTENT_CATEGORIES[:4])
            out.append({
                "_created": created,
                "_profile_id": profile_id,
                "guid": guid,
                "created_time": iso(created),
                "customer_profile_id": profile_id,
                "profile_guid": f"{net.prefix}:{profile['native_id']}",
                "network": net.network,
                "post_type": net.post_type,
                "post_category": "POST",
                "content_category": category,
                "text": self._text("post", guid, words=12),
                "title": self._text("title", guid, words=4) if net.network in ("YOUTUBE", "LINKEDIN") else None,
                "perma_link": f"https://social.example.com/{net.prefix}/{guid.split(':')[1]}",
                "hashtags": sorted({r.choice(WORDS) for _ in range(r.randint(0, 3))}),
                "visual_media": [{"media_url": f"https://media.example.com/{guid.split(':')[1]}.jpg",
                                  "media_type": "PHOTO" if category != "video" else "VIDEO"}]
                                if category in ("photo", "video", "album") else [],
                "clickthrough_link": {"name": "Shop", "long": "https://shop.example.com/summer",
                                      "short": "https://ex.co/s"} if category == "link" else None,
                "from": {"guid": f"{net.prefix}:{profile['native_id']}", "name": profile["name"],
                         "profile_picture": f"https://media.example.com/avatar/{profile_id}.jpg",
                         "screen_name": profile["native_name"]},
                "internal": {"tags": self._tags_for(guid), "sent_by": self._sender(guid)},
                "is_boosted": r.random() < 0.1,
                "pinterest": {"board_name": "Coffee ideas"} if net.network == "PINTEREST" else None,
            })
        return out

    def posts(self, profile_ids: list[int], start: datetime, end: datetime) -> list[dict]:
        end = min(end, self.now())
        return [p for pid in profile_ids for day in days_between(start, end)
                for p in self.posts_on(pid, day) if start <= p["_created"] < end]

    def post_metrics(self, post: dict, metrics: list[str]) -> dict:
        """Lifetime metrics of a post: they grow during the week after it's published."""
        net = self.network_of(post["_profile_id"])
        available = METRICS.get(net.metrics_name or "", {}).get("post", {})
        age = (self.now() - post["_created"]).total_seconds()
        growth = min(1.0, max(age, 0) / (7 * 86400))
        out: dict[str, Any] = {}
        for metric in metrics:
            if metric not in available:
                continue
            final = self.rng("post_metric", post["guid"], metric).randint(0, 5000)
            if any(s in metric for s in ("rate", "per_view", "score", "cost_per")):
                out[metric] = round(self.rng("ratio", post["guid"], metric).random() * growth, 4)
            elif metric == "video_length":
                out[metric] = self.rng("len", post["guid"]).randint(5, 600)
            else:
                out[metric] = int(final * growth)
        return out

    def inbox_on(self, profile_id: int, day: date) -> list[dict]:
        """Inbound messages (comments, DMs, reviews) a profile received on a day."""
        net = self.network_of(profile_id)
        if day < self.first_day or not net.inbound_types:
            return []
        profile = self.profile(profile_id)
        out = []
        for i in range(self._count("inbox", profile_id, day, low=1, high=4)):
            r = self.rng("inbox", profile_id, day, i)
            created = datetime.combine(day, time.min, UTC) + timedelta(seconds=r.randint(0, 86399))
            if created > self.now():
                continue
            post_type = r.choice(net.inbound_types)
            guid = f"{net.prefix}:{profile['native_id']}_in{day:%Y%m%d}{i:02d}"
            author = r.randint(10_000, 99_999)
            category = next((v for k, v in POST_CATEGORY.items() if post_type.endswith(k)), "COMMENT")
            # A Sprout action (reply) happens minutes to hours later, if it
            # happened by now.
            reply_at = created + timedelta(minutes=r.randint(5, 600)) if r.random() < 0.6 else None
            if reply_at and reply_at > self.now():
                reply_at = None
            out.append({
                "_created": created,
                "_profile_id": profile_id,
                "_action_last_update": reply_at,
                "guid": guid,
                "created_time": iso(created),
                "customer_profile_id": profile_id,
                "profile_guid": f"{net.prefix}:{profile['native_id']}",
                "network": net.network,
                "post_type": post_type,
                "post_category": category,
                "content_category": "text",
                "text": self._text("inbox", guid),
                "title": None,
                "perma_link": f"https://social.example.com/{net.prefix}/{guid.split(':')[1]}",
                "hashtags": [],
                "visual_media": [],
                "from": {"guid": f"{net.prefix}:{author}", "name": f"Customer {author}",
                         "profile_picture": f"https://media.example.com/avatar/{author}.jpg",
                         "screen_name": f"customer{author}"},
                "internal": {"tags": self._tags_for(guid), "sent_by": None},
                "language_code": r.choice(LANGUAGES),
                "case_id": None,
                "review_ratings": [{"value": r.randint(1, 5), "scale": 5}] if category == "REVIEW" else [],
                "activity_metadata": [{"activity_type": "REPLY", "actor": {"id": self._sender(guid)["id"]},
                                       "time": iso(reply_at)}] if reply_at else [],
            })
        return out

    def message_by_guid(self, guid: str) -> dict | None:
        """Find a post or inbox message by guid: the guid encodes profile and day."""
        match = re.fullmatch(r"([a-z]+):(\d+)_(in)?(\d{8})\d{2}", guid)
        if not match:
            return None
        prefix, native_id, inbound, day_text = match.groups()
        profile = next((p for p in self.profiles() if p["native_id"] == native_id
                        and self.network_of(p["customer_profile_id"]).prefix == prefix), None)
        if profile is None:
            return None
        try:
            day = datetime.strptime(day_text, "%Y%m%d").date()
        except ValueError:
            return None
        pid = profile["customer_profile_id"]
        records = self.inbox_on(pid, day) if inbound else self.posts_on(pid, day)
        record = next((r for r in records if r["guid"] == guid), None)
        if record is None:
            return None
        record = dict(record, _group_id=None, _action_last_update=record.get("_action_last_update"))
        record["case_id"] = self._case_for_message(profile["groups"][0], record)
        return record

    def group_profiles(self, group_id: int) -> list[int]:
        return [p["customer_profile_id"] for p in self.profiles() if group_id in p["groups"]]

    def messages(self, group_id: int, start: datetime, end: datetime) -> list[dict]:
        """Everything in a group's inbox: sent posts and received messages."""
        end = min(end, self.now())
        out = []
        for pid in self.group_profiles(group_id):
            for day in days_between(start, end):
                for record in self.posts_on(pid, day) + self.inbox_on(pid, day):
                    if start <= record["_created"] < end:
                        record = dict(record, _group_id=group_id,
                                      _action_last_update=record.get("_action_last_update"),
                                      inbox_permalink=f"https://app.sproutsocial.com/inbox/{group_id}/{record['guid']}")
                        out.append(record)
        for record in out:
            case = self._case_for_message(group_id, record)
            if case:
                record["case_id"] = case
        return out

    # --- cases --------------------------------------------------------------

    def _case_for_message(self, group_id: int, message: dict) -> str | None:
        if message["post_category"] == "POST" or self.rng("has_case", message["guid"]).random() >= 0.35:
            return None
        day = message["_created"].astimezone(UTC).date()
        return str((day - CASE_EPOCH).days * 100_000 + int(hashlib.sha256(message["guid"].encode()).hexdigest()[:8], 16) % 100_000)

    def case_by_id(self, case_id: str) -> dict | None:
        if not case_id.isdigit() or int(case_id) < 100_000:
            return None
        day = CASE_EPOCH + timedelta(days=int(case_id) // 100_000)
        start = datetime.combine(day, time.min, UTC)
        return next((c for c in self.cases_created(start, start + timedelta(days=1)) if c["case_id"] == case_id), None)

    def cases_created(self, start: datetime, end: datetime) -> list[dict]:
        """Cases created in [start, end), one per inbound message that opened one."""
        out = []
        for group in self.groups():
            for message in self.messages(group["group_id"], start, end):
                case_id = message.get("case_id")
                # A profile in two groups has its messages in both inboxes; its
                # cases belong to its first group only.
                home_group = self.profile(message["_profile_id"])["groups"][0]
                if case_id and message["post_category"] != "POST" and group["group_id"] == home_group:
                    out.append(self._case(group["group_id"], case_id, message))
        return out

    def _case(self, group_id: int, case_id: str, message: dict) -> dict:
        r = self.rng("case", case_id)
        created = message["_created"]
        now = self.now()
        # Updates happen during the 4 days after the case opens; those still in
        # the future haven't happened yet.
        updates = sorted(created + timedelta(minutes=r.randint(10, 4 * 24 * 60)) for _ in range(r.randint(0, 3)))
        done = [u for u in updates if u <= now]
        updated = done[-1] if done else created
        closed = bool(done) and len(done) == len(updates) and r.random() < 0.7
        status = "CLOSED" if closed else ("ON_HOLD" if r.random() < 0.15 else "OPEN")
        assignee = r.choice(self.users())["id"]
        return {
            "_created": created,
            "_updated": updated,
            "_latest_activity": max(updated, message["_action_last_update"] or updated),
            "_group_id": group_id,
            "case_id": case_id,
            "type": r.choice(CASE_TYPES),
            "group_id": str(group_id),
            "priority": r.choice(CASE_PRIORITIES),
            "status": status,
            "messages": [{"guid": message["guid"], "msg_created_date": message["created_time"],
                          "case_message_direction": "RECEIVED", "is_anchor": True}],
            "created_by": "urn:spt:core:automated_rule:12345" if r.random() < 0.5 else f"urn:spt:core:account_login:{assignee}",
            "created_time": iso(created),
            "updated_time": iso(updated),
            "last_closed_time": iso(updated) if closed else None,
            "queue_id": r.choice(self.queues())["id"],
            "assigned_to": [f"urn:spt:core:account_login:{assignee}"] if done else [],
            "assigned_by": f"urn:spt:core:account_login:{r.choice(self.users())['id']}" if done else None,
            "tags": [{"tag_id": t["id"], "updated_by": f"urn:spt:core:account_login:{assignee}", "updated_time": iso(updated)}
                     for t in message["internal"]["tags"]],
        }

    # --- listening ------------------------------------------------------------

    def listening_on(self, topic_id: str, day: date) -> list[dict]:
        if day < self.first_day:
            return []
        out = []
        for i in range(self._count("listening", topic_id, day, low=8, high=30)):
            r = self.rng("listening", topic_id, day, i)
            created = datetime.combine(day, time.min, UTC) + timedelta(seconds=r.randint(0, 86399))
            if created > self.now():
                continue
            network = r.choice(LISTENING_NETWORKS)
            guid = f"{topic_id[-4:]}{day:%Y%m%d}{i:04d}"
            author = r.randint(100_000, 999_999)
            sentiment_raw = round(r.uniform(-1, 1), 3)
            sentiment = "positive" if sentiment_raw > 0.3 else "negative" if sentiment_raw < -0.3 else (
                "neutral" if r.random() < 0.8 else "unclassified")
            city, province, country = r.choice(LOCATIONS)
            likes, replies, shares = r.randint(0, 500), r.randint(0, 50), r.randint(0, 80)
            explicit = r.random() < 0.03
            out.append({
                "_created": created,
                "guid": guid,
                "created_time": iso(created),
                "content_category": r.choice(CONTENT_CATEGORIES).upper(),
                "network": network,
                "text": self._text("listening", topic_id, guid, words=14),
                "title": self._text("ltitle", guid, words=5) if network == "WWW" else None,
                "perma_link": f"https://social.example.com/{network.lower()}/{guid}",
                "profile_guid": None,
                "from": {"guid": f"{network.lower()}:{author}", "name": f"Author {author}",
                         "profile_picture": f"https://media.example.com/avatar/{author}.jpg",
                         "screen_name": f"author{author}", "profile_url": f"https://social.example.com/u/{author}",
                         "followers_count": r.randint(0, 200_000)},
                "hashtags": sorted({r.choice(WORDS) for _ in range(r.randint(0, 4))}),
                "visual_media": [{"media_url": f"https://media.example.com/l/{guid}.jpg", "media_type": "PHOTO"}]
                                if r.random() < 0.4 else [],
                "sentiment": sentiment,
                "sentiment_raw": sentiment_raw,
                "language": r.choice(LANGUAGES),
                "explicit_label": explicit,
                "explicit_probability": round(r.random() * (0.9 if explicit else 0.1), 3),
                "location": {"city": city, "province": province, "country": country} if r.random() < 0.3 else None,
                "source": {"name": "Coffee News", "url": "https://news.example.com"} if network == "WWW" else None,
                "parent_message_id": None,
                "mentions": ["mockcoffee"] if r.random() < 0.5 else [],
                "emoticons": ["☕"] if r.random() < 0.3 else [],
                "keywords": ["coffee"],
                "related_words": sorted({r.choice(WORDS) for _ in range(2)}),
                "document": {"theme_ids": ["018085b6-1dc3-43eb-ab28-3c430c0d2412"] if sentiment == "negative" else []},
                "_metrics": {
                    "engagements": likes + replies + shares, "likes": likes, "replies": replies,
                    "shares_count": shares, "quote_count": r.randint(0, 10), "reshare_count": r.randint(0, 10),
                    "repost_count": shares, "impressions": r.randint(100, 100_000),
                },
            })
        return out

    def listening(self, topic_id: str, start: datetime, end: datetime) -> list[dict]:
        end = min(end, self.now())
        return [m for day in days_between(start, end) for m in self.listening_on(topic_id, day)
                if start <= m["_created"] < end]

    # --- profile analytics -----------------------------------------------------

    def profile_day_metrics(self, profile_id: int, day: date, metrics: list[str]) -> dict:
        net = self.network_of(profile_id)
        available = METRICS.get(net.metrics_name or "", {}).get("profile", {})
        r = self.rng("profile_day", profile_id, day)
        gained, lost = r.randint(0, 120), r.randint(0, 40)
        posts = self.posts_on(profile_id, day)
        day_index = (day - self.first_day).days
        base = {
            "followers_gained": gained,
            "followers_lost": lost,
            "net_follower_growth": gained - lost,
            "lifetime_snapshot.followers_count": 10_000 + day_index * 40 + r.randint(0, 30),
            "lifetime_snapshot.following_count": 300 + day_index // 10,
            "posts_sent_count": len(posts),
            "posts_sent_by_post_type": {net.post_type: len(posts)} if posts else {},
            "posts_sent_by_content_type": {
                c: sum(1 for p in posts if p["content_category"] == c)
                for c in sorted({p["content_category"] for p in posts})},
            "lifetime_snapshot.followers_by_country": {"US": 6000 + day_index * 20, "BR": 3000 + day_index * 15, "CA": 1000},
            "lifetime_snapshot.followers_by_city": {"Chicago, IL": 900, "São Paulo, SP": 700},
            "lifetime_snapshot.followers_by_age_gender": {"F.25-34": 3100, "M.25-34": 2900, "U.18-24": 800},
            "lifetime_snapshot.followers_by_gender": {"FEMALE": 5200, "MALE": 4700, "OTHER": 100},
        }
        out: dict[str, Any] = {}
        for metric in metrics:
            if metric not in available:
                continue
            if metric in base:
                out[metric] = base[metric]
            elif metric.startswith("followers_by_"):
                out[metric] = {"Engineering": 120, "Marketing": 300} if "job" in metric else {"Senior": 200, "Entry": 150}
            else:
                out[metric] = self.rng("profile_metric", profile_id, day, metric).randint(0, 10_000)
        return out
