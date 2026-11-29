"""认证：密码哈希 + JWT + 会话校验。"""

import datetime as dt
import hashlib
import hmac
import secrets
from contextlib import contextmanager
from threading import BoundedSemaphore

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import JWT_ALG, JWT_EXPIRE_MINUTES, JWT_SECRET
from .db import get_db
from .login_limits import reauth_backoff

_ph = PasswordHasher()
_bearer = HTTPBearer(auto_error=False)

COOKIE_NAME = "gm_token"
MIN_PASSWORD_LENGTH = 8
_dummy_hash = _ph.hash(secrets.token_urlsafe(32))
_hash_slots = BoundedSemaphore(2)


class PasswordWorkBusy(HTTPException):
    def __init__(self):
        super().__init__(429, "认证服务繁忙，请稍后重试", headers={"Retry-After": "2"})


@contextmanager
def _password_work(wait: float = 0):
    if not _hash_slots.acquire(timeout=wait):
        raise PasswordWorkBusy()
    try:
        yield
    finally:
        _hash_slots.release()


def hash_password(password: str) -> str:
    with _password_work():
        return _ph.hash(password)


def verify_password(password_hash: str | None, password: str, *, wait: float = 0) -> bool:
    with _password_work(wait):
        try:
            valid = _ph.verify(password_hash or _dummy_hash, password)
            return bool(password_hash) and valid
        except VerifyMismatchError:
            return False
        except (InvalidHashError, VerificationError):
            # 损坏的存量哈希也消耗一次正常校验的工作量。
            try:
                _ph.verify(_dummy_hash, password)
            except VerificationError:
                pass
            return False


def verify_current_password(user_id: int, password_hash: str, password: str) -> bool:
    key = hmac.digest(JWT_SECRET.encode(), f"reauth:{user_id}".encode(), "sha256")
    if not reauth_backoff.begin(key):
        raise HTTPException(429, "密码验证过于频繁，请稍后重试",
                            headers={"Retry-After": str(reauth_backoff.retry_after(key))})
    failed = None
    try:
        failed = not verify_password(password_hash, password)
        return not failed
    finally:
        reauth_backoff.finish(key, failed=failed)


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"密码至少 {MIN_PASSWORD_LENGTH} 位")


def create_token(user_id: int, username: str, role: str, token_version: int, *, ttl_minutes: int | None = None) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    lifetime = JWT_EXPIRE_MINUTES if ttl_minutes is None else ttl_minutes
    payload = {
        "sub": username,
        "uid": user_id,
        "role": role,
        "ver": token_version,
        "iat": now,
        "jti": secrets.token_urlsafe(24),
        "exp": now + dt.timedelta(minutes=lifetime),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


def token_digest(token: str) -> bytes:
    # 标识使用已验签的 header/payload；签名段的文本编码不参与会话标识。
    return hashlib.sha256(token.rsplit(".", 1)[0].encode()).digest()


def decode_token(token: str) -> dict:
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG], options={"require": ["uid", "ver", "exp"]})


def session_user(
    request: Request,
    cred: HTTPAuthorizationCredentials | None = Depends(_bearer),
    conn=Depends(get_db),
) -> dict:
    """解析 token（优先 Authorization Bearer，其次 HttpOnly Cookie），并实时校验账号状态。"""
    token = cred.credentials if cred else request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="未登录")
    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="登录已过期或 token 无效")

    uid = payload.get("uid")
    if uid is None:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")

    row = conn.execute(
        """
        SELECT id, username, role, display_name, status, token_version,
               permissions, must_change_password
        FROM users WHERE id = %s
          AND NOT EXISTS (SELECT 1 FROM revoked_sessions WHERE digest = %s)
        """,
        (uid, token_digest(token)),
    ).fetchone()
    if row is None or row["status"] != "active":
        raise HTTPException(status_code=401, detail="账号不存在或已被禁用")
    if payload.get("ver") != row["token_version"]:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")

    return {
        **effective_roles(conn, row),
        "id": row["id"], "username": row["username"], "display_name": row["display_name"],
        "permissions": row["permissions"] or {}, "must_change_password": row["must_change_password"],
    }


def effective_roles(conn, row: dict) -> dict:
    role_rows = conn.execute(
        """
        SELECT r.code, r.name, r.permissions
        FROM user_roles ur
        JOIN roles r ON r.id = ur.role_id
        WHERE ur.user_id = %s
        ORDER BY r.id
        """,
        (row["id"],),
    ).fetchall()
    if not role_rows and row["role"]:
        role_rows = conn.execute(
            "SELECT code, name, permissions FROM roles WHERE code = %s",
            (row["role"],),
        ).fetchall()

    role_codes = [r["code"] for r in role_rows]
    role_permissions: dict[str, bool] = {}
    for role in role_rows:
        for key, value in (role["permissions"] or {}).items():
            if value is True:
                role_permissions[key] = True

    return {
        "role": role_codes[0] if role_codes else row["role"],
        "role_codes": role_codes,
        "roles": [{"code": r["code"], "name": r["name"]} for r in role_rows],
        "role_permissions": role_permissions,
    }


def current_user(user: dict = Depends(session_user)) -> dict:
    if user["must_change_password"]:
        raise HTTPException(403, "请先修改临时密码")
    return user


def is_admin(user: dict) -> bool:
    return "admin" in (user.get("role_codes") or [user.get("role")])


def admin_user(user: dict = Depends(current_user)) -> dict:
    """仅管理员可访问（保留兼容；新代码建议用 require_capability）。"""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user
