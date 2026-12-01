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



def drop_down_options_cache_key(resource: str, company_id: int, is_active: Optional[bool]) -> str:
    """Builds a tenant-scoped Redis key like 'company:1:expense_centers:true'."""
    suffix = "all" if is_active is None else str(is_active).lower()
    return f"company:{company_id}:{resource}:{suffix}"


def invalidate_drop_down_options_cache(resource: str, company_id: int) -> None:
    """Clears all active/inactive/all cached variants for a drop-down options list."""
    cache_delete(
        drop_down_options_cache_key(resource, company_id, None),
        drop_down_options_cache_key(resource, company_id, True),
        drop_down_options_cache_key(resource, company_id, False),
    )


def get_cached_drop_down_options(
    db: Any,
    model: Any,
    schema: Any,
    resource: str,
    company_id: int,
    is_active: Optional[bool],
    ttl_seconds: int = 3600,
) -> list:
    """
    Shared Cache-Aside helper for company drop-down option tables
    (ProjectCode, ExpenseCenter, Category), sorted ascending by `.code`.
    """
    key = drop_down_options_cache_key(resource, company_id, is_active)
    result = cache_get(key)

    if result is None:
        query = db.query(model).filter(model.company_id == company_id)
        if is_active is not None:
            query = query.filter(model.is_active == is_active)

        rows = query.order_by(model.code.asc()).all()
        result = [schema.model_validate(r).model_dump(mode="json") for r in rows]
        cache_set(key, result, ttl_seconds=ttl_seconds)

    return result