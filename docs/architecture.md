# Architecture: source-sprout-social

This document describes how the Sprout Social source connector and its mock server are built, and how the connector follows the conventions Airbyte sets for connectors. It is written for contributors and reviewers. For setup and usage, see the [user documentation](integrations/sources/sprout-social.md).

## Overview

The connector is a **manifest-only, low-code** Airbyte source:

- [`manifest.yaml`](../source-sprout-social/manifest.yaml) declares the spec, authentication, streams, partitions, date windows, paging, incremental sync, error handling, rate limiting and schemas with the [Declarative (low-code) framework](https://docs.airbyte.com/platform/connector-development/config-based/low-code-cdk-overview).
- [`components.py`](../source-sprout-social/components.py) holds two small custom components for API quirks YAML can't express: `SproutRecordExtractor` and `FlattenListeningMetadata`.
- The runtime is Airbyte's `source-declarative-manifest` base image, pinned in [`metadata.yaml`](../source-sprout-social/metadata.yaml).

There is no Sprout Social account behind this project, so [`mock_server/`](../mock_server/) imitates the API from its public docs, and every test runs against it.

```mermaid
flowchart LR
  subgraph Airbyte["Airbyte platform"]
    P["Scheduler / worker"]
    D[("Destination")]
  end
  subgraph Image["source-sprout-social image"]
    SDM["source-declarative-manifest<br/>(airbyte-cdk 7.49.0)"]
    M["manifest.yaml"]
    C["components.py"]
    SDM --> M
    SDM --> C
  end
  subgraph Sprout["Sprout Social (or the mock)"]
    T["identity.sproutsocial.com<br/>OAuth token"]
    A["api.sproutsocial.com<br/>/v1/..."]
  end
  P -- "spec / check / discover / read<br/>(Airbyte Protocol over stdout)" --> SDM
  SDM -- "client_credentials" --> T
  SDM -- "HTTPS, Authorization: Bearer" --> A
  P --> D
```

## Airbyte Protocol commands

| Command    | What it does here | API calls |
| :--------- | :---------------- | :-------- |
| `spec`     | Returns the connection specification: `customer_id`, `credentials` (API token or OAuth client, secrets marked `airbyte_secret`), `start_date`, `lookback_days`, `profile_ids`, `topic_ids`, `profile_metrics`, `post_metrics`, and the hidden `api_url` and `token_url`. | None |
| `check`    | `CheckStream` reads `groups`. The endpoint is scoped to the customer, so it catches bad credentials (401) and a wrong customer ID (403). | 1, plus 1 token request with OAuth |
| `discover` | Returns the 14 streams with their schemas, primary keys and cursors. | None |
| `read`     | Reads the configured streams, emitting records and per-partition state. | See [Request volume](#request-volume) |

## Authentication

A `SelectiveAuthenticator` picks the authenticator from `credentials.auth_type`:

- `api_token`: a `BearerAuthenticator`.
- `oauth2`: an `OAuthAuthenticator` with `grant_type: client_credentials`, posting `client_id`, `client_secret` and `scope=organization_id` as a form to the token endpoint, and refreshing the token when `expires_in` runs out. The scope goes in `refresh_request_body`, because the CDK's `scopes` option sends a field named `scopes`.

Both send `Authorization: Bearer <token>`, as the API expects. The token endpoint is the hidden `token_url`, so tests can point it at the mock. Each stream has its own authenticator instance, so a sync requests one OAuth token per stream.

## Streams

| Stream | Endpoint | Partitions | Window | Paging |
| :----- | :------- | :--------- | :----- | :----- |
| metadata streams | `GET .../metadata/...` | | | none |
| `profile_analytics` | `POST /analytics/profiles` | profile | 365 days | page |
| `post_analytics` | `POST /analytics/posts` | profile | 90 days | guid cursor |
| `messages` | `POST /messages` | group | 7 days | next_cursor |
| `listening_messages` | `POST /listening/topics/{id}/messages` | topic | 1 day | page |
| `listening_metrics` | `POST /listening/topics/{id}/metrics` | topic | 5 days | none |
| `cases` | `POST /cases/filter` | | 7 days | next_cursor |

### Partitions

The analytics and listening endpoints take profile or topic IDs, which the connector reads from the metadata endpoints with a `SubstreamPartitionRouter`. The parents are two hidden streams, `selected_profiles` and `selected_topics`: copies of `profiles` and `topics` with a `RecordFilter` that applies the optional `profile_ids` and `topic_ids`. They aren't in the catalog.

`messages` is partitioned by group because the endpoint takes exactly one `group_id`, and a group's inbox is the unit Sprout organizes messages by.

One partition per profile, rather than all profiles in one request, keeps the state per profile: adding a profile backfills only that profile.

### Request bodies

Every POST body is a `RequestBodyJsonObject`. Filters are strings in the API's syntax, built from the partition and the date window:

```json
{
  "filters": ["customer_profile_id.eq(2000002)", "created_time.in(2026-11-01T00:00:00..2026-11-30T23:59:59)"],
  "fields": ["guid", "created_time", "text", "internal.tags.id", "..."],
  "metrics": ["lifetime.impressions", "..."],
  "sort": ["guid:asc"],
  "timezone": "UTC",
  "limit": 100
}
```

- Ranges use `..`, which includes the end, with the window's inclusive end (one second or one day before the next window starts), so windows neither overlap nor leave gaps.
- `timezone` is always `UTC`. The cases endpoint defaults to America/Chicago, and the defaults of the other endpoints aren't documented.
- `fields` lists every documented field, since the posts and messages endpoints return only `guid` when it's omitted.
- `limit` is the documented maximum, 100 (1000 for profile analytics).

### Date windows

Each incremental stream uses a `DatetimeBasedCursor` whose `step` keeps every request within the API's limits:

| Stream | Limit in the docs | Step |
| :----- | :---------------- | :--- |
| `profile_analytics` | `reporting_period`: at most one year | 365 days |
| `cases` | date filters: at most one week | 7 days |
| `listening_messages` | 10,000 results per query, page paging only | 1 day |
| `post_analytics` | 10,000 results per query, but paged with the guid cursor | 90 days |
| `listening_metrics` | `limit` rows per response, default not documented (other clients say 50): one row per day and network | 5 days (at most 10 networks) |
| `messages` | none documented | 7 days |

### Paging

The API has three paging schemes, each a `DefaultPaginator` with a `CursorPagination` strategy:

| Scheme | Used by | Next request | Stops when |
| :----- | :------ | :----------- | :--------- |
| Page | profile analytics, listening messages | `page: current_page + 1` in the body | `current_page >= total_pages`, or a short page if `total_pages` is missing (the listening example omits it). Asking for a page past `total_pages` is a 400, so the connector never does. |
| `next_cursor` | messages, cases | `page_cursor: paging.next_cursor` in the body | the response has no `paging` |
| guid cursor | post analytics | adds `guid.gt(<last guid>)` to the filters, with `sort: ["guid:asc"]` and no `page` | a page is empty, as the docs say. A short page isn't the end: the docs also say posts come 50 per response, whatever the `limit`. |

The guid cursor is the docs' workaround for the 10,000 results cap of the analytics endpoints. The paginator has no `page_token_option`: the request body template reads `next_page_token` and appends the filter itself.

```mermaid
sequenceDiagram
  autonumber
  participant P as Partition (profile)
  participant W as Date window
  participant R as Requester
  participant B as api_budget
  participant API as Sprout API
  participant E as Error handler

  P->>W: window 1 (90 days)
  W->>R: filters: profile, created_time.in(window)
  R->>B: acquire (58/min)
  R->>API: POST /analytics/posts, sort guid:asc
  API-->>E: 50 posts
  E-->>R: last guid = fb:..._2026110301
  R->>API: + guid.gt(fb:..._2026110301)
  API-->>E: 37 posts
  R->>API: + guid.gt(fb:..._2026112714)
  API-->>E: no posts (done)
  W->>R: window 2
  Note over E: 429 → wait and retry, 202 / 5xx → retry,<br/>400 / 401 / 403 → config_error
```

### Request volume

A sync makes about:

- 8 requests for the metadata streams, plus 2 for the hidden parents;
- per profile: one `profile_analytics` request per year and one `post_analytics` request per 90 days and per 100 posts;
- per group: one `messages` request per week and per 100 messages;
- per topic: one `listening_messages` request per day and per 100 messages, and one `listening_metrics` request per 5 days;
- one `cases` request per week and per 100 cases.

At 58 requests per minute, a daily incremental sync of 10 profiles, 2 groups and 2 topics takes about a minute; a first sync of a year of history takes tens of minutes, mostly for Listening messages.

## Record model

- `SproutRecordExtractor` reads `data` from the response envelope, and also accepts a bare array, which is how the docs' topics example is shaped. Anything else yields no records.
- `profile_analytics` records move `dimensions.customer_profile_id` and `dimensions["reporting_period.by(day)"]` to the top level with `AddFields`, and drop `dimensions`.
- `listening_metrics` records get `topic_id` from the partition, and `date` and `network` from the dimensions.
- `messages` records get `group_id`, and `listening_messages` records `topic_id`, from the partition: the API doesn't return them, and they're part of the primary key.
- `FlattenListeningMetadata` moves `sentiment`, `explicit_label` and `language` to the top level of listening messages, wherever the API puts them (see [The mock server](#the-mock-server)).
- Metrics stay in a `metrics` object keyed by metric name. Metric names contain dots (`lifetime.impressions`), and the set depends on the network and the config, so the schemas declare `metrics` as an open object.

All schemas are inline in the manifest, with `additionalProperties: true` and nullable fields, so fields Sprout adds later reach the destination without a release.

## Incremental sync and state

State is kept per partition (profile, group or topic), as `ConcurrentPerPartitionCursor` does for substreams:

```json
{
  "states": [
    {"partition": {"profile_id": 2000002, "parent_slice": {}}, "cursor": {"created_time": "2026-12-06T11:58:02Z"}}
  ],
  "state": {"created_time": "2026-12-06T11:58:02Z"},
  "use_global_cursor": false
}
```

Sprout data changes after it is created: post lifetime metrics grow, messages get replies, tags and cases, cases get updated. Every incremental stream therefore has `lookback_window: P{lookback_days}D`: a sync starts that many days before the saved cursor, and **Append + Deduped** on the primary key keeps the latest version of the re-read records. `cases` uses `updated_time` as its cursor, so every update to a case brings it back.

## Error handling and rate limiting

| Situation | Handling | Failure type |
| :-------- | :------- | :----------- |
| `429` | `RATE_LIMITED`: exponential backoff and retry | transient |
| `202` ("not ready, retry") | `RETRY`: the CDK treats 2xx as success unless told otherwise | transient |
| `5xx`, network errors | CDK default retries with exponential backoff | `system_error` after 8 retries |
| `401` | `FAIL`: check the token or OAuth client | `config_error` |
| `403` | `FAIL` with the API's message: check the customer ID and access | `config_error` |
| `400` `Customer Profiles not a supported type: [<id>]` | `IGNORE`: the analytics endpoints don't cover that profile's network, and each analytics request has one profile, so the profile is skipped with a log message | |
| other `400` | `FAIL` with the API's message, for example `Invalid metrics: nope` | `config_error` |

The API allows 60 requests per minute, refilled at one per second. The manifest's `api_budget` declares a `MovingWindowCallRatePolicy` of 58 per minute for all requests of a sync, with a small margin for clock drift and for other clients of the same account, and reads `X-RateLimit-Remaining`.

## The mock server

[`mock_server/sprout_mock/`](../mock_server/sprout_mock/) is a `ThreadingHTTPServer` with no dependencies outside the Python standard library:

| Module | Contents |
| :----- | :------- |
| `filters.py` | Parser and evaluator of the filter syntax: `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in(a..b)` and `in(a...b)`, `exists`, `match`; a comma inside one entry means OR |
| `data.py` | A deterministic dataset: 10 profiles across networks, 2 groups, tags, users, 2 topics, teams, queues, posts, inbox messages, cases and listening messages |
| `metrics.json` | Profile and post metric names per network, parsed from the docs |
| `server.py` | Endpoints, validation, field selection, paging, auth, rate limits, control endpoints |
| `__main__.py` | `python -m sprout_mock`, configured with flags or `SPROUT_MOCK_*` environment variables |

**Data.** Nothing is stored: each record comes from a hash of a seed and its coordinates (profile, day, index), so any date range can be served and the same request always returns the same data. Only "now" moves: records after now don't exist yet, post metrics grow during the week after publishing, replies arrive minutes to hours after a message, and cases get updated over four days. That is what makes incremental syncs and lookback windows testable. The clock can be frozen with `--now`.

**What it validates**, as the docs describe: required filters and fields, at most 100 profiles or IDs per request, one year of profile analytics, one week of case filters, `limit` maximums, pages past `total_pages`, invalid or reused `page_cursor`s, the guid cursor rules, unknown metrics, fields, dimensions and filter fields, timezones, and `Content-Type`/`Accept`. Errors are `{"error": "..."}` with the documented status codes.

**Control endpoints**, for tests: `/_mock/faults` queues error responses (status, body, headers, delay, matching path and method), `/_mock/requests` returns the request log (with the OAuth client secret masked), `/_mock/reset` clears both and the rate limit buckets.

### Ambiguities in the API docs

| Point | The docs say | The mock | The connector |
| :---- | :----------- | :------- | :------------ |
| Topics response | The example is a bare array | Returns the `data` envelope | Accepts both |
| Topic `availability_time` | ISO datetime in the table, epoch milliseconds in the example | Epoch milliseconds | Schema accepts both |
| Listening `sentiment`, `explicit_label`, `language` | Top-level in the table, under `listening_metadata` in the example | Follows the example | Moves them to the top level either way |
| Topic metric `messages_count` | `messages_count` in the table, `message_count` in an example | Accepts both | Requests `messages_count` |
| Topic metric dimension values | Lowercase in one example, uppercase in another | Lowercase | Passes them through |
| Case example JSON | Malformed (`{[ ... ]}`) | Arrays for `messages` and `tags` | Arrays |
| Case `type` | Lowercase in the example, uppercase in the filters | Lowercase values, case-insensitive filters | Passes it through |
| OAuth token response | Not documented | `access_token`, `token_type`, `expires_in` | Reads `access_token` and `expires_in` |
| Default timezone | America/Chicago for cases, not documented elsewhere | UTC except cases | Always sends `UTC` |
| Post analytics page size | `limit` takes values like 100, but "pagination is based on 50 messages per response" | Accepts up to 100, returns at most 50 | Sends 100, stops only on an empty page |
| Topic metrics `limit` default | Not documented (other clients say 50) | 50: extra rows are dropped | 5-day windows: at most 50 rows |
| Required `created_time` for posts and messages | Required for posts, unclear for messages | Required for both | Always sent |
| Fields of posts and messages | Only `guid` when `fields` is omitted | Only requested fields | Requests every field |
| Guid range "on a metrics request" | A 400 | Applies to topic metrics, not to post analytics with metrics | Uses the guid cursor with metrics |

The mock also follows the docs' network limitations: the analytics endpoints answer `400 Customer Profiles not a supported type: [<ids>]` (the live API's message) for profiles whose network has no metrics table in the docs: Google My Business for both endpoints, Bluesky for profile analytics. Google My Business messages cover the last 30 days only, Listening has no X data and no Reddit messages (Reddit still counts in topic metrics). Like the live API, it rejects Listening message requests without a `network` or `profile` filter; the docs don't say so, but the live API returned that error.

## Security

- The API token and the OAuth client ID and secret are `airbyte_secret`, so Airbyte encrypts them and masks them in the UI and logs.
- Credentials are only sent in the `Authorization` header and the token request body, never in URLs.
- `metadata.yaml` declares `allowedHosts`: `api.sproutsocial.com` and `identity.sproutsocial.com`.
- Real configs live in `secrets/`, which is git-ignored. CI runs a [gitleaks](https://github.com/gitleaks/gitleaks) scan on every pull request. The mock's credentials (`mock-api-token`, `mock-client-id`, `mock-client-secret`) are public on purpose.

## How the connector follows Airbyte conventions

| Convention | Where it's met |
| :--------- | :------------- |
| Manifest-only connector on the pinned `source-declarative-manifest` base image | `metadata.yaml` → `connectorBuildOptions.baseImage`, tags `cdk:low-code` and `language:manifest-only` |
| Manifest `version` matches the base image's CDK | `manifest.yaml` → `version: 7.49.0`; checked in CI |
| Connector folder named `source-<name>`, image `airbyte/source-<name>` | `source-sprout-social/`, `dockerRepository` |
| Registry metadata: definition ID, release stage, support level, license, docs URL, icon | `metadata.yaml`, `icon.svg` |
| Network access declared | `allowedHosts` |
| Secrets marked `airbyte_secret`, test-only fields `airbyte_hidden` | `spec`; checked in CI |
| Every stream has a schema and a primary key; incremental streams have a cursor | `schemas:`, `primary_key`, `incremental_sync`; checked in CI |
| User-fixable errors are `config_error` with actionable messages | `error_handler.response_filters` |
| Rate limits respected | `api_budget`, `RATE_LIMITED` on 429 |
| User docs with prerequisites, setup guide, sync modes, streams, limitations and changelog | `docs/integrations/sources/sprout-social.md` |
| Changelog row for every `dockerImageTag` | docs changelog; checked in CI |
| Unit tests in `unit_tests/` (Poetry project) | `unit_tests/test_source.py` |
| Connector Acceptance Test configuration | `acceptance-test-config.yml` |
| Semantic versioning | `dockerImageTag` |
| Elastic License 2.0 | `metadata.yaml` → `license: ELv2`, `LICENSE` |

The folder layout mirrors the Airbyte monorepo (`airbyte-integrations/connectors/source-sprout-social/` and `docs/integrations/sources/sprout-social.md`), so the connector can be contributed upstream by copying the two paths.

## Testing

```mermaid
flowchart LR
  PR["Pull request"] --> MT["Mock server tests<br/>pytest + image health"]
  PR --> U["Unit tests<br/>Python 3.11–3.13<br/>connector vs in-process mock"]
  PR --> K["Connector checks<br/>spec, discover,<br/>metadata, changelog"]
  PR --> A["Check and read<br/>base image vs mock container"]
  PR --> E["E2E<br/>real Airbyte vs mock container"]
  PR --> S["Secret scan<br/>gitleaks"]
```

| Layer | What it covers | Where |
| :---- | :------------- | :---- |
| Mock server tests | The filter parser, the dataset's behavior over time, auth, rate limits, errors, control endpoints, and every endpoint's validation, fields and paging. | [`mock_server/tests/`](../mock_server/tests/) |
| Unit tests | The custom components; `spec`, `check` (both auth methods, bad token, wrong customer) and `discover`; every stream read against the mock and compared with the mock's dataset; partitions and filters from the config; date windows within the API limits; page, next_cursor and guid cursor paging (with a mock 5 times busier); incremental state and lookback; retries on 429, 202 and 5xx; config errors on 400 and 401. The API budget is removed from the manifest in tests so they don't wait. | [`unit_tests/test_source.py`](../source-sprout-social/unit_tests/test_source.py) |
| Connector checks | `spec` and `discover` in the real base image, and version consistency. | [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) |
| Check and read against the mock API | `check` and `read` of every stream in the real base image against the mock container with the real rate limit. | [`.github/workflows/ci.yml`](../.github/workflows/ci.yml) |
| E2E | The image registered in a real Airbyte, two syncs against the mock. | [`.github/workflows/e2e.yml`](../.github/workflows/e2e.yml) |
| Acceptance tests | Airbyte's Connector Acceptance Tests, run inside the Airbyte monorepo with a real `secrets/config.json`. | [`acceptance-test-config.yml`](../source-sprout-social/acceptance-test-config.yml) |

## Release process

Changes reach `main` through `dev`, and every pull request runs the checks above. See [CONTRIBUTING.md](../CONTRIBUTING.md) for the branch model and the versioning rules.

```mermaid
flowchart LR
  F["feature/* branch"] -- "PR: all checks + E2E" --> D["dev"]
  D -- "PR: branch policy + all checks + E2E" --> M["main"]
  M --> R["Release workflow:<br/>CI + E2E on main"]
  R -- "tests pass and<br/>new dockerImageTag" --> I["ghcr.io image<br/>amd64 + arm64"]
  R --> T["tag v&lt;version&gt;<br/>+ GitHub release"]
```

The image is built by [`.github/docker/Dockerfile`](../.github/docker/Dockerfile) the same way `airbyte-cdk image build` builds manifest-only connectors: the base image from `metadata.yaml` plus `manifest.yaml` and `components.py` in `source_declarative_manifest/`.

### End-to-end test

[`.github/workflows/e2e.yml`](../.github/workflows/e2e.yml) tests the image the way Airbyte runs it: the platform registering a custom connector, running `spec`, `check` and `discover` as Kubernetes jobs, storing the catalog, applying a configured catalog, and passing state between syncs.

The mock runs as a Docker container on the `kind` network that `abctl` creates for its cluster. Airbyte's connector pods reach it by its IP on that network, through the kind node, and the runner reads its control endpoints at the same IP.

```mermaid
sequenceDiagram
  participant GH as GitHub runner
  participant AB as Airbyte (abctl, kind)
  participant C as Connector pod
  participant MK as Mock container (kind network)
  GH->>GH: build the connector and mock images
  GH->>AB: abctl local install, load the connector image
  GH->>MK: docker run --network kind
  GH->>AB: create custom source definition
  AB->>C: spec
  GH->>AB: create source (OAuth, api_url = mock IP), check, discover
  AB->>C: check / discover
  C->>MK: token + API requests
  GH->>AB: create connection to /dev/null, sync
  AB->>C: read (no state)
  C->>MK: requests
  GH->>AB: sync again
  AB->>C: read (with state)
  GH->>MK: request log: OAuth used, only 200 and 429
  GH->>GH: every stream has records; sync 2 emits fewer
```

## Design decisions

| Decision | Why | Trade-off |
| :------- | :-- | :-------- |
| Low-code manifest instead of a Python CDK connector | Smaller, reviewable, upgradable with the base image, editable in the Connector Builder | Two quirks still need custom components, so `AIRBYTE_ENABLE_UNSAFE_CODE=true` is required |
| A mock built from the docs instead of recorded responses | No account is available, and a stateful mock tests paging, windows, rate limits, auth expiry and incremental behavior, which recordings can't | The mock is only as right as the docs; where they're ambiguous, the connector accepts every reading |
| One partition per profile, group and topic | Per-partition state; the messages endpoint requires one group | More requests than batching profiles |
| guid cursor for post analytics | The docs' way around the 10,000 results cap | Pages within a window are sequential |
| Daily windows for Listening messages | Keeps each query under the 10,000 results cap with page paging | At least one request per topic and day |
| Lookback window on every incremental stream | Metrics, replies and cases change after creation | Re-reads recent data on every sync; needs Append + Deduped |
| `cases` cursor on `updated_time` | Case updates matter more than creation | A case is re-synced on every update |
| All requests with `timezone: UTC` | Consistent windows and cursors, whatever each endpoint's default | Profile analytics days still follow each network's own time zone, as the API reports them |
| API budget of 58/min instead of 60 | Margin for clock drift and other clients of the same account | Slightly slower syncs |
