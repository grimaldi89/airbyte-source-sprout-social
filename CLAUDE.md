# airbyte-source-sprout-social

Custom Airbyte source connector for the Sprout Social API. The owner has no Sprout API key, so the API is simulated by a mock server built from the official docs, and every test (unit, CI, E2E on a real Airbyte) runs against that mock.

Talk to the owner in Portuguese.

## Rules from the owner

- Same structure, CI, E2E, rulesets, versioning and Dependabot as the sibling repo `/home/rgrimaldi/airbyte-corewebvitals` (GitHub `grimaldi89/airbyte-source-chrome-ux-report`). Copy its `.github/` (workflows, scripts, rulesets, dependabot, docker), CONTRIBUTING.md, README layout, docs/architecture.md, ELv2 LICENSE, and adapt them.
- Before publishing to GitHub, check that no API key or secret is in the repo, and confirm with the owner that it should be public.
- Merges into `main` are done by the owner, never by Claude without explicit permission. PRs into `main` only come from `dev`.
- Lessons from the CrUX repo: `pull_request_target` is blocked on public repos (use `workflow_run` + commit status for the branch policy); pin `abctl` with `gh release download`; dismiss Dependabot alerts for deps pinned by `airbyte-cdk` as tolerable risk.

## Scope decided with the owner

- Auth: API token **and** OAuth client_credentials (`POST https://identity.sproutsocial.com/oauth2/84e39c75-d770-45d9-90a9-7b79e3037d2c/v1/token`, form fields client_id, client_secret, grant_type=client_credentials, scope=organization_id). Both sent as `Authorization: Bearer`.
- Streams: clients, profiles, tags, groups, users, topics, teams, queues (metadata, full refresh); profile_analytics (daily), post_analytics, messages, listening_messages, listening_metrics, cases (incremental).

## Connector (`source-sprout-social/`, done)

