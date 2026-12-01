"""JWT для клиентов магазина/чата (role=user) и операторов (role=operator)."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request
from jose import JWTError, jwt

from app.config import settings

USER_TTL = timedelta(days=7)
OPERATOR_TTL = timedelta(hours=12)


def create_token(sub: str, role: str = "user", ttl: timedelta = USER_TTL) -> str:
    now = datetime.now(timezone.utc)
    payload = {"sub": sub, "role": role, "iat": now, "exp": now + ttl}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_token(token: str, role: str = "user") -> str | None:
    """Возвращает sub, если токен валиден и роль совпадает. Иначе None."""
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except JWTError:
        return None
    if payload.get("role", "user") != role:
        return None
    sub = payload.get("sub")
    return sub if isinstance(sub, str) and sub else None


def require_user(request: Request) -> str:
    """FastAPI-зависимость: Authorization: Bearer <token> → user_id."""
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    user_id = decode_token(token, role="user")
    if not user_id:
        raise HTTPException(status_code=401, detail="Требуется вход в аккаунт")
    return user_id


def require_operator(request: Request) -> str:
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    operator = decode_token(token, role="operator")
    if not operator:
        raise HTTPException(status_code=401, detail="Требуется вход оператора")
    return operator
