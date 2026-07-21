FROM node:24-bookworm-slim AS opencode
ARG OPENCODE_VERSION=1.18.3
RUN npm install -g "opencode-ai@${OPENCODE_VERSION}"

FROM docker:27-cli AS dockercli

FROM python:3.12-slim-bookworm
ARG PIER_VERSION=0.3.0
ARG HARBOR_VERSION=0.19.0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HARBOR_TELEMETRY=off \
    PATH="/root/.local/bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git jq openssh-client tini \
    && rm -rf /var/lib/apt/lists/*

COPY --from=opencode /usr/local/bin/node /usr/local/bin/node
COPY --from=opencode /usr/local/bin/opencode /usr/local/bin/opencode
COPY --from=opencode /usr/local/lib/node_modules /usr/local/lib/node_modules
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins

WORKDIR /app
COPY backend /app/backend
RUN pip install "/app/backend[test]" \
    && pip install "datacurve-pier==${PIER_VERSION}" "harbor==${HARBOR_VERSION}" "uv==0.9.27"

COPY config /app/config
WORKDIR /app/backend

EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
