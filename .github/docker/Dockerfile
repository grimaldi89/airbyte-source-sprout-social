# Builds the connector image the same way airbyte-cdk does for manifest-only
# connectors: the declarative manifest base image plus manifest.yaml and
# components.py. Build it from the connector folder:
#
#   docker build -f .github/docker/Dockerfile \
#     --build-arg BASE_IMAGE=docker.io/airbyte/source-declarative-manifest:7.49.0 \
#     --build-arg CONNECTOR_VERSION=0.0.1 \
#     -t source-sprout-social:dev source-sprout-social

ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG CONNECTOR_VERSION=dev
ARG SOURCE_REPOSITORY=https://github.com/grimaldi89/airbyte-source-sprout-social

WORKDIR /airbyte/integration_code
COPY --chown=airbyte:airbyte metadata.yaml manifest.yaml components.py ./
COPY --chown=airbyte:airbyte manifest.yaml components.py ./source_declarative_manifest/

LABEL io.airbyte.name="airbyte/source-sprout-social" \
      io.airbyte.version="${CONNECTOR_VERSION}" \
      org.opencontainers.image.source="${SOURCE_REPOSITORY}" \
      org.opencontainers.image.version="${CONNECTOR_VERSION}" \
      org.opencontainers.image.licenses="Elastic-2.0" \
      org.opencontainers.image.description="Airbyte source connector for the Sprout Social API"

USER airbyte
