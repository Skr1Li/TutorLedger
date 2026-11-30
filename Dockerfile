# «Журнал уроків»: image for docker-compose.yml (the web server and the scheduler share one image).
# The server runs from a slow flash drive, so the image is minimal: one stage, no uv and no pip cache.
# python:3.13-slim is a common base, so its layers are often already present on the host.
FROM python:3.13-slim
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
# 127.0.0.1: only Tailscale in the same network namespace sees the app; no port is exposed
CMD ["tutorledger", "serve", "--host", "127.0.0.1", "--port", "8000"]
