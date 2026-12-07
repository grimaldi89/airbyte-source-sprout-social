# Sprout Social

This source syncs data from the [Sprout Social API](https://api.sproutsocial.com/docs/): customer metadata, daily analytics of your owned profiles, lifetime analytics of your posts, Smart Inbox messages, Listening topic messages and metrics, and cases.

## Prerequisites

- A Sprout Social plan that includes API access, and a user with the **API Permissions** permission.
- The Sprout Analytics API Terms of Service accepted under **Settings → Global Features → API**. To read X (Twitter) data, the X Content End User License Agreement must also be accepted there.
- Your Sprout **customer ID**.
- One of these credentials:
  - an **API token**, from **Settings → Global Features → API → API Token Management**, or
  - an **OAuth client ID and secret** of a *machine-to-machine* client, from **Settings → Global Features → API → OAuth Client Management**. Sprout recommends OAuth.

## Setup guide

1. In Airbyte, go to **Sources → New source** and pick **Sprout Social**.
2. Enter your **Customer ID**. If you don't know it, set up the source with any number, sync the `clients` stream, and use the `customer_id` it returns. `check` fails with a 403 when the ID is wrong.
3. Under **Authentication**, choose **API Token** and paste the token, or **OAuth 2.0 (machine-to-machine)** and enter the client ID and secret.
4. Set the **Start Date**: incremental streams sync data from that day on (UTC).
5. Optionally:
   - **Lookback Window (days)**, 7 by default: each sync re-reads that many days before the last synced record. See [Incremental sync](#incremental-sync).
   - **Profile IDs**: the `customer_profile_id`s to read analytics for. Empty means every profile.
   - **Listening Topic IDs**: the topics to read. Empty means every topic.
   - **Profile Metrics** and **Post Metrics**: the metrics of `profile_analytics` and `post_analytics`. Empty means a default set that covers most networks (listed below).
   - **Listening Networks**: the networks of `listening_messages` and `listening_metrics`. Empty means `FACEBOOK`, `INSTAGRAM`, `YOUTUBE`, `LINKEDIN`, `TUMBLR`, `WWW`, `TIKTOK` and `BLUESKY`. Add `REDDIT` to count Reddit in `listening_metrics`. At most 10 networks.
6. Click **Set up source**.

## Supported sync modes

| Stream group | Full Refresh | Incremental |
| :----------- | :----------: | :---------: |
| Metadata (`clients`, `profiles`, `tags`, `groups`, `users`, `topics`, `teams`, `queues`) | Yes | No |
| `profile_analytics`, `post_analytics`, `messages`, `listening_messages`, `listening_metrics`, `cases` | Yes | Yes |

For the incremental streams, use **Incremental | Append + Deduped**: the lookback window re-reads recent records on purpose, and deduplication on the primary key keeps their latest version.

## Supported streams

| Stream | Endpoint | Primary key | Cursor | One request per |
| :----- | :------- | :---------- | :----- | :-------------- |
| `clients` | `GET /v1/metadata/client` | `customer_id` | | |
| `profiles` | `GET /v1/{customer}/metadata/customer` | `customer_profile_id` | | |
| `tags` | `GET .../metadata/customer/tags` | `tag_id` | | |
| `groups` | `GET .../metadata/customer/groups` | `group_id` | | |
| `users` | `GET .../metadata/customer/users` | `id` | | |
| `topics` | `GET .../metadata/customer/topics` | `id` | | |
| `teams` | `GET .../metadata/customer/teams` | `id` | | |
| `queues` | `GET .../metadata/customer/queues` | `id` | | |
| `profile_analytics` | `POST /v1/{customer}/analytics/profiles` | `customer_profile_id`, `reporting_period` | `reporting_period` | profile × year |
| `post_analytics` | `POST /v1/{customer}/analytics/posts` | `guid` | `created_time` | profile × 90 days, plus pages |
| `messages` | `POST /v1/{customer}/messages` | `group_id`, `guid` | `created_time` | group × 7 days, plus pages |
| `listening_messages` | `POST .../listening/topics/{topic}/messages` | `topic_id`, `guid` | `created_time` | topic × day, plus pages |
| `listening_metrics` | `POST .../listening/topics/{topic}/metrics` | `topic_id`, `date`, `network` | `date` | topic × 5 days |
| `cases` | `POST /v1/{customer}/cases/filter` | `case_id` | `updated_time` | 7 days, plus pages |

### Record shapes

- **`profile_analytics`**: one record per profile and day: `customer_profile_id`, `reporting_period` (the day, in the time zone the network uses for daily activity: Pacific time for Facebook, Instagram and YouTube, UTC for the others) and `metrics`, an object keyed by metric name. Metrics a network doesn't have are absent from its records; breakdown metrics such as `posts_sent_by_post_type` or `lifetime_snapshot.followers_by_country` are objects.
- **`post_analytics`**: one record per post sent by a profile, with the post's fields (text, links, media, author, tags, the team member who sent it) and `metrics`, its lifetime metrics (`lifetime.*`).
- **`messages`**: everything in a group's Smart Inbox: posts the profiles sent and messages they received (comments, DMs, reviews), with `inbox_permalink`, `activity_metadata` (the first reply, tag, like and complete actions), `case_id`, `language_code` and `review_ratings`. A profile in several groups has its messages in each group's inbox, so the same `guid` can appear once per group.
- **`listening_messages`**: messages that match a Listening topic, with sentiment, language, location, author and per-message `metrics` (likes, replies, shares, impressions...).
- **`listening_metrics`**: per topic, day (UTC) and network, the topic's message volume, engagement, authors and sentiment counts in `metrics`.
- **`cases`**: Sprout cases with their status, priority, type, queue, assignees, tags and messages.

### Default metrics

When **Profile Metrics** is empty, `profile_analytics` requests `impressions`, `impressions_unique`, `reactions`, `likes`, `comments_count`, `shares_count`, `video_views`, `followers_gained`, `followers_lost`, `net_follower_growth`, `lifetime_snapshot.followers_count`, `posts_sent_count`, `posts_sent_by_post_type` and `posts_sent_by_content_type`.

When **Post Metrics** is empty, `post_analytics` requests `lifetime.impressions`, `lifetime.impressions_unique`, `lifetime.reactions`, `lifetime.likes`, `lifetime.comments_count`, `lifetime.shares_count`, `lifetime.post_shares_count`, `lifetime.video_views`, `lifetime.video_view_time`, `lifetime.post_content_clicks` and `lifetime.net_sentiment_score`.

The full list of metrics per network is in the [Metrics and Fields](https://api.sproutsocial.com/docs/#metrics-and-fields) section of the API docs. An unknown metric name fails the sync with a configuration error that names it.

## Incremental sync

Each incremental stream keeps one cursor per partition (profile, group or topic), so adding a profile or a topic backfills only that partition.

Some data keeps changing after it is created: post lifetime metrics grow for days after a post is published, messages get replies, tags and cases, and cases get updated. Each sync therefore starts **Lookback Window** days before the saved cursor. Raise it if your posts keep collecting engagement for longer; set it to 0 to read only new data.

`cases` uses `updated_time` as its cursor, so a case is synced again every time it is updated.

## Rate limits and request sizes

The API allows 60 requests per minute, refilled at one per second, and 250,000 requests per month. The connector paces itself at 58 requests per minute for the whole sync, and waits and retries on `429 Too Many Requests`.

The connector keeps every request within the API's limits:

- Profile analytics: at most one year per request.
- Post analytics and Listening messages: results are capped at 10,000 per query. Post analytics pages with the `guid` cursor the docs recommend for this, and Listening messages are read one day at a time.
- Cases: date filters of at most one week.

A first sync of a long history makes many requests. For example, Listening messages make at least one request per topic and day, so two topics over a year take more than 700 requests, or about 13 minutes.

## Authentication details

- An API token is sent as `Authorization: Bearer <token>`.
- With OAuth, the connector requests a token from Sprout's token endpoint with the `client_credentials` grant and `scope=organization_id`, sends it as a Bearer token, and requests a new one when it expires.

## Limitations and troubleshooting

- **403 on `check`**: the customer ID is wrong, or the credentials can't access it.
- **401**: the API token was revoked, or the OAuth client was deleted or its secret rotated.
- **No X (Twitter) data**: accept the X Content End User License Agreement in Sprout.
- `profile_analytics` and `post_analytics` skip profiles whose network the analytics endpoints don't cover (the API answers `Customer Profiles not a supported type`), with a message in the sync log. From the docs' metrics tables, these are Google My Business profiles, and Bluesky profiles in `profile_analytics`.
- **Google My Business** data is limited by Sprout to the last 30 days. **Yelp, Trustpilot, TripAdvisor and Glassdoor** data isn't available through the API.
- Sprout doesn't provide X data or Reddit message-level data in Listening; Reddit still counts in `listening_metrics` when `REDDIT` is in **Listening Networks**.
- The API rejects Listening message requests that have no network or profile filter, so the connector always sends `network.eq(...)` with the **Listening Networks**.
- Paid (ad account) data and publishing posts aren't synced.

## Notes on the API documentation

A few points of the Sprout API docs are ambiguous. The connector handles both readings:

- The topics example is a bare JSON array, while every other endpoint wraps results in `{"data": [...]}`. Both are accepted.
- The Listening message example nests `sentiment`, `explicit_label` and `language` under `listening_metadata`, while the field table lists them at the top level. The connector always puts them at the top level.
- The docs don't say that a network or profile filter is required on Listening requests, but every example has one and the API returns `400 Listening Messages requests must have a network or a profile filter` without it.
- `availability_time` of topics is an ISO datetime in the field table and epoch milliseconds in the example. The schema accepts both.

## Changelog

<details>
  <summary>Expand to review</summary>

| Version | Date       | Pull Request | Subject         |
| :------ | :--------- | :----------- | :-------------- |
| 0.0.4   | 2026-12-07 | [7](https://github.com/grimaldi89/airbyte-source-sprout-social/pull/7) | Read listening_metrics in 5-day windows, page post_analytics until an empty page |
| 0.0.3   | 2026-12-07 | [5](https://github.com/grimaldi89/airbyte-source-sprout-social/pull/5) | Skip profiles the analytics endpoints don't support |
| 0.0.2   | 2026-12-07 | [3](https://github.com/grimaldi89/airbyte-source-sprout-social/pull/3) | Send a network filter on Listening requests, add the Listening Networks option |
| 0.0.1   | 2026-12-06 | [1](https://github.com/grimaldi89/airbyte-source-sprout-social/pull/1) | Initial release |

</details>
