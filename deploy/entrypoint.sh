#!/bin/sh
# Запуск ПАРТС (samaraparts.com) в контейнере.
#
#   web (по умолчанию) — сайт; если DATABASE_URL не задан, в этом же контейнере поднимаются PostgreSQL и Redis
#                        с данными в $DATA_DIR (режим «всё в одном» для хостинга ботов вроде bothost.ru),
#                        а при заданном токене бота — и Telegram-бот (RUN_BOT=0 — не запускать).
#   любая другая команда — выполняется как есть (docker-compose: сервис bot → python -m app.bot).
set -e

DATA_DIR="${DATA_DIR:-/app/data}"
export DATA_DIR
export COMPETITIVE_PRICING_ENABLED="${COMPETITIVE_PRICING_ENABLED:-true}"

# bothost хранит токен бота в BOT_TOKEN, порт веб-приложения — в PORT
export TELEGRAM_BOT_TOKEN="${TELEGRAM_BOT_TOKEN:-$BOT_TOKEN}"
PORT="${PORT:-8000}"

if [ "$1" != "web" ]; then
    exec "$@"
fi

as_app() { setpriv --reuid=app --regid=app --init-groups -- "$@"; }

# BotHost can retain restrictive permissions on mounted repository files.
# Only normalize source code, never .env or the data/var/media directories.
if [ "$(id -u)" = "0" ]; then
    chmod 755 /app
    for code_dir in /app/app /app/alembic /app/scripts /app/deploy; do
        find "$code_dir" -type d -exec chmod 755 {} +
        find "$code_dir" -type f -exec chmod 644 {} +
    done
    find /app -maxdepth 1 -type f \( -name '*.py' -o -name 'alembic.ini' -o -name 'categories.json' \) -exec chmod 644 {} +
    chmod 755 /app/deploy/entrypoint.sh
fi

# Собранный CSS из образа (Dockerfile, этап css) — на место в static (до запуска сайта: он проверяет файл при старте)
if [ -s /opt/build/app.css ]; then
    mkdir -p /app/app/static/build && cp /opt/build/app.css /app/app/static/build/app.css
fi

if [ "$(id -u)" = "0" ]; then
    mkdir -p "$DATA_DIR" /app/var
    chown app:app "$DATA_DIR" /app/var /app/media 2>/dev/null || true
    # Хостинг сохраняет между пересборками только $DATA_DIR: туда var/ (снимок цен Мобы, состояние обмена с 1С)
    # и media/ (фото товаров, в т.ч. загруженные в админке); новые фото из репозитория докладываются
    for d in var media; do
        mkdir -p "$DATA_DIR/$d"
        if [ ! -L "/app/$d" ]; then
            cp -rn "/app/$d/." "$DATA_DIR/$d/" 2>/dev/null || true
            rm -rf "/app/$d" && ln -s "$DATA_DIR/$d" "/app/$d"
        fi
        chown -R app:app "$DATA_DIR/$d"
    done
fi

# SECRET_KEY: если не задан — создаём один раз и храним в $DATA_DIR (сессии переживают перезапуск)
if [ -z "$SECRET_KEY" ]; then
    if [ ! -s "$DATA_DIR/secret_key" ]; then
        python -c "import secrets; print(secrets.token_urlsafe(48))" > "$DATA_DIR/secret_key"
        chmod 600 "$DATA_DIR/secret_key"; chown app:app "$DATA_DIR/secret_key" 2>/dev/null || true
    fi
    SECRET_KEY="$(cat "$DATA_DIR/secret_key")"
    export SECRET_KEY
fi

case "$SITE_URL" in https://*) export HTTPS_ONLY="${HTTPS_ONLY:-true}" ;; esac

