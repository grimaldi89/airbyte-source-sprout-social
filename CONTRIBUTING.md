# Contributing

## Branches

```mermaid
gitGraph
  commit id: "v0.1.0"
  branch dev
  checkout dev
  branch feature/new-metric
  checkout feature/new-metric
  commit id: "add metric"
  checkout dev
  merge feature/new-metric id: "PR #1 (squash)"
  branch fix/timeout
  checkout fix/timeout
  commit id: "fix"
  checkout dev
  merge fix/timeout id: "PR #2 (squash)"
  checkout main
  merge dev id: "PR #3: release v0.2.0" tag: "v0.2.0"
```

| Branch | What goes there | How |
| :----- | :-------------- | :-- |
| `main` | Released code. Every version bump that reaches `main` is published. | Pull request **from `dev` only**, merge commit. No direct pushes. |
| `dev` | Integration branch for the next release. | Pull request from a `feature/*`, `fix/*` or `docs/*` branch, squash or merge. No direct pushes. The branch must be up to date with `dev`: if `dev` moved, click **Update branch** and the checks run again. |
| `feature/*`, `fix/*`, `docs/*` | One change each. | Branch off `dev`, open a pull request into `dev`. |

To work on a change:

```bash
git switch dev && git pull
git switch -c feature/my-change
# ... commit ...
git push -u origin feature/my-change
# open a pull request into dev
```

When `dev` is ready to release, open a pull request from `dev` into `main`.

## Changing the mock server

The mock in [`mock_server/`](mock_server/) is test infrastructure: changing it doesn't change the connector, so it needs no version bump. Keep it faithful to the [Sprout API docs](https://api.sproutsocial.com/docs/): when the docs are ambiguous, pick a reading, document it in [`docs/architecture.md`](docs/architecture.md#the-mock-server), and make the connector accept every reasonable reading.

## Checks on every pull request

Every pull request runs these checks, and they must pass before merging. They run on pull requests only, not again after merging: because pull requests into `dev` must be up to date, the tested code is exactly what lands. On `main`, the Release workflow runs them before publishing.

| Check | What it does |
| :---- | :----------- |
| Branch policy (protected) | Pull requests into `main` must come from `dev`. A commit status set by [`branch-policy.yml`](.github/workflows/branch-policy.yml), which runs on `workflow_run` from the default branch's copy of the file, so a pull request can't edit it away. Forks can't set the status either: their token is read-only. |
| Version check | Applies the versioning rules below. |
| Unit tests (Python 3.11, 3.12, 3.13) | `pytest`, with the connector reading from the mock server started in-process. |
| Mock server tests | The mock's own tests, and that its Docker image builds and becomes healthy. |
| Spec, discover and metadata checks | Runs `spec` and `discover` in the declarative manifest base image, and checks that `metadata.yaml`, `manifest.yaml` and the changelog agree. |
| Check and read against the mock API | Runs the mock container, then `check` with OAuth, an API token and an invalid token, and a `read` of every stream, in the declarative manifest base image. |
| Secret scan | gitleaks over the full history. |
| E2E (Airbyte) | Installs Airbyte on the runner with `abctl`, runs the mock container on the cluster's Docker network, registers the image built from the pull request as a custom connector, and runs `check`, `discover` and two syncs, checking that every stream returns records, that the second sync is incremental, and that the connector used OAuth and kept within the rate limit. Takes about 15 minutes. |

No check needs a secret: everything runs against the mock, so pull requests from forks run every check too.

