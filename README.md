# Airbyte source: Sprout Social

[![CI](https://github.com/grimaldi89/airbyte-source-sprout-social/actions/workflows/ci.yml/badge.svg)](https://github.com/grimaldi89/airbyte-source-sprout-social/actions/workflows/ci.yml)

An [Airbyte](https://airbyte.com) source connector for the [Sprout Social API](https://api.sproutsocial.com/docs/). It syncs your Sprout customer metadata, daily analytics of your owned social profiles, lifetime analytics of your posts, Smart Inbox messages, Listening topic messages and metrics, and cases.

> **Status:** alpha (`0.0.1`). The connector isn't in the Airbyte connector catalog yet. This repository uses the same folder layout as the [Airbyte monorepo](https://github.com/airbytehq/airbyte) so it can be submitted there.

> **Tested against a mock, not the real API.** The connector was built without a Sprout Social account. Every test (unit tests, CI and the end-to-end test on a real Airbyte) runs against [a mock server](mock_server/) built from the public API docs. See [Testing without an API key](#testing-without-an-api-key).

## Streams

| Stream | Data | Sync modes |
| :----- | :--- | :--------- |
| `clients`, `profiles`, `tags`, `groups`, `users`, `topics`, `teams`, `queues` | Customer metadata | Full Refresh |
| `profile_analytics` | Daily metrics per owned profile (impressions, engagement, followers...) | Full Refresh, Incremental |
| `post_analytics` | Posts sent by your profiles, with their lifetime metrics | Full Refresh, Incremental |
| `messages` | Smart Inbox messages per group: sent posts, comments, DMs, reviews, with Sprout actions | Full Refresh, Incremental |
| `listening_messages` | Messages matching your Listening topics | Full Refresh, Incremental |
| `listening_metrics` | Daily Listening topic metrics per network | Full Refresh, Incremental |
| `cases` | Sprout cases, synced on every update | Full Refresh, Incremental |

## Requirements

- A Sprout Social plan with API access, and a user with the API Permissions permission.
- Your Sprout customer ID, and an API token or the client ID and secret of a machine-to-machine OAuth client.

See the [connector documentation](docs/integrations/sources/sprout-social.md) for the setup guide.

## Repository layout

| Path | Contents |
| :--- | :------- |
| [`source-sprout-social/`](source-sprout-social/) | The connector: a low-code `manifest.yaml`, two small custom components in `components.py`, metadata and tests |
| [`mock_server/`](mock_server/) | A mock of the Sprout Social API (Python standard library only), with its tests and Dockerfile |
| [`docs/integrations/sources/sprout-social.md`](docs/integrations/sources/sprout-social.md) | User documentation: setup, streams, incremental sync, rate limits, limitations |
| [`docs/architecture.md`](docs/architecture.md) | Architecture: request flow, paging, state, error handling, the mock, testing, and how the connector follows Airbyte conventions |
| [`.github/`](.github/) | CI, E2E and release workflows, the scripts they use, rulesets and Dependabot |

## Docker image

Once released, a prebuilt image (linux/amd64 and linux/arm64) is published to the GitHub Container Registry:

```bash
docker pull ghcr.io/grimaldi89/source-sprout-social:0.0.1
```

To use it in a self-managed Airbyte instance, add it as a custom Docker connector (**Settings → Sources → New connector → Add a new Docker connector**) with the image `ghcr.io/grimaldi89/source-sprout-social` and the tag `0.0.1`.

## Testing without an API key

[`mock_server/`](mock_server/) imitates the Sprout Social API from its public documentation:

- every endpoint the connector reads, with the documented request validation: required filters, date range limits, maximum page sizes, page numbers past the last page, invalid cursors, unknown metrics and fields;
- the filter syntax (`eq`, `neq`, `gt`, `in(a..b)`, `exists`, `match`...), field selection, page, `next_cursor` and `guid` cursor paging, and the 10,000 results cap;
- API token and OAuth `client_credentials` authentication, with expiring tokens;
- the rate limit of 60 requests per minute refilled at one per second, with the `X-RateLimit-*` headers;
- deterministic data that changes with time the way real data does: post metrics grow for a week after publishing, messages get replies and cases get updated over the following days;
- control endpoints for tests: queue error responses (`/_mock/faults`) and read the request log (`/_mock/requests`).

Where the docs are ambiguous or contradict themselves, the choices are listed in [Notes on the API documentation](docs/integrations/sources/sprout-social.md#notes-on-the-api-documentation) and in [`docs/architecture.md`](docs/architecture.md#the-mock-server).

To run it:

```bash
docker build -t sprout-mock mock_server
docker run --rm -p 8080:8080 sprout-mock
# API token: mock-api-token, OAuth client: mock-client-id / mock-client-secret, customer 1234567
```

and point the connector at it with the hidden `api_url` and `token_url` config fields, as in CI.

## Local development

The connector runs on the `airbyte/source-declarative-manifest` image, so you only need Docker. See [Local development](source-sprout-social/README.md#local-development) to run `spec`, `check`, `discover` and `read` against the mock.

To run the tests:

```bash
# Connector unit tests (they start the mock in-process)
cd source-sprout-social/unit_tests
poetry install --no-root
poetry run pytest

# Mock server tests
cd mock_server
python3 -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest
```

## Continuous integration

Changes go through pull requests into `dev`, and `dev` is released to `main`. Every pull request runs:

| Check | What it checks |
| :---- | :------------- |
| Branch policy, Version check | `main` only accepts `dev`; connector changes bump the version and add a changelog row |
| Unit tests | `pytest` on Python 3.11, 3.12 and 3.13, with the connector reading from the mock |
| Mock server tests | The mock's own tests, and that its image builds and becomes healthy |
| Spec, discover and metadata checks | `spec` and `discover` in the real base image; `metadata.yaml`, `manifest.yaml` and the changelog agree on versions |
| Check and read against the mock API | `check` with OAuth, an API token and an invalid token, and a `read` of every stream, in the real base image against the mock container |
| E2E (Airbyte) | Installs Airbyte on the runner, registers the image built from the pull request, and runs `check`, `discover` and two syncs against the mock |
| Secret scan | [gitleaks](https://github.com/gitleaks/gitleaks) over the full history |

Merging a new version into `main` publishes the image and a GitHub release. See [CONTRIBUTING.md](CONTRIBUTING.md) for the branch model, the versioning rules and the release process.

## License

[Elastic License 2.0 (ELv2)](LICENSE), the license Airbyte uses for its connectors.