PGBIN=""
BG_PIDS=""
WEB_PID=""
shutdown() {
    result=${1:-0}
    trap - EXIT TERM INT
    echo "Остановка…"
    if [ -n "$WEB_PID" ]; then kill -TERM "$WEB_PID" 2>/dev/null || true; fi
    if [ -n "$BG_PIDS" ]; then kill -TERM $BG_PIDS 2>/dev/null || true; fi
    pkill -TERM -f "python -m app.bot" 2>/dev/null || true
    if [ -n "$WEB_PID" ]; then wait "$WEB_PID" 2>/dev/null || true; fi
    if [ -n "$PGBIN" ] && [ "$(cat "$DATA_DIR/pg.owner" 2>/dev/null)" = "$HOSTNAME" ]; then
        as_app "$PGBIN/pg_ctl" -D "$PGDATA" -m fast -w stop >/dev/null 2>&1 || true
        as_app redis-cli -h 127.0.0.1 shutdown >/dev/null 2>&1 || true
    fi
    exit "$result"
}
# Startup failures must also release the database owned by this container.
trap 'shutdown "$?"' EXIT
trap 'shutdown 0' TERM INT
if [ -z "$DATABASE_URL" ]; then
    # ── Встроенные PostgreSQL и Redis (данные в $DATA_DIR, наружу не слушают) ──
    PGBIN="$(ls -d /usr/lib/postgresql/*/bin | sort -V | tail -1)"
    PGDATA="$DATA_DIR/pg"
    if [ ! -s "$PGDATA/PG_VERSION" ]; then
        echo "Создаём базу PostgreSQL в $PGDATA"
        mkdir -p "$PGDATA" && chown app:app "$PGDATA" && chmod 700 "$PGDATA"
        as_app "$PGBIN/initdb" -D "$PGDATA" -U partsbot --auth=trust --encoding=UTF8 --locale=C.UTF-8 >/dev/null
        cat >> "$PGDATA/postgresql.conf" <<'EOF'
