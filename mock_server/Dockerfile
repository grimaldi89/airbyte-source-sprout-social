# Mock of the Sprout Social API, used by the connector's tests and E2E.
# Build and run from this folder:
#
#   docker build -t sprout-mock:dev .
#   docker run --rm -p 8080:8080 sprout-mock:dev
#
# Options are SPROUT_MOCK_* environment variables (see sprout_mock/__main__.py),
# e.g. -e SPROUT_MOCK_RATE_LIMIT=0 -e SPROUT_MOCK_NOW=2026-12-06T12:00:00Z.

FROM python:3.12-slim

# zoneinfo needs the tz database for request timezones (America/Chicago...).
RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 mock

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SPROUT_MOCK_HOST=0.0.0.0 \
    SPROUT_MOCK_PORT=8080

WORKDIR /app
COPY sprout_mock ./sprout_mock

USER mock
EXPOSE 8080
HEALTHCHECK --interval=5s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"SPROUT_MOCK_PORT\"]}/_mock/health', timeout=2)"]

LABEL org.opencontainers.image.title="sprout-mock" \
      org.opencontainers.image.description="Mock of the Sprout Social API, built from its public docs" \
      org.opencontainers.image.licenses="Elastic-2.0"

ENTRYPOINT ["python", "-m", "sprout_mock"]
