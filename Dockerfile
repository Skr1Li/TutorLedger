# «Журнал уроків»: image for docker-compose.yml (the web server and the scheduler share one image).
# The image is minimal: one stage, no uv and no pip cache (the server pulls it over a home uplink).
# Built by GitHub Actions (.github/workflows/image.yml); the server only pulls it.
# The base is pinned by digest (python:3.13-slim as of 2026-11-28, already on the server), so CI builds reuse the
# server's base layers and an upstream update never makes the server download ~120 MB by surprise.
# To update: docker buildx imagetools inspect python:3.13-slim → put the new index digest here.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore DATA_DIR=/data
RUN groupadd -g 1000 app && useradd -u 1000 -g app -M -d /app -s /usr/sbin/nologin app \
 && printf '#!/bin/sh\nexec python -m tutorledger.cli "$@"\n' > /usr/local/bin/tutorledger \
 && chmod 755 /usr/local/bin/tutorledger
WORKDIR /app
# requirements.lock = uv.lock without dev dependencies, with hashes (uv export, see CLAUDE.md)
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock
COPY tutorledger ./tutorledger
RUN python -m compileall -q tutorledger
# uid 1000 — so the ./data folder on the server belongs to a normal user, not root
USER app
# 127.0.0.1 unless told otherwise; docker-compose.yml says 0.0.0.0, because Tailscale is a container of its own there
CMD ["tutorledger", "serve", "--host", "127.0.0.1", "--port", "8000"]
