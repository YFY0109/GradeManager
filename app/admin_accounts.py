"""用户及角色管理共享的事务边界。"""

import logging

from fastapi import HTTPException

from .auth import effective_roles, verify_current_password
from .permissions import capabilities_for

security_log = logging.getLogger("grademanager.admin")


def lock_administrator_changes(conn):
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('grademanager:admin-lifecycle'))")


def management_actor(conn, user_id: int, capability: str) -> dict:
    lock_administrator_changes(conn)
    # 在锁内重新校验。等待期间可能已有另一名管理员禁用或降权该操作者。
    row = conn.execute(
        "SELECT id, username, role, status, permissions, password_hash, must_change_password "
        "FROM users WHERE id = %s FOR UPDATE", (user_id,),
    ).fetchone()
    if row is None or row["status"] != "active" or row["must_change_password"]:
        raise HTTPException(403, "操作者账号已变更，请重新登录")
    actor = {**row, **effective_roles(conn, row)}
    if not capabilities_for(actor)[capability]:
        raise HTTPException(403, "操作者权限已变更，请重新登录")
    return actor


def administrator_accounts(conn, *, active_only: bool = False):
    return conn.execute(
        """
        SELECT u.id, u.role, u.permissions FROM users u WHERE (NOT %s OR u.status = 'active')
          AND (EXISTS (
                SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
                WHERE ur.user_id = u.id AND r.code = 'admin'
               ) OR (u.role = 'admin' AND NOT EXISTS (
                SELECT 1 FROM user_roles ur WHERE ur.user_id = u.id
               )))
        """, (active_only,),
    ).fetchall()


def active_administrators(conn):
    return [row for row in administrator_accounts(conn, active_only=True)
            if capabilities_for({**row, **effective_roles(conn, row)})["manage_users"]]


def require_active_administrator(conn):
    if not active_administrators(conn):
        raise HTTPException(409, "必须保留至少一个启用且有用户管理权限的管理员")


def verify_operator(actor: dict, password: str | None, action: str, target: int | str | None = None):
    if not password or not verify_current_password(actor["id"], actor["password_hash"], password):
        security_log.warning("%s denied actor_id=%s target=%s", action, actor["id"], target)
        raise HTTPException(403, "此操作需要验证操作者本人的密码")
