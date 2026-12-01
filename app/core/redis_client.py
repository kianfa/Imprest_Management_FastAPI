import json
import logging
from typing import Any, Optional
import redis
from app.core.config import settings

logger = logging.getLogger(__name__)

# Single shared connection pool with 1s fail-fast timeouts
redis_client = redis.Redis.from_url(
    settings.REDIS_URL,
    decode_responses=True,
    socket_connect_timeout=1,
    socket_timeout=1,
)


def cache_get(key: str) -> Optional[Any]:
    """Reads JSON from Redis. Returns None on cache miss or Redis outage (fail-open)."""
    try:
        raw = redis_client.get(key)
        return json.loads(raw) if raw is not None else None
    except Exception as exc:
        logger.warning(f"Redis GET failed for '{key}': {exc}")
        return None


def cache_set(key: str, value: Any, ttl_seconds: int = 3600) -> None:
    """Stores JSON-serializable data in Redis with an expiration (TTL)."""
    try:
        redis_client.setex(key, ttl_seconds, json.dumps(value, default=str))
    except Exception as exc:
        logger.warning(f"Redis SETEX failed for '{key}': {exc}")


def cache_delete(*keys: str) -> None:
    """Deletes one or more cache keys (Cache Invalidation after DB writes)."""
    if not keys:
        return
    try:
        redis_client.delete(*keys)
    except Exception as exc:
        logger.warning(f"Redis DEL failed for {keys}: {exc}")