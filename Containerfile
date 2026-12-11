# LayerSmith application image.
#
# This builds LayerSmith itself, not the images its users create. Those are
# built by the configured build backend (docs/deployment.md), which is a
# container runtime on the host, reached through a mounted socket or a
# separate build host. This image therefore needs no privileges of its own.
#
# Build:   podman build -t layersmith:local -f Containerfile .
#          docker build  -t layersmith:local -f Containerfile .
# Publish: see .github/workflows/container.yml
#
# Reproducible: every base image is pinned by digest (multi-arch index) and
# the Python dependencies by version and hash (backend/requirements.lock).
# To update, resolve the tag again and replace the digest, e.g.
#   docker buildx imagetools inspect docker.io/library/python:3.14-slim
# and regenerate the lock with
#   uv pip compile backend/pyproject.toml --generate-hashes --universal \
#     --python-version 3.14 --no-header -o backend/requirements.lock

# --------------------------------------------------------------- web UI
FROM docker.io/library/node:24-alpine@sha256:0b019592717d952c939500c73f855a8441f7b6d0b9ad4b4cdcaf086c7de477c4 AS ui

WORKDIR /ui
# Dependencies first, so a source-only change reuses the install layer.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


# ------------------------------------------------------- docker client
# The client used when LayerSmith talks to a mounted runtime socket. Copied
# from the official image rather than curled from a release URL at build
# time, so its content is pinned through the base image instead of being
# fetched unverified.
FROM docker.io/library/docker:29-cli@sha256:eade43d42d61395f3378ab33afb671f8f31cdc1429a525341911346348173c35 AS cli

# buildx from its own official image: it is released more often than the
# client, and 0.39 is newer than the one docker:29-cli carries.
FROM docker.io/docker/buildx-bin:0.39.1@sha256:65035f720fc63f266620394a62edcde2318b3611ceb50b77af984578d011a0d6 AS buildx


# ------------------------------------------------------------- runtime
FROM docker.io/library/python:3.14-slim@sha256:38252129834048ebaf378a26f982717f92dc6328708291e8638eb3d9c5940e58 AS runtime

# Stamped by the release build (see container.yml). The defaults mark a local
# build as a development build instead of letting it claim to be a release.
ARG VERSION=0.0.0-dev
ARG REVISION=unknown
ARG SOURCE_URL=https://github.com/r0lfi/layersmith

LABEL org.opencontainers.image.title="LayerSmith" \
      org.opencontainers.image.description="Build container images with purpose." \
      org.opencontainers.image.source="${SOURCE_URL}" \
      org.opencontainers.image.url="${SOURCE_URL}" \
      org.opencontainers.image.documentation="${SOURCE_URL}/blob/main/README.md" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.vendor="xnett.org"

# The image carries a Docker client, not a Podman one: it drives a Docker
# socket and equally a rootless Podman socket, which speaks the same API.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LAYERSMITH_DATA_DIR=/data \
    LAYERSMITH_STATIC_DIR=/app/static \
    LAYERSMITH_BUILD_BACKEND=docker \
    LAYERSMITH_VERSION=${VERSION} \
    LAYERSMITH_REVISION=${REVISION}

COPY --from=cli /usr/local/bin/docker /usr/local/bin/docker
# buildx is what makes `docker build` use BuildKit. Without it Docker falls
# back to the legacy builder, which rejects the `COPY --chmod` that every
# generated Containerfile uses.
COPY --from=buildx /buildx /usr/local/libexec/docker/cli-plugins/docker-buildx

# Debian fixes reach the archive before the python base image is rebuilt;
# take them now, so a release does not ship a known, already fixed issue.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Runtime dependencies only: no compiler or build tooling is kept here.
# The locked dependencies first (hash-checked, in their own layer), then the
# app itself without dependencies, so nothing unlocked can slip in.
COPY backend/requirements.lock ./requirements.lock
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY backend/pyproject.toml ./pyproject.toml
COPY backend/layersmith ./layersmith
# pip goes once the app is installed: the server never installs anything at
# runtime, and pip's own vendored packages (an old setuptools) would ship
# findings that nothing here uses.
RUN pip install --no-cache-dir --no-deps . \
    && pip uninstall -y pip \
    && find /usr/local -name '__pycache__' -type d -prune -exec rm -rf {} +

COPY --from=ui /ui/dist ./static

# Runs unprivileged. /data is a volume, so it must be writable by this user:
# a bind mount from the host needs to be owned by uid 10001, or use --user.
RUN useradd --create-home --uid 10001 layersmith \
    && mkdir -p /data \
    && chown -R layersmith:layersmith /data /app
USER layersmith

EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/api/health',timeout=4).status==200 else 1)"

CMD ["uvicorn", "layersmith.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]
