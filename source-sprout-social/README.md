# Sprout Social source connector

This directory contains the manifest-only connector for `source-sprout-social`.
It reads customer metadata, profile and post analytics, Smart Inbox messages,
Listening topics and cases from the [Sprout Social API](https://api.sproutsocial.com/docs/).

For information about how to configure and use this connector within Airbyte, see
[the connector's full documentation](https://docs.airbyte.com/integrations/sources/sprout-social).

## Files

| File | Purpose |
| :--- | :--- |
| `manifest.yaml` | Declarative (low-code) definition: spec, auth, streams, partitions, windows, paging, schemas, error handling, rate limiting |
| `components.py` | `SproutRecordExtractor` (accepts the `data` envelope and bare arrays) and `FlattenListeningMetadata` |
| `metadata.yaml` | Airbyte registry metadata |
| `unit_tests/` | Unit tests: the connector reads from the mock server in [`../mock_server`](../mock_server) |
| `integration_tests/` | Catalog, state and config fixtures used by the acceptance tests |

## Local development

The connector runs on the `airbyte/source-declarative-manifest` base image, so no build step is needed to try it.
Without a Sprout account, run it against the mock server:

```bash
docker network create sprout
docker build -t sprout-mock ../mock_server
docker run -d --rm --name sprout-mock --network sprout sprout-mock

mkdir -p secrets
cat > secrets/config.json <<'JSON'
{
  "customer_id": 1234567,
  "credentials": {"auth_type": "oauth2", "client_id": "mock-client-id", "client_secret": "mock-client-secret"},
  "start_date": "2026-11-01",
  "api_url": "http://sprout-mock:8080",
  "token_url": "http://sprout-mock:8080/oauth2/84e39c75-d770-45d9-90a9-7b79e3037d2c/v1/token"
}
JSON

export DOCKER_NETWORK=sprout
../.github/scripts/run_connector.sh spec
../.github/scripts/run_connector.sh check --config /secrets/config.json
../.github/scripts/run_connector.sh discover --config /secrets/config.json
../.github/scripts/run_connector.sh read --config /secrets/config.json --catalog /integration_tests/configured_catalog.json
```

With a real account, leave out `api_url` and `token_url` and use your own customer ID and credentials
(see `integration_tests/sample_config.json`). `secrets/` is git-ignored.

### Unit tests

```bash
cd unit_tests
poetry install --no-root
poetry run pytest
```

### Building and testing inside the Airbyte repository

Once this folder lives at `airbyte-integrations/connectors/source-sprout-social`:

```bash
airbyte-cdk image build        # builds airbyte/source-sprout-social:dev
airbyte-cdk connector test     # runs the standard connector tests
```

See the [Connector Builder guide](https://docs.airbyte.com/platform/connector-development/connector-builder-ui/overview)
and the [contribution guide](https://docs.airbyte.com/platform/connector-development/submit-new-connector).
