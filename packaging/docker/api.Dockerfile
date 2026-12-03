# Ymer API, AI worker and Factory worker (one image, different commands).
# Build from the repository root: docker build -f packaging/docker/api.Dockerfile .
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/backend/.venv/bin:$PATH"

# git: Factory delivery pushes releases to GitHub/GitLab over HTTPS.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --create-home --home-dir /home/ymer --uid 10001 ymer \
 && install -d -o ymer -g ymer /tmp/ymer-metrics

WORKDIR /app
# The Modal sandbox builds its images from infra/factory, found relative to the source.
COPY infra/factory infra/factory
COPY backend/pyproject.toml backend/uv.lock backend/build-requirements.txt backend/MANIFEST.in backend/
COPY backend/ymer backend/ymer
# Preserve the editable layout used by Modal's relative Dockerfile path.
# Runtime graph is locked, with separate hash-checked PEP 517 build tooling.
RUN cd backend \
 && uv lock --check \
 && uv sync --locked --no-dev --python 3.12 --extra server --extra modal --require-build-hashes \
 && uv pip check \
 && .venv/bin/python -c 'from ymer.factory.sandbox.modal import DEFAULT_DOCKERFILES; assert DEFAULT_DOCKERFILES.is_dir()'
COPY backend/alembic.ini backend/wsgi.py backend/gunicorn.conf.py backend/
COPY backend/migrations backend/migrations
COPY VERSION ./

USER ymer
WORKDIR /app/backend
# Gunicorn's workers share their request metrics through this directory (/metrics).
ENV PROMETHEUS_MULTIPROC_DIR=/tmp/ymer-metrics
EXPOSE 5000
CMD ["gunicorn", "--config", "gunicorn.conf.py", "wsgi:app"]

LABEL org.opencontainers.image.source="https://github.com/MKlolbullen/Ymer" \
      org.opencontainers.image.title="Ymer API and workers"
