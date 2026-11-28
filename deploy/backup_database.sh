#!/bin/sh
# Stream PostgreSQL to a validated gzip archive without a plain SQL temp file.
# Usage: sh backup_database.sh OUTPUT.sql.gz [PG_DUMP_BINARY] [HOST] [USER] [DATABASE]
set -eu
umask 077  # Backups contain customer and order data.

out=${1:?Missing output file}
dumper=${2:-pg_dump}
host=${3:-127.0.0.1}
user=${4:-partsbot}
database=${5:-partsbot}
fifo="${out}.pipe.$$"
compressed="${out}.tmp.$$"

cleanup() {
    rm -f "$fifo" "$compressed"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# A named pipe lets us wait for pg_dump and gzip separately, unlike
# `pg_dump | gzip` (POSIX sh reports only gzip's exit status).
# It also avoids ever writing a large uncompressed SQL dump to disk.
mkfifo "$fifo"
gzip -c < "$fifo" > "$compressed" &
zip_pid=$!

if ! "$dumper" -h "$host" -U "$user" "$database" > "$fifo"; then
    wait "$zip_pid" || true
    echo 'PostgreSQL backup failed: pg_dump exited unsuccessfully' >&2
    exit 1
fi
wait "$zip_pid"
test -s "$compressed"
gzip -t "$compressed"
mv -f "$compressed" "$out"