listen_addresses = '127.0.0.1'
unix_socket_directories = '/tmp'
shared_buffers = 32MB
work_mem = 4MB
max_connections = 30
EOF
    fi
    # При перезапуске хостинг ненадолго держит старый и новый контейнеры с общим $DATA_DIR: ждём, пока старый
    # выключит базу (он удаляет postmaster.pid), и только потом считаем pid-файл брошенным после сбоя
    # Never remove postmaster.pid automatically. A container overlap can leave
    # PostgreSQL running in another PID namespace against the same data files.
    # When the lock remains after the grace period, fail closed and investigate.
    i=0; while [ -f "$PGDATA/postmaster.pid" ] && [ "$i" -lt 60 ]; do sleep 1; i=$((i+1)); done
    if [ -f "$PGDATA/postmaster.pid" ]; then
        echo 'ERROR: PostgreSQL data directory is still locked; refusing a second server' >&2
        exit 1
    fi
    as_app "$PGBIN/pg_ctl" -D "$PGDATA" -l "$DATA_DIR/postgres.log" -w start >/dev/null
    # Базу при остановке выключает только тот контейнер, который запустил её последним
    echo "$HOSTNAME" > "$DATA_DIR/pg.owner"
    as_app "$PGBIN/psql" -h 127.0.0.1 -U partsbot -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='partsbot'" | grep -q 1 \
        || as_app "$PGBIN/createdb" -h 127.0.0.1 -U partsbot partsbot

    mkdir -p "$DATA_DIR/redis" && chown app:app "$DATA_DIR/redis"
    as_app redis-server --bind 127.0.0.1 --port 6379 --dir "$DATA_DIR/redis" --appendonly yes \
        --maxmemory 48mb --maxmemory-policy noeviction --daemonize yes --logfile "$DATA_DIR/redis.log"

    export DATABASE_URL="postgresql://partsbot@127.0.0.1:5432/partsbot"
    export REDIS_URL="redis://127.0.0.1:6379/0"

    # Перенос базы: положите pg_dump -Fc в $DATA_DIR/restore.dump — при запуске база заменится им
    # (текущая сначала сохраняется в backups/), файл переименовывается, чтобы не восстанавливаться повторно
    # Копию из Telegram (partsbot_….sql.gz) кладут как restore.sql.gz — восстанавливается так же
    if [ -s "$DATA_DIR/restore.sql.gz" ]; then
        echo "Восстанавливаем базу из $DATA_DIR/restore.sql.gz"
        gzip -t "$DATA_DIR/restore.sql.gz" || { echo 'Повреждённый архив восстановления'; exit 1; }
        mkdir -p "$DATA_DIR/backups" && chown app:app "$DATA_DIR/backups" "$DATA_DIR/restore.sql.gz"
        as_app sh /app/deploy/backup_database.sh "$DATA_DIR/backups/before-restore_$(date +%F_%H%M).sql.gz" "$PGBIN/pg_dump"
        as_app "$PGBIN/dropdb" -h 127.0.0.1 -U partsbot partsbot
        as_app "$PGBIN/createdb" -h 127.0.0.1 -U partsbot partsbot
        gunzip -c "$DATA_DIR/restore.sql.gz" | as_app "$PGBIN/psql" -v ON_ERROR_STOP=1 -q -h 127.0.0.1 -U partsbot -d partsbot >/dev/null || { echo 'Ошибка восстановления SQL'; exit 1; }
        mv "$DATA_DIR/restore.sql.gz" "$DATA_DIR/restore.sql.gz.done_$(date +%F_%H%M)"
        redis-cli -h 127.0.0.1 flushall >/dev/null
    fi
    if [ -s "$DATA_DIR/restore.dump" ]; then
        echo "Восстанавливаем базу из $DATA_DIR/restore.dump"
        "$PGBIN/pg_restore" -l "$DATA_DIR/restore.dump" >/dev/null || { echo 'Повреждённый дамп восстановления'; exit 1; }
        mkdir -p "$DATA_DIR/backups" && chown app:app "$DATA_DIR/backups" "$DATA_DIR/restore.dump"
        as_app sh /app/deploy/backup_database.sh "$DATA_DIR/backups/before-restore_$(date +%F_%H%M).sql.gz" "$PGBIN/pg_dump"
        as_app "$PGBIN/dropdb" -h 127.0.0.1 -U partsbot partsbot
        as_app "$PGBIN/createdb" -h 127.0.0.1 -U partsbot partsbot
        as_app "$PGBIN/pg_restore" -h 127.0.0.1 -U partsbot -d partsbot --no-owner --no-acl --exit-on-error "$DATA_DIR/restore.dump" || { echo 'Ошибка восстановления дампа'; exit 1; }
        mv "$DATA_DIR/restore.dump" "$DATA_DIR/restore.dump.done_$(date +%F_%H%M)"
        redis-cli -h 127.0.0.1 flushall >/dev/null  # корзины и одноразовые токены относились к старой базе
    fi

    # Пустая база — загружаем каталог (товары, цены, разделы, города; без покупателей и заказов)
    if ! as_app "$PGBIN/psql" -h 127.0.0.1 -U partsbot -d partsbot -tAc "SELECT to_regclass('public.alembic_version')" | grep -q alembic; then
        echo "Загружаем каталог из deploy/seed/catalog.sql.gz"
        gunzip -c /app/deploy/seed/catalog.sql.gz | as_app "$PGBIN/psql" -q -h 127.0.0.1 -U partsbot -d partsbot -v ON_ERROR_STOP=1 >/dev/null
    fi
fi

# Keep a bounded, current SQL recovery point before any startup migration.
# Daily archives and their Telegram delivery markers remain independent.
if [ -n "$PGBIN" ]; then
    mkdir -p "$DATA_DIR/backups"
    chown app:app "$DATA_DIR/backups"
    chmod 700 "$DATA_DIR/backups"
    echo 'Сохраняем проверенную SQL-копию перед обновлением…'
    if ! as_app sh /app/deploy/backup_database.sh "$DATA_DIR/backups/before-update.sql.gz" "$PGBIN/pg_dump"; then
        echo 'ERROR: backup failed; refusing migrations and stopping owned database' >&2
        as_app "$PGBIN/pg_ctl" -D "$PGDATA" -m fast -w stop || true
        redis-cli -h 127.0.0.1 shutdown >/dev/null 2>&1 || true
        exit 1
    fi
fi

as_app alembic upgrade head
as_app python -m scripts.first_run  # администратор из ADMIN_ID, покупатели старого бота из $DATA_DIR/spare_parts.db