- Manifest-only low-code connector, `airbyte/source-declarative-manifest:7.49.0`, small `components.py`.
- Config: customer_id, credentials (oneOf api_token / oauth2 client_credentials), start_date, lookback days, optional profile_ids / topic_ids, profile_metrics / post_metrics lists. Hidden `api_url` (default https://api.sproutsocial.com) and `token_url`, so tests point to the mock.
- OAuthAuthenticator: use `refresh_request_body: {scope: organization_id}`, not `scopes` (the CDK sends `scopes`, plural).
- Check stream: groups (customer-scoped, catches a wrong customer_id).
- Record extractor in components.py accepts `{"data": [...]}` and a bare array (the docs' topics example is a bare array).
- profile_analytics / post_analytics: one partition per profile (hidden parent stream filtered by profile_ids). Page paging stops on `current_page >= total_pages` (a page past total_pages is a 400). post_analytics uses the guid cursor (`sort: ["guid:asc"]`, `guid.gt(last)`, no `page`, stop on short/empty page) to avoid the 10k result cap. Profile windows ≤ 1 year.
- messages: partition per group (`group_id.eq`, exactly one), `page_cursor` from `paging.next_cursor`, stop when there's no paging, sort created_time:asc, limit 100.
- listening_messages: per topic, page paging, daily windows (10k cap). listening_metrics: per topic, dimensions created_time.by(day) + network, no paging.
- cases: `updated_time.in(...)` windows of at most 7 days, cursor paging, sort updated_time:asc.
- Range filters use `..` (inclusive end) with inclusive window ends.
- Rate limit 60 req/min: `api_budget` + RATE_LIMITED on 429, RETRY on 202 and 5xx, config error on 401/403.
- As built: metrics are free strings (no enum) with defaults in the manifest's jinja; profile windows P365D, posts P90D (guid cursor), messages P7D, listening messages P1D, listening metrics P5D (≤ 50 rows: the topic metrics `limit` default is undocumented, other clients say 50; `listening_networks` maxItems 10), cases P7D; every body sends `timezone: UTC`; lookback `P{lookback_days}D` (default 7) on every incremental stream; budget 58/min. `url` (not deprecated `url_base`/`path`).
- Unit tests (`unit_tests/`, Poetry, airbyte-cdk pinned to 7.49.0, which needs Python >= 3.11, so CI matrix is 3.11-3.13) start the mock in-process with its clock frozen at test start, and load the manifest without `api_budget`. Local venv: `.venv/` at the repo root (`pip install airbyte-cdk==7.49.0 pytest`).
- The CDK drops null values from records; one OAuth token request per stream (each stream has its own authenticator).

## Mock server (`mock_server/sprout_mock/`, stdlib only)

Done:
- `filters.py`: parser/evaluator of the filter syntax (eq, neq, gt, gte, lt, lte, in a..b / a...b, exists, match; comma = OR inside one entry).
- `data.py`: deterministic dataset (seeded hashes, nothing stored). 10 profiles across networks, 2 groups, tags, users, 2 topics, teams, queues, posts, inbox messages, cases, listening messages. Data depends on "now": post lifetime metrics grow for 7 days, cases update over 4 days.
- `metrics.json`: per-network profile/post metric keys parsed from the docs by `.local/parse_metrics.py`.
- `server.py` + `__main__.py` (`python -m sprout_mock`, options also as `SPROUT_MOCK_*` env vars; `--now` freezes the clock, `--rate-limit 0` disables limits, `--token-ttl` to test refresh). Defaults: API token `mock-api-token`, client `mock-client-id` / `mock-client-secret`, customer 1234567.
  - Control endpoints: `GET /_mock/health`, `GET|DELETE /_mock/requests` (`?path=regex`), `GET|POST|DELETE /_mock/faults` (`{status, body, headers, path, method, times, delay}`), `POST /_mock/reset`.
  - Page cursors (messages, cases) are HMAC-signed offsets bound to the request body; a cursor reused with another body is a 400.

- Tests in `mock_server/tests/` (pytest, server in a thread, clock frozen at 2026-12-06T12:00Z): `cd mock_server && python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest`. Inbox messages have `_action_last_update` only if a reply happened by "now", so `action_last_update_time` filters only match messages with an action.
- `mock_server/Dockerfile` (python:3.12-slim + tzdata, non-root, healthcheck on `/_mock/health`, port 8080): `docker build -t sprout-mock:dev mock_server`, configured with `SPROUT_MOCK_*` env vars.

- Docs: README, CONTRIBUTING, `docs/architecture.md` (includes the table of docs ambiguities), `docs/integrations/sources/sprout-social.md`.
- `.github/`: CI (version check, unit tests, mock tests, spec/discover, check+read against the mock container, gitleaks), E2E (abctl + mock container on the `kind` network, reached by IP), release, branch policy, rulesets, Dependabot. No repository secrets are needed.

To do:
- Get CI and E2E green on GitHub, then the owner imports the rulesets and sets `dev` as default branch.

## Docs ambiguities to document (and how the mock resolves them)

- Topics example is a bare array with epoch-ms `availability_time`. The mock returns the envelope; the connector accepts both.
- Listening message example puts sentiment, explicit_label and language under `listening_metadata`, while the field table lists them top-level. The mock follows the example.
- `message_count` vs `messages_count`: both accepted.
- Case example JSON is malformed (`{[ ... ]}`). The mock uses arrays. Case `type` is lowercase in the example and uppercase in filters.
- The OAuth token response isn't documented. The mock assumes standard `access_token`, `token_type` and `expires_in`.
- Default timezone isn't documented for messages and analytics; the mock assumes UTC (cases: America/Chicago, as documented). 
- Metrics not available for a profile's network are omitted. An unknown metric returns 400.
- GMB data is limited to the last 30 days (messages).
- Analytics on a profile of an unsupported network: the live API answers 400 "Customer Profiles not a supported type: [<id>]" (seen by the owner on post_analytics). The connector IGNOREs that 400 (one profile per request, so the profile is skipped with a log line). The mock rejects networks without a metrics table in the docs: GMB for both endpoints, Bluesky for profile analytics.
- No X data and no Reddit message-level data in Listening (Reddit still counts in topic metrics).
- Listening messages need a `network` or `profile` filter (not in the docs; the live API returned "Listening Messages requests must have a network or a profile filter", seen by the owner). The connector sends `network.eq(...)` from the `listening_networks` config (default FACEBOOK, INSTAGRAM, YOUTUBE, LINKEDIN, TUMBLR, WWW, TIKTOK, BLUESKY, the values the docs' examples use) on both Listening streams; the mock enforces it on messages.
- Posts/messages return only the requested fields (guid only when `fields` is omitted); listening messages always include guid, as in the example. Topic metric dimension values are lowercase (the docs' examples disagree).
- `created_time` is required by the mock for posts and group messages (the default range isn't documented). Post sort default: `created_time:desc`.
- Post page size: `limit` takes 100 but the docs say "50 messages per response"; the guid cursor stops only on an empty page, and the mock returns at most 50 per response. Topic metrics `limit` default: undocumented, other clients (n8n node) say 50; the mock drops rows past it.
- "A guid range on a metrics request" is read as the topic metrics endpoint: post_analytics accepts metrics with the guid cursor.
- Unknown topic id: 403, like an unknown profile, group or customer. Yelp, Trustpilot, TripAdvisor and Glassdoor are excluded.

## Reference

`.local/sprout-api-docs.txt` (gitignored) is the text of the Sprout API docs:
- Auth: around line 100.
- Metadata: 329.
- Analytics: 600–882.
- Messages: 883.
- Listening: 1040–1443.
- Cases: 1929.
- Field tables: 2078.
- Post types: 2364.
- Topic metrics: 2506.
- Per-network metrics: 2537–3721.

The CDK 7.49.0 source is in `/home/rgrimaldi/airbyte-corewebvitals/.venv/lib/python3.12/site-packages/airbyte_cdk`.
