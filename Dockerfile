# ПАРТС (samaraparts.com): сайт и Telegram-бот.
#   docker-compose (--profile prod): база и Redis — отдельные сервисы, бот — отдельный сервис (RUN_BOT=0 у web).
#   Хостинг ботов (bothost.ru): DATABASE_URL не задан → PostgreSQL, Redis, сайт и бот в одном контейнере,
#   данные в $DATA_DIR (/app/data сохраняется между пересборками). См. deploy/entrypoint.sh.

# Этап css: Tailwind собирает стили из шаблонов заранее — в браузер уходит готовый CSS (~50 КБ)
# вместо Tailwind-скрипта (~400 КБ), и политике безопасности страниц не нужен 'unsafe-eval'
FROM node:22-slim AS css
WORKDIR /src
RUN npm install --no-audit --no-fund tailwindcss@3.4.17
COPY tailwind.config.js ./
COPY deploy/tailwind.input.css deploy/
COPY app app
RUN npx tailwindcss -c tailwind.config.js -i deploy/tailwind.input.css -o app/static/build/app.css --minify

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql redis-server procps tzdata \
    && rm -rf /var/lib/apt/lists/*

# playwright образу не нужен: цены Мобы загружаются без браузера (run_parser.py)
COPY requirements.txt .
RUN grep -v '^playwright\|^pyee' requirements.txt > /tmp/req.txt && pip install -r /tmp/req.txt

COPY . .
# Вне /app: хостинг монтирует в /app файлы репозитория поверх образа — entrypoint копирует CSS на место при запуске
COPY --from=css /src/app/static/build/app.css /opt/build/app.css
RUN useradd --create-home --uid 1000 app \
    && mkdir -p media var data && chown -R app:app media var data \
    && sed -i 's/\r$//' deploy/entrypoint.sh deploy/backup_database.sh \
    && chmod 755 deploy deploy/entrypoint.sh && chmod 644 deploy/backup_database.sh

EXPOSE 8000 8888
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["web"]
