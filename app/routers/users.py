"""用户管理路由（多角色 + 用户级权限覆盖）。"""

import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from ..admin_accounts import management_actor, require_active_administrator, security_log, verify_operator
from ..audit import write_audit
from ..auth import current_user, effective_roles, hash_password, is_admin
from ..db import get_db
from ..permissions import (
    CAPABILITY_LABELS,
    capabilities_for,
    load_scope,
    normalize_permissions,
    require_capability,
)
from ..schemas import UserCreate, UserUpdate

router = APIRouter(
    prefix="/api/users",
    tags=["users"],
    dependencies=[Depends(current_user)],
    responses={
        400: {"description": "请求参数或业务校验错误"},
        401: {"description": "未登录或 token 无效"},
        403: {"description": "需要管理员权限"},
        404: {"description": "用户不存在"},
        422: {"description": "请求体校验错误"},
    },
)


def _resolve_ids(conn, table: str, public_ids: list[UUID]) -> list[int]:
    ids: list[int] = []
    for pid in dict.fromkeys(public_ids):
        row = conn.execute(
            f"SELECT id FROM {table} WHERE public_id = %s", (pid,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail=f"{table} 中存在无效 ID: {pid}")
        ids.append(row["id"])
    return ids


def _validate_permissions(permissions: dict[str, bool]) -> dict[str, bool]:
    invalid = [key for key in permissions if key not in CAPABILITY_LABELS]
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"未知能力项: {', '.join(invalid)}",
        )
    return normalize_permissions(permissions)


def _normalize_user_row(row: dict) -> dict:
    if row is not None:
        row["permissions"] = normalize_permissions(row.get("permissions") or {})
    return row


