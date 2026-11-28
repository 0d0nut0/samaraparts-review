"""CommerceML sessions and immutable order-export packets in Redis.

A single sale/query session gets one fixed XML response until sale/success.
Repeat requests after a lost response return identical bytes, not a newer set
of orders. No passwords or customer details are stored longer than the TTL.
"""
import base64
import json
import re
import zlib

from app.services.cart import redis_client

SESSION_TTL = 3600
MAX_PACKET_BYTES = 4 * 1024 * 1024  # Bound Redis use; limit pending orders too.
TOKEN_PATTERN = re.compile(r"[0-9a-f]{32}\Z")
EXPORT_OWNER_KEY = 'onec:export:active-session'
_RELEASE_OWNER = """if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0"""
_RELEASE_UNPUBLISHED = """if redis.call('GET', KEYS[1]) == ARGV[1]
        and redis.call('EXISTS', KEYS[2]) == 0 then
    return redis.call('DEL', KEYS[1])
end
return 0"""


def claim_export(token: str) -> bool:
    """Only one CommerceML session may export unacknowledged orders at a time."""
    if not session_active(token):
        raise ValueError('Invalid or expired 1C exchange session')
    if redis_client.set(EXPORT_OWNER_KEY, token, nx=True, ex=SESSION_TTL):
        return True
    return redis_client.get(EXPORT_OWNER_KEY) == token


def abandon_unpublished_export(token: str) -> None:
    """Release a failed query only when no packet was durably published."""
    redis_client.eval(_RELEASE_UNPUBLISHED, 2, EXPORT_OWNER_KEY, _key(token, 'query'), token)



def _key(token: str, suffix: str) -> str:
    if not TOKEN_PATTERN.fullmatch(token):
        raise ValueError('Invalid 1C exchange session')
    return f'onec:session:{token}:{suffix}'


def open_session(token: str) -> None:
    redis_client.set(_key(token, 'active'), '1', ex=SESSION_TTL)


def session_active(token: str) -> bool:
    return bool(TOKEN_PATTERN.fullmatch(token) and redis_client.exists(_key(token, 'active')))


def _decode(raw: str) -> tuple[list[int], bytes]:
    packet = json.loads(raw)
    if (not isinstance(packet, dict) or not isinstance(packet.get('ids'), list)
            or any(type(i) is not int or i <= 0 for i in packet['ids'])):
        raise ValueError('Corrupted 1C export packet')
    compressed = base64.b64decode(packet['xml'].encode('ascii'), validate=True)
    if len(compressed) > MAX_PACKET_BYTES:
        raise ValueError('1C export packet exceeds configured limit')
    decoder = zlib.decompressobj()
    xml = decoder.decompress(compressed, 16 * MAX_PACKET_BYTES + 1)
    if len(xml) > 16 * MAX_PACKET_BYTES or not decoder.eof:
        raise ValueError('1C export packet decompressed too large or incomplete')
    return packet['ids'], xml


def saved_query(token: str) -> tuple[list[int], bytes] | None:
    raw = redis_client.get(_key(token, 'query'))
    return _decode(raw) if raw is not None else None


def store_query(token: str, ids: list[int], xml: bytes) -> tuple[list[int], bytes]:
    """Publish first packet only; concurrent/repeated requests reuse it."""
    if not session_active(token):
        raise ValueError('Invalid or expired 1C exchange session')
    if any(type(i) is not int or i <= 0 for i in ids):
        raise ValueError('Invalid 1C order IDs')
    if len(xml) > 16 * MAX_PACKET_BYTES:
        raise ValueError('1C export packet too large before compression')
    compressed = zlib.compress(xml, level=6)
    if len(compressed) > MAX_PACKET_BYTES:
        raise ValueError('1C export packet too large; reduce export batch size')
    raw = json.dumps({'ids': ids, 'xml': base64.b64encode(compressed).decode('ascii')})
    # NX guarantees two 1C workers cannot replace one another's acknowledgement.
    if redis_client.set(_key(token, 'query'), raw, nx=True, ex=SESSION_TTL):
        redis_client.delete(_key(token, 'acked'))
        return ids, xml
    existing = saved_query(token)
    if existing is None:
        raise ValueError('1C packet expired during concurrent query; authenticate again')
    return existing


def sent_orders(token: str) -> list[int] | None:
    packet = saved_query(token)
    return packet[0] if packet is not None else None


def was_acknowledged(token: str) -> bool:
    return bool(redis_client.exists(_key(token, 'acked')))


def mark_acknowledged(token: str) -> None:
    # Only after the PostgreSQL commit. Original order export timestamp is stable.
    redis_client.set(_key(token, 'acked'), '1', ex=SESSION_TTL)
    redis_client.delete(_key(token, 'query'))
    redis_client.eval(_RELEASE_OWNER, 1, EXPORT_OWNER_KEY, token)
