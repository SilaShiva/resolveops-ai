"""Authentication & authorization: JWT auth, RBAC, tenant binding.

Demo credentials (seeded): admin@meridian.test / resolveops-demo-password
(role in users table; tenant bound at token issue).
"""

from __future__ import annotations

import datetime as dt

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from passlib.context import CryptContext
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from resolveops.config import get_settings
from resolveops.db.base import User
from resolveops.db.engine import get_db

pwd_context = CryptContext(schemes=["bcrypt"])
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/token")

ROLE_STREAM = {"admin", "supervisor", "agent", "auditor"}


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def hash_password(plain: str) -> str:
    return pwd_context.hash(plain)


def create_access_token(user_id: str, tenant_id: str, role: str) -> str:
    settings = get_settings()
    now = dt.datetime.now(dt.UTC)
    payload = {
        "sub": user_id,
        "tenant_id": tenant_id,
        "role": role,
        "iat": now,
        "exp": now + dt.timedelta(minutes=settings.access_token_expire_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str) -> dict:
    settings = get_settings()
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except JWTError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or expired token") from e


async def get_current_user(token: str = Depends(oauth2_scheme),
                           db: AsyncSession = Depends(get_db)) -> User:
    payload = decode_token(token)
    user = await db.get(User, payload.get("sub"))
    if user is None or not user.active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "user not found or inactive")
    if user.tenant_id != payload.get("tenant_id"):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "tenant mismatch")
    return user


def require_roles(*roles: str):
    async def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                f"requires one of: {', '.join(roles)}")
        return user
    return checker


# Convenience dependencies
require_supervisor = require_roles("supervisor", "admin")
require_admin = require_roles("admin")
require_agent = require_roles("agent", "supervisor", "admin")
