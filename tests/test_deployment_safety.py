"""Deployment contract: never force-start competing databases or save broken dumps."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_container_boot_never_unlinks_postgres_live_lock():
    script = (ROOT / 'deploy' / 'entrypoint.sh').read_text(encoding='utf-8')
    assert 'rm -f "$PGDATA/postmaster.pid"' not in script
    assert "refusing a second server" in script
    assert 'pg_ctl' in script


def test_redis_never_silently_evicts_commerceml_export_packets():
    script = (ROOT / 'deploy' / 'entrypoint.sh').read_text(encoding='utf-8')
    assert '--maxmemory-policy allkeys-lru' not in script
    assert script.count('--maxmemory-policy noeviction') == 2


def test_compose_backup_uses_validated_common_backup_script():
    compose = (ROOT / 'docker-compose.yml').read_text(encoding='utf-8')
    assert './deploy/backup_database.sh:/usr/local/bin/backup_database.sh:ro' in compose
    assert 'sh /usr/local/bin/backup_database.sh' in compose
    assert 'pg_dump -h postgres -U' not in compose
    assert '| gzip > /backups' not in compose
