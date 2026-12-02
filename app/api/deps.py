from dataclasses import dataclass
from typing import Generator, Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.core.redis_client import cache_get, cache_set
from app.db.session import SessionLocal
from app.models.user import User
from app.schemas.token import TokenPayload

reusable_oauth2 = OAuth2PasswordBearer(
    tokenUrl=f"{settings.API_V1_STR}/auth/login"
)


@dataclass
class CachedCompany:
    name: str


@dataclass
class CachedUser:
    id: int
    username: str
    full_name: str
    company_id: int
    role: str
    is_active: bool
    company: Optional[CachedCompany] = None


def get_db() -> Generator:
    """Creates a fresh, isolated database session per request and closes it safely."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_current_user(
    db: Session = Depends(get_db),
    token: str = Depends(reusable_oauth2),
) -> CachedUser:
    """Validates the JWT and returns the authenticated user (cached in Redis for 5 min)."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        username: Optional[str] = payload.get("sub")
        if username is None:
            raise credentials_exception
        token_data = TokenPayload(sub=username)
    except JWTError:
        raise credentials_exception

    cache_key = f"auth:user:{token_data.sub}"
    cached = cache_get(cache_key)

    if cached is None:
        user = (
            db.query(User)
            .options(joinedload(User.company))
            .filter(User.username == token_data.sub)
            .first()
        )
        if not user or not user.is_active:
            raise credentials_exception

        cached = {
            "id": user.id,
            "username": user.username,
            "full_name": user.full_name,
            "company_id": user.company_id,
            "role": user.role,
            "is_active": user.is_active,
            "company_name": user.company.name if user.company else None,
        }
        cache_set(cache_key, cached, ttl_seconds=300)  # 5-minute TTL

    if not cached.get("is_active"):
        raise credentials_exception

    company = CachedCompany(name=cached["company_name"]) if cached.get("company_name") else None
    return CachedUser(
        id=cached["id"],
        username=cached["username"],
        full_name=cached["full_name"],
        company_id=cached["company_id"],
        role=cached["role"],
        is_active=cached["is_active"],
        company=company,
    )


def require_admin(current_user: CachedUser = Depends(get_current_user)) -> CachedUser:
    """Ensures the requesting user is a Company Admin or Super Admin."""
    if current_user.role not in ["admin", "super_admin"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin privileges required",
        )
    return current_user