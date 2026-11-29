"""认证路由：登录、当前用户、修改密码、登出。"""

import datetime as dt

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..audit import write_audit
from ..auth import (
    COOKIE_NAME,
    JWT_EXPIRE_MINUTES,
    create_token,
    session_user,
    decode_token,
    hash_password,
    token_digest,
    validate_password,
    verify_password,
)
from ..db import get_db
from ..permissions import capabilities_for, load_scope
from ..schemas import ChangePasswordIn, LoginIn
from ..config import DEVELOPMENT
from ..request_security import client_ip, is_https
from ..login_limits import failure_audits

router = APIRouter(prefix="/api/auth", tags=["auth"])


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

    password_hash = row["password_hash"] if row and row["status"] == "active" else None
    if not verify_password(password_hash, body.password):
        if failure_audits.admit(ip):
            write_audit(conn, actor=body.username, action="auth.login.failed", table_name="users",
                        record_id=None, new_value={"ip": ip, "sampled": True})
            conn.execute("""
                DELETE FROM audit_logs WHERE id IN (
                    SELECT id FROM audit_logs WHERE action = 'auth.login.failed'
                      AND new_value @> '{"sampled":true}'::jsonb
                      AND created_at < now() - interval '30 days'
                    ORDER BY created_at LIMIT 32
                )
            """)
            conn.commit()
        raise HTTPException(status_code=401, detail="用户名或密码错误")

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
        conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= now()")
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
        "SELECT password_hash FROM users WHERE id = %s FOR UPDATE", (user["id"],)
    ).fetchone()
    if not verify_password(row["password_hash"], body.old_password):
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