def _resolve_roles(conn, codes: list[str]) -> list[dict]:
    roles = []
    for code in dict.fromkeys(codes):
        row = conn.execute(
            "SELECT id, code, name, permissions FROM roles WHERE code = %s", (code,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail=f"角色不存在: {code}")
        roles.append(row)
    return roles


def _grantable_caps(user: dict) -> set[str]:
    caps = capabilities_for(user)
    return {key for key in CAPABILITY_LABELS if caps.get(key)}


def _assert_can_grant(actor: dict, permissions: dict[str, bool]) -> None:
    if is_admin(actor):
        return
    allowed = _grantable_caps(actor)
    extra = [key for key, value in permissions.items() if value and key not in allowed]
    if extra:
        raise HTTPException(
            status_code=403,
            detail=f"不能授予超出自身权限的能力: {', '.join(extra)}",
        )


def _assert_roles_grantable(actor: dict, roles: list[dict]) -> None:
    if is_admin(actor):
        return
    allowed = _grantable_caps(actor)
    for role in roles:
        if role["code"] == "admin":
            raise HTTPException(403, "不能授予管理员角色")
        for key, value in (role.get("permissions") or {}).items():
            if value and key not in allowed:
                raise HTTPException(
                    status_code=403,
                    detail=f"不能授予超出自身权限的角色: {role['code']}",
                )


def _assert_scope_grantable(
    actor_scope: dict, class_ids: list[int], subject_ids: list[int]
) -> None:
    if not actor_scope["all_classes"]:
        extra = set(class_ids) - set(actor_scope["class_ids"])
        if extra:
            raise HTTPException(status_code=403, detail="不能授予超出自身的班级范围")
    if not actor_scope["all_subjects"]:
        extra = set(subject_ids) - set(actor_scope["subject_ids"])
        if extra:
            raise HTTPException(status_code=403, detail="不能授予超出自身的科目范围")


def _check_target(conn, actor, actor_scope, target, *, reset=False, allow_admin=False) -> bool:
    if actor["id"] == target["id"]:
        if reset:
            raise HTTPException(403, "请在个人设置中验证原密码并改密")
        return False
    target = {**target, **effective_roles(conn, target)}
    if allow_admin and is_admin(actor) and is_admin(target):
        return True
    if is_admin(target) or not _grantable_caps(target) < _grantable_caps(actor):
        raise HTTPException(403, "只能管理权限低于自己的账号")
    if not is_admin(actor):
        target_scope = load_scope(conn, target)
        for dimension in ("classes", "subjects"):
            if target_scope[f"all_{dimension}"] and not actor_scope[f"all_{dimension}"]:
                raise HTTPException(403, "目标账号超出管理范围")
        _assert_scope_grantable(actor_scope, target_scope["class_ids"], target_scope["subject_ids"])
    return False


def _set_roles(conn, user_id: int, roles: list[dict]) -> None:
    conn.execute("DELETE FROM user_roles WHERE user_id = %s", (user_id,))
    for role in roles:
        conn.execute(
            "INSERT INTO user_roles (user_id, role_id) VALUES (%s, %s)",
            (user_id, role["id"]),
        )
    primary = roles[0]["code"] if roles else None
    conn.execute("UPDATE users SET role = %s WHERE id = %s", (primary, user_id))


def _user_detail(conn, user_id: int) -> dict:
    row = conn.execute(
        """
        SELECT u.public_id, u.username, u.display_name, u.role, u.status,
               u.permissions, u.must_change_password, u.created_at, u.last_login_at,
               COALESCE((
                   SELECT json_agg(json_build_object('code', r.code, 'name', r.name)
                                   ORDER BY r.id)
                   FROM user_roles ur JOIN roles r ON r.id = ur.role_id
                   WHERE ur.user_id = u.id
               ), '[]'::json) AS roles,
               COALESCE((
                   SELECT json_agg(json_build_object('public_id', c.public_id, 'name', c.name)
                                   ORDER BY c.id)
                   FROM user_classes uc JOIN classes c ON c.id = uc.class_id
                   WHERE uc.user_id = u.id
               ), '[]'::json) AS classes,
               COALESCE((
                   SELECT json_agg(json_build_object('public_id', s.public_id, 'name', s.name)
                                   ORDER BY s.sort_order)
                   FROM user_subjects us JOIN subjects s ON s.id = us.subject_id
                   WHERE us.user_id = u.id
               ), '[]'::json) AS subjects
        FROM users u WHERE u.id = %s
        """,
        (user_id,),
    ).fetchone()
    return _normalize_user_row(row)


@router.get("")
def list_users(
    conn=Depends(get_db), _user=Depends(require_capability("manage_users"))
):
    rows = conn.execute(
        """
        SELECT u.id, u.public_id, u.username, u.display_name, u.role, u.status,
               u.permissions, u.must_change_password, u.created_at, u.last_login_at,
               COALESCE((
                   SELECT json_agg(json_build_object('code', r.code, 'name', r.name)
                                   ORDER BY r.id)
                   FROM user_roles ur JOIN roles r ON r.id = ur.role_id
                   WHERE ur.user_id = u.id
               ), '[]'::json) AS roles,
               COALESCE((
                   SELECT json_agg(json_build_object('public_id', c.public_id, 'name', c.name)
                                   ORDER BY c.id)
                   FROM user_classes uc JOIN classes c ON c.id = uc.class_id
                   WHERE uc.user_id = u.id
               ), '[]'::json) AS classes,
               COALESCE((
                   SELECT json_agg(json_build_object('public_id', s.public_id, 'name', s.name)
                                   ORDER BY s.sort_order)
                   FROM user_subjects us JOIN subjects s ON s.id = us.subject_id
                   WHERE us.user_id = u.id
               ), '[]'::json) AS subjects
        FROM users u
        ORDER BY u.id
        """
    ).fetchall()
    for row in rows:
        row.pop("id", None)
        _normalize_user_row(row)
    return rows


@router.post("")
def create_user(
    body: UserCreate,
    conn=Depends(get_db),
    actor=Depends(require_capability("manage_users")),
):
    actor = management_actor(conn, actor["id"], "manage_users")
    actor_scope = load_scope(conn, actor)
    if conn.execute("SELECT 1 FROM users WHERE username = %s", (body.username,)).fetchone():
        raise HTTPException(status_code=400, detail="用户名已存在")

    permissions = _validate_permissions(body.permissions)
    roles = _resolve_roles(conn, body.role_codes)
    class_ids = _resolve_ids(conn, "classes", body.class_public_ids)
    subject_ids = _resolve_ids(conn, "subjects", body.subject_public_ids)
    _assert_can_grant(actor, permissions)
    _assert_roles_grantable(actor, roles)
    _assert_scope_grantable(actor_scope, class_ids, subject_ids)
    admin_change = any(role["code"] == "admin" for role in roles)
    if admin_change:
        verify_operator(actor, body.confirm_password, "user.admin_create")

    row = conn.execute(
        """
        INSERT INTO users (username, password_hash, display_name, role, permissions, must_change_password)
        VALUES (%s, %s, %s, %s, %s::jsonb, TRUE)
        RETURNING id
        """,
        (
            body.username,
            hash_password(body.password),
            body.display_name,
            roles[0]["code"] if roles else None,
            json.dumps(permissions, ensure_ascii=False),
        ),
    ).fetchone()
    _set_roles(conn, row["id"], roles)
    _set_scope(conn, row["id"], class_ids, subject_ids)
    write_audit(
        conn,
        actor=actor["username"],
        action="user.admin_create" if admin_change else "user.create",
        table_name="users",
        record_id=str(row["id"]),
        new_value={
            "username": body.username,
            "role_codes": [r["code"] for r in roles],
            "class_ids": class_ids,
            "subject_ids": subject_ids,
            "permissions": permissions,
        },
    )
    detail = _user_detail(conn, row["id"])
    if admin_change:
        conn.commit()
        security_log.warning("user.admin_create actor_id=%s target_id=%s", actor["id"], row["id"])
    return detail


@router.patch("/{user_pid}")
def update_user(
    user_pid: UUID,
    body: UserUpdate,
    conn=Depends(get_db),
    actor=Depends(require_capability("manage_users")),
):
    actor = management_actor(conn, actor["id"], "manage_users")
    actor_scope = load_scope(conn, actor)
    target = conn.execute(
        "SELECT id, username, role, status, token_version, permissions "
        "FROM users WHERE public_id = %s FOR UPDATE",
        (user_pid,),
    ).fetchone()
    if target is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    reset = body.password is not None
    admin_change = _check_target(conn, actor, actor_scope, target, reset=reset, allow_admin=True)

    if target["id"] == actor["id"]:
        if (
            body.role_codes is not None
            or body.permissions is not None
            or body.class_public_ids is not None
            or body.subject_public_ids is not None
        ):
            raise HTTPException(status_code=400, detail="不能修改自己的角色、权限或数据范围")
        if body.status == "disabled":
            raise HTTPException(status_code=400, detail="不能禁用自己的账号")

    roles = None
    if body.role_codes is not None:
        roles = _resolve_roles(conn, body.role_codes)
        _assert_roles_grantable(actor, roles)
        admin_change = admin_change or any(role["code"] == "admin" for role in roles)
    action = "user.password_reset" if reset else "user.admin_update" if admin_change else "user.update"
    if reset or admin_change:
        verify_operator(actor, body.confirm_password, action, target["id"])

    updates: list[str] = []
    params: list = []
    token_bump = False

    if body.display_name is not None:
        updates.append("display_name = %s")
        params.append(body.display_name)
    if roles is not None:
        _set_roles(conn, target["id"], roles)
        token_bump = True
    if body.status is not None:
        updates.append("status = %s")
        params.append(body.status)
        token_bump = True
    if body.permissions is not None:
        permissions = _validate_permissions(body.permissions)
        _assert_can_grant(actor, permissions)
        updates.append("permissions = %s::jsonb")
        params.append(json.dumps(permissions, ensure_ascii=False))
        token_bump = True
    if body.must_change_password is False:
        raise HTTPException(400, "只有用户完成改密才能解除临时密码状态")
    if body.must_change_password or body.password is not None:
        updates.append("must_change_password = TRUE")
        token_bump = True
    if body.password is not None:
        updates.append("password_hash = %s")
        params.append(hash_password(body.password))
        token_bump = True

    if body.class_public_ids is not None:
        class_ids = _resolve_ids(conn, "classes", body.class_public_ids)
        _assert_scope_grantable(actor_scope, class_ids, [])
        conn.execute("DELETE FROM user_classes WHERE user_id = %s", (target["id"],))
        for class_id in class_ids:
            conn.execute(
                "INSERT INTO user_classes (user_id, class_id) VALUES (%s, %s)",
                (target["id"], class_id),
            )
        token_bump = True
    if body.subject_public_ids is not None:
        subject_ids = _resolve_ids(conn, "subjects", body.subject_public_ids)
        _assert_scope_grantable(actor_scope, [], subject_ids)
        conn.execute("DELETE FROM user_subjects WHERE user_id = %s", (target["id"],))
        for subject_id in subject_ids:
            conn.execute(
                "INSERT INTO user_subjects (user_id, subject_id) VALUES (%s, %s)",
                (target["id"], subject_id),
            )
        token_bump = True

    if token_bump:
        updates.append("token_version = token_version + 1")
    if updates:
        conn.execute(
            f"UPDATE users SET {', '.join(updates)} WHERE id = %s",
            (*params, target["id"]),
        )
    if admin_change:
        require_active_administrator(conn)

    payload = body.model_dump(exclude_none=True, exclude={"password", "confirm_password"})
    if admin_change:
        payload["administrator"] = True
    write_audit(
        conn,
        actor=actor["username"],
        action=action,
        table_name="users",
        record_id=str(target["id"]),
        new_value=payload,
    )
    detail = _user_detail(conn, target["id"])
    if reset or admin_change:
        conn.commit()
        security_log.warning("%s actor_id=%s target_id=%s administrator=%s", action, actor["id"], target["id"], admin_change)
    return detail


@router.delete("/{user_pid}")
def disable_user(
    user_pid: UUID,
    conn=Depends(get_db),
    actor=Depends(require_capability("manage_users")),
):
    actor = management_actor(conn, actor["id"], "manage_users")
    actor_scope = load_scope(conn, actor)
    target = conn.execute(
        "SELECT id, username, role, permissions FROM users WHERE public_id = %s FOR UPDATE", (user_pid,)
    ).fetchone()
    if target is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if target["id"] == actor["id"]:
        raise HTTPException(status_code=400, detail="不能禁用自己的账号")
    _check_target(conn, actor, actor_scope, target)

    conn.execute(
        "UPDATE users SET status = 'disabled', token_version = token_version + 1 WHERE id = %s",
        (target["id"],),
    )
    write_audit(
        conn,
        actor=actor["username"],
        action="user.disable",
        table_name="users",
        record_id=str(target["id"]),
        new_value={"username": target["username"], "status": "disabled"},
    )
    return {"ok": True, "message": "用户已禁用"}


def _set_scope(conn, user_id: int, class_ids: list[int], subject_ids: list[int]) -> None:
    conn.execute("DELETE FROM user_classes WHERE user_id = %s", (user_id,))
    conn.execute("DELETE FROM user_subjects WHERE user_id = %s", (user_id,))
    for class_id in class_ids:
        conn.execute(
            "INSERT INTO user_classes (user_id, class_id) VALUES (%s, %s)",
            (user_id, class_id),
        )
    for subject_id in subject_ids:
        conn.execute(
            "INSERT INTO user_subjects (user_id, subject_id) VALUES (%s, %s)",
            (user_id, subject_id),
        )
