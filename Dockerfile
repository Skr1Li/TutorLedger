# Журнал уроків: образ для docker-compose.yml (вебсервер і планувальник з одного образу).
# Сервер працює з повільної флешки, тому образ мінімальний: один етап, без uv і без кешу pip.
# База та сама, що в іншого бота на сервері, — спільні шари не завантажуються вдруге.
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore DATA_DIR=/data
RUN groupadd -g 1000 app && useradd -u 1000 -g app -M -d /app -s /usr/sbin/nologin app \
 && printf '#!/bin/sh\nexec python -m tutorledger.cli "$@"\n' > /usr/local/bin/tutorledger \
 && chmod 755 /usr/local/bin/tutorledger
WORKDIR /app
# requirements.lock = uv.lock без dev-залежностей, з хешами (uv export, див. CLAUDE.md)
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock
COPY tutorledger ./tutorledger
RUN python -m compileall -q tutorledger
# uid 1000 — щоб тека ./data на сервері належала звичайному користувачу, а не root
USER app
# 127.0.0.1: журнал бачить лише Tailscale у тому ж мережевому просторі, порт назовні не відкритий
CMD ["tutorledger", "serve", "--host", "127.0.0.1", "--port", "8000"]