The rules are stored in [`.github/rulesets/`](.github/rulesets/) and must be imported in the repository settings to be enforced. See [Setting up the repository](#setting-up-the-repository).

## Versioning

The connector version is `dockerImageTag` in [`metadata.yaml`](source-sprout-social/metadata.yaml). It follows [semantic versioning](https://semver.org) the way Airbyte applies it to connectors: the version describes what changes **for the user of the connector**.

| Bump | When | Examples |
| :--- | :--- | :------- |
| **MAJOR** `x.0.0` | A change that makes users act: reset data, edit their config, or update downstream queries. | Removing or renaming a stream or field; changing a primary key, cursor or field type; removing a config option or making an optional one required. |
| **MINOR** `0.x.0` | New behavior that existing syncs keep working with. | A new stream, field, metric or optional config option. |
| **PATCH** `0.0.x` | Fixes and internal changes without new behavior. | A bug fix, a better error message, a retry or rate-limit tweak, a CDK or base image upgrade. |
| **None** | The image doesn't change. | Docs, tests, CI, README. |

Rules the **Version check** enforces:

1. Any change to `manifest.yaml`, `components.py` or `metadata.yaml` requires a version bump.
2. The version never goes down, and a released version (git tag `v<version>`) is never reused.
3. The newest row of the changelog in [`docs/integrations/sources/sprout-social.md`](docs/integrations/sources/sprout-social.md#changelog) is the current version.

Choosing between MAJOR, MINOR and PATCH is up to the author and the reviewer. For a MAJOR version, also add a `releases.breakingChanges` entry to `metadata.yaml` with a message and an upgrade deadline, as Airbyte requires, and explain the migration in the docs.

Several pull requests into `dev` may each bump the version. The version that reaches `main` is the one released.

## Releases

Merging into `main` runs the [Release workflow](.github/workflows/release.yml). It first runs the CI and E2E workflows on `main`, and stops if any of them fails. Then, if the version in `metadata.yaml` has no `v<version>` tag yet, it:

1. builds the image for linux/amd64 and linux/arm64 and smoke-tests it with `spec`,
2. pushes `ghcr.io/grimaldi89/source-sprout-social:<version>` and `:latest`,
3. creates the `v<version>` tag and a GitHub release with the changelog entry.

Published image tags are never overwritten. If the image tag already exists, only the git tag and release are created.

## Upgrading the CDK

Change these together; the checks fail if they drift:

- `connectorBuildOptions.baseImage` in `metadata.yaml`
- `version` in `manifest.yaml`
- `SDM_IMAGE` in [`.github/workflows/ci.yml`](.github/workflows/ci.yml) and `BASE_IMAGE` in [`.github/workflows/e2e.yml`](.github/workflows/e2e.yml)
- `airbyte-cdk` in [`unit_tests/pyproject.toml`](source-sprout-social/unit_tests/pyproject.toml), pinned to the same version

A CDK upgrade is a PATCH bump unless it changes the connector's behavior. Then run `poetry lock` in `unit_tests/`; Dependabot leaves it alone so the tests always run on the CDK the connector ships with.

## Dependency updates

[Dependabot](.github/dependabot.yml) opens grouped pull requests into `dev` every Monday for the GitHub Actions used by the workflows, the unit test dependencies and the mock server's base image. They go through the same checks as any other pull request and don't need a version bump. Security alerts and security update pull requests are also enabled.

Some alerts can't be fixed in this repository: `airbyte-cdk` pins some of its dependencies to exact versions (for example `nltk==3.9.4` and `wcmatch==10.0` in 7.49.0), and the connector has to use the same CDK as its base image. Dependabot can't update those, and each attempt fails. When the vulnerable code isn't used by the connector, which only calls the Sprout Social HTTP API and parses JSON, dismiss the alert as **tolerable risk** with a comment naming the CDK version that pins it. On every CDK upgrade, review the dismissed alerts (Security → Dependabot → Closed) and reopen any the new CDK lets you fix.

## Running the checks locally

```bash
# Unit tests
cd source-sprout-social/unit_tests && poetry install --no-root && poetry run pytest

# Mock server tests
cd mock_server && python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest

# Versioning rules against dev
python3 .github/scripts/check_version.py origin/dev

# spec / discover / check / read in the base image, against the mock (from source-sprout-social/)
../.github/scripts/run_connector.sh spec
# see source-sprout-social/README.md for check and read against the mock container
```

## Setting up the repository

These settings live on GitHub and need a repository admin:

1. **Rulesets:** Settings → Rules → Rulesets → New ruleset → **Import a ruleset**, once with [`.github/rulesets/main.json`](.github/rulesets/main.json) and once with [`.github/rulesets/dev.json`](.github/rulesets/dev.json).
2. **Default branch:** Settings → General → Default branch → `dev`, so new pull requests target `dev`.
3. **Package access:** after the first release creates the package, in the `source-sprout-social` package settings, under Manage Actions access, give this repository the **Write** role so the Release workflow can push images.
