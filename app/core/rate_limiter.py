from slowapi import Limiter
from slowapi.util import get_remote_address

from app.core.config import settings

# Global limiter backed by Redis: 120 req/min default on ALL routes
limiter = Limiter(
    key_func=get_remote_address,
    default_limits=["120/minute"],
    storage_uri=settings.REDIS_URL,
)