# Recovery safeguard: never hold the storefront offline for optional price imports.
# Run these manually after health/ready checks and verified 1C evidence.
# Explicit opt-in is only for controlled maintenance, not normal BotHost restarts.
if [ "${RUN_STARTUP_PRICE_PUBLICATIONS:-0}" = "1" ]; then
# One-time publication of 20 Moba prices already posted and read back from live 1C.
# Bounded to approved SKU/GUIDs and guarded by prior site values; keep service up
# if a human has modified any of the protected prices since the approval.
if ! as_app python -m scripts.apply_verified_moba_batch --apply; then
    echo 'WARNING: verified Moba 20 batch was not published; inspect 1C/site price report' >&2
fi

# Reconcile the remaining 980 individually approved Moba→1C bindings.
# Each row must retain its original price and locked state or be safely skipped.
if ! as_app python -m scripts.apply_verified_moba_bulk --apply; then
    echo 'WARNING: verified Moba bulk not published; see service log' >&2
fi

# Fill 12 completely unpriced, individually matched goods after 1C readback.
if ! as_app python -m scripts.apply_verified_moba_missing_prices --apply; then
    echo 'WARNING: verified Moba missing-price batch not published' >&2
fi

# Publish 20 freshly changed exact Moba OPT prices + 22 newly verified display prices.
if ! as_app python -m scripts.apply_verified_moba_fresh42 --apply; then
    echo 'WARNING: fresh Moba 42 prices not published; inspect startup logs' >&2
fi

# Site-only parity for six items with EXISTING manual 1C OPT+retail; no Moba lock release.
if ! as_app python -m scripts.publish_1c_existing_six --apply; then
    echo 'WARNING: 1C site-price six batch not published; see startup logs' >&2
fi
else
    echo 'INFO: Startup price publications skipped to prioritize storefront availability'
fi

# PostgreSQL and migrations must be ready before this finite approved write.
# Every lock/old-value guard is retained; completed rows cannot replay.
if ! as_app python -m scripts.apply_owner_locked_prices --apply; then
    echo 'WARNING: owner-approved locked spare prices require reconciliation' >&2
fi

if ! as_app python -m scripts.apply_owner_locked_prices --batch kelai-fhd --apply; then
    echo 'WARNING: owner-approved Kelai FHD prices require reconciliation' >&2
fi

BG_PIDS=""
if [ -n "$TELEGRAM_BOT_TOKEN" ] && [ "${RUN_BOT:-1}" = "1" ]; then
    # Бот в фоне; упал — перезапускаем через 10 с (сеть, Telegram недоступен)
    ( while true; do as_app python -m app.bot || true; echo "Бот остановился, перезапуск через 10 с"; sleep 10; done ) &
    BG_PIDS="$BG_PIDS $!"
fi

if [ "${RUN_JOBS:-0}" = "1" ] && [ ! -f /app/var/photos_attached ]; then
    # Один раз: фото из media/products (имена вида «АКБ-iPhone-16-Pro-ориг.jpg») — товарам без фото
    mkdir -p "$DATA_DIR/var/log"
    ( if as_app python -m scripts.attach_photos /app/media/products --only-missing >> "$DATA_DIR/var/log/photos.log" 2>&1; then
          touch /app/var/photos_attached; echo "Фото товаров привязаны (var/log/photos.log)"
      else echo "Привязка фото завершилась с ошибкой (var/log/photos.log)"; fi ) &
fi

