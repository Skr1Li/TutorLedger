# Журнал уроків: образ для docker-compose.yml (вебсервер і планувальник з одного образу).
FROM python:3.13-slim-trixie AS build
RUN pip install --no-cache-dir uv==0.13.10
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# спершу лише залежності — цей шар кешується, поки не змінився uv.lock
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY tutorledger ./tutorledger
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13-slim-trixie
RUN groupadd -g 1000 app && useradd -u 1000 -g app -M -d /app -s /usr/sbin/nologin app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
WORKDIR /app
# uid 1000 — щоб тека ./data на сервері належала звичайному користувачу, а не root
USER app
# 127.0.0.1: журнал бачить лише Tailscale у тому ж мережевому просторі, порт назовні не відкритий
CMD ["tutorledger", "serve", "--host", "127.0.0.1", "--port", "8000"]
