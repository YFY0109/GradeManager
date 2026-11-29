"""认证路由：登录、当前用户、修改密码、登出。"""

import datetime as dt
import hmac

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..audit import write_audit
from ..auth import (
    COOKIE_NAME,
    JWT_EXPIRE_MINUTES,
    PasswordWorkBusy,
    create_token,
    decode_token,
    hash_password,
    session_user,
    token_digest,
    validate_password,
    verify_current_password,
    verify_password,
)
from ..config import DEVELOPMENT, JWT_SECRET
from ..db import get_db
from ..login_limits import account_backoff
from ..permissions import capabilities_for, load_scope
from ..request_security import client_ip, is_https
from ..schemas import ChangePasswordIn, LoginIn

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _record_login_failure(conn, row, key: bytes, ip: str, *, throttled: bool):
    # 每个已知账号每小时一行；未知账号合并，避免任意用户名膨胀审计。
    conn.execute(
        """
        INSERT INTO audit_logs (actor, action, table_name, record_id, new_value, login_hour, login_key)
        VALUES ('auth', 'auth.login.failed', 'users', %s,
                jsonb_build_object('count', 1, 'throttled', %s::int, 'ip', %s::text, 'last_seen', now()),
                date_trunc('hour', now(), 'UTC'), %s)
        ON CONFLICT (login_hour, login_key) WHERE action = 'auth.login.failed' AND login_hour IS NOT NULL
        DO UPDATE SET new_value = jsonb_build_object(
            'count', (audit_logs.new_value->>'count')::bigint + 1,
            'throttled', (audit_logs.new_value->>'throttled')::bigint + (EXCLUDED.new_value->>'throttled')::int,
            'ip', EXCLUDED.new_value->>'ip', 'last_seen', now()
        )
        """,
        (str(row["id"]) if row else None, int(throttled), ip, key if row else b""),
    )
    conn.commit()


def _authenticate(body: LoginIn, request: Request, conn):
    now = dt.datetime.now(dt.timezone.utc)
    ip = client_ip(request)
    row = conn.execute(
        """
        SELECT id, username, password_hash, role, status, token_version,
               must_change_password
        FROM users WHERE username = %s
        """,
        (body.username,),
    ).fetchone()

    key = hmac.digest(JWT_SECRET.encode(), f"login:{body.username}".encode(), "sha256")
    # 未知或停用账号仅走廉价失败路径，不占用密码哈希槽。
    if row is None or row["status"] != "active":
        _record_login_failure(conn, row, key, ip, throttled=False)
        raise HTTPException(401, "用户名或密码错误")

    throttled = not account_backoff.begin(key)
    failed = None
    if not throttled:
        try:
            failed = not verify_password(row["password_hash"], body.password, wait=0.25)
        except PasswordWorkBusy:
            _record_login_failure(conn, row, key, ip, throttled=True)
            raise
        finally:
            account_backoff.finish(key, failed=failed)
    if throttled or failed:
        _record_login_failure(conn, row, key, ip, throttled=throttled)
        raise HTTPException(401, "用户名或密码错误")

    updated = conn.execute(
        "UPDATE users SET failed_attempts = 0, locked_until = NULL, last_login_at = %s "
        "WHERE id = %s AND token_version = %s AND status = 'active'",
        (now, row["id"], row["token_version"]),
    )
    if updated.rowcount != 1:
        raise HTTPException(401, "账号已变更，请重新登录")
    write_audit(
        conn,
        actor=row["username"],
        action="auth.login.success",
        table_name="users",
        record_id=str(row["id"]),
        new_value={"ip": ip},
    )
    token = create_token(
        row["id"], row["username"], row["role"], row["token_version"]
    )
    return row, token


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, conn=Depends(get_db)):
    row, token = _authenticate(body, request, conn)
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=JWT_EXPIRE_MINUTES * 60,
        httponly=True,
        secure=not DEVELOPMENT or is_https(request),
        samesite="lax",
        path="/",
    )
    return {
        "role": row["role"],
        "must_change_password": row["must_change_password"],
    }


@router.post("/token")
def issue_bearer(body: LoginIn, request: Request, conn=Depends(get_db)):
    """显式为非浏览器客户端签发 Bearer，不同时设置 Cookie。"""
    _, token = _authenticate(body, request, conn)
    return {"access_token": token, "token_type": "bearer"}


@router.post("/logout")
def logout(request: Request, response: Response, conn=Depends(get_db)):
    scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
    tokens = {request.cookies.get(COOKIE_NAME), bearer if scheme.lower() == "bearer" else None}
    for token in tokens:
        if not token:
            continue
        try:
            payload = decode_token(token)
        except jwt.PyJWTError:
            continue
        conn.execute(
            "INSERT INTO revoked_sessions (digest, expires_at) VALUES (%s, to_timestamp(%s)) "
            "ON CONFLICT (digest) DO NOTHING", (token_digest(token), payload["exp"]),
        )
    conn.commit()
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=not DEVELOPMENT or is_https(request))
    return {"ok": True}


@router.get("/me")
def me(user=Depends(session_user), conn=Depends(get_db)):
    scope = load_scope(conn, user)
    if not scope["all_classes"]:
        rows = conn.execute(
            "SELECT public_id FROM classes WHERE id = ANY(%s) ORDER BY id",
            (scope["class_ids"],),
        ).fetchall()
        scope = {**scope, "class_public_ids": [r["public_id"] for r in rows]}
    if not scope["all_subjects"]:
        rows = conn.execute(
            "SELECT public_id FROM subjects WHERE id = ANY(%s) ORDER BY sort_order",
            (scope["subject_ids"],),
        ).fetchall()
        scope = {**scope, "subject_public_ids": [r["public_id"] for r in rows]}
    return {
        **user,
        "capabilities": capabilities_for(user),
        "scope": scope,
    }


@router.post("/change-password")
def change_password(
    body: ChangePasswordIn, user=Depends(session_user), conn=Depends(get_db)
):
    row = conn.execute(
        "SELECT password_hash FROM users WHERE id = %s AND status = 'active' FOR UPDATE", (user["id"],)
    ).fetchone()
    if row is None:
        raise HTTPException(401, "账号不存在或已被禁用")
    if not verify_current_password(user["id"], row["password_hash"], body.old_password):
        raise HTTPException(status_code=400, detail="原密码错误")
    try:
        validate_password(body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if body.old_password == body.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与原密码相同")

    conn.execute(
        """
        UPDATE users
        SET password_hash = %s, token_version = token_version + 1,
            must_change_password = FALSE
        WHERE id = %s
        """,
        (hash_password(body.new_password), user["id"]),
    )
    write_audit(
        conn,
        actor=user["username"],
        action="user.change_password",
        table_name="users",
        record_id=str(user["id"]),
    )
    conn.commit()
    return {"ok": True, "message": "密码已修改，请重新登录"}