if [ "${RUN_JOBS:-0}" = "1" ]; then
    # Регламентные задания (на Mac были launchd-службы).
    #   снимок Moba — в 08, 12, 16, 20 ч по Самаре и при запуске;
    #   обмен с 1С — каждые 5 минут, только при заданном ONEC_ODATA_URL. Обновляет каталог, закупки и остатки.
    mkdir -p "$DATA_DIR/var/log" && chown app:app "$DATA_DIR/var/log"
    # Supplier snapshots feed the verified, selling-price-only publication job.
    case "${MOBA_SNAPSHOT_JOB_ENABLED:-false}" in
      1|true|TRUE|yes|YES)
    ( last=""; due=1; while true; do
        h="$(TZ=Europe/Samara date +%H)"; m="$(TZ=Europe/Samara date +%M)"
        case "$h" in 08|12|16|20) [ "$m" -ge 15 ] && [ "$last" != "$(TZ=Europe/Samara date +%F)$h" ] && due=1 ;; esac
        if [ -n "$due" ]; then
            last="$(TZ=Europe/Samara date +%F)$h"
            due=""
            echo "Чтение прайса Moba…"
            if as_app python run_parser.py --fetch-only >> "$DATA_DIR/var/log/prices.log" 2>&1; then echo "Снимок Moba готов для предпросмотра"
            else echo "Чтение прайса Moba завершилось с ошибкой (var/log/prices.log)"; sleep 1800; fi
        fi
        sleep 60
      done ) &
    BG_PIDS="$BG_PIDS $!"
      ;;
      *) echo "Автопарсер Moba отключён; 1С продолжает синхронизацию номенклатуры и остатков" ;;
    esac
    if [ -n "$ONEC_ODATA_URL" ]; then
        ( while true; do
            as_app python -m scripts.run_exchange_job --scheduled >> "$DATA_DIR/var/log/onec.log" 2>&1 || echo "Обмен с 1С завершился с ошибкой (var/log/onec.log)"
            sleep 300
          done ) &
        BG_PIDS="$BG_PIDS $!"
    fi
fi

# Competitive pricing runs independently of the legacy RUN_JOBS flag.
case "${COMPETITIVE_PRICING_ENABLED:-true}" in
  1|true|TRUE|yes|YES)
    mkdir -p "$DATA_DIR/var/competitive-prices" "$DATA_DIR/var/log"
    chown -R app:app "$DATA_DIR/var/competitive-prices"
    ( while true; do
        as_app python -m scripts.sync_glass_prices >> "$DATA_DIR/var/log/competitive.log" 2>&1 || echo 'Цены стёкол требуют сверки'
        as_app python -m scripts.run_competitive_prices --apply >> "$DATA_DIR/var/log/competitive.log" 2>&1 || echo 'Конкурентные цены требуют проверки журнала'
        sleep 300
      done ) &
    BG_PIDS="$BG_PIDS $!"
    ;;
esac

if [ -n "$PGBIN" ]; then
    # Сторож: база или Redis остановились (сбой, чужой контейнер) — поднимаем снова
    ( while true; do
        sleep 30
        if ! as_app "$PGBIN/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1; then
            echo "PostgreSQL не работает — запускаем"
            # PostgreSQL itself validates stale postmaster locks; never unlink
            # one from an external watchdog while another container may run.
            if as_app "$PGBIN/pg_ctl" -D "$PGDATA" -l "$DATA_DIR/postgres.log" -w start >/dev/null; then
                echo "$HOSTNAME" > "$DATA_DIR/pg.owner"
            else
                echo 'ERROR: PostgreSQL restart refused; inspect data directory ownership/lock' >&2
            fi
        fi
        if ! redis-cli -h 127.0.0.1 ping >/dev/null 2>&1; then
            echo "Redis не работает — запускаем"
            as_app redis-server --bind 127.0.0.1 --port 6379 --dir "$DATA_DIR/redis" --appendonly yes \
                --maxmemory 48mb --maxmemory-policy noeviction --daemonize yes --logfile "$DATA_DIR/redis.log"
        fi
      done ) &
    BG_PIDS="$BG_PIDS $!"

    # Встроенная база: копии в $DATA_DIR/backups
    mkdir -p "$DATA_DIR/backups" && chown app:app "$DATA_DIR/backups"
    # Ежедневный SQL-архив, повторные отправки Telegram и ограничение диска.
    # Неподтверждённые архивы не удаляются: при 3 несданных копиях новая
    # блокируется с CRITICAL в логе, пока администратор не устранит сбой.
    ( sleep 600; while true; do
        as_app python -m scripts.manage_backups "$DATA_DIR/backups" "$PGBIN/pg_dump" \
            || echo 'ERROR: Backup delivery or rotation requires attention' >&2
        sleep 3600
      done ) &
    BG_PIDS="$BG_PIDS $!"
fi

# Сайт — не через exec: при остановке контейнера корректно выключаем базу и Redis (иначе — восстановление после сбоя)
setpriv --reuid=app --regid=app --init-groups --     uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --no-server-header --proxy-headers \
    --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16}" &
WEB_PID=$!

wait "$WEB_PID"
