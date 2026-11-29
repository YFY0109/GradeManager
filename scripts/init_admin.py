"""首次创建管理员；现有管理员必须通过 --recover 显式恢复。"""

import argparse
import getpass
import os
import re
import sys
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.script_db import database_dsn


def initialize_admin(conn, username: str, password: str, *, operator: str, reason: str | None = None) -> int:
    from app.admin_accounts import active_administrators, administrator_accounts, lock_administrator_changes
    from app.audit import write_audit
    from app.auth import effective_roles, hash_password, is_admin

    if not 16 <= len(password) <= 1024 or len(set(password)) < 8 or password.casefold() == username.casefold():
        raise ValueError("请使用至少 16 位且包含至少 8 种不同字符的随机临时密码（最多 1024 位）")
    if reason is not None and not 1 <= len(reason.strip()) <= 200:
        raise ValueError("恢复必须提供 1 至 200 字的工单号或原因")

    lock_administrator_changes(conn)
    target = conn.execute(
        "SELECT id, role, status FROM users WHERE username = %s FOR UPDATE", (username,),
    ).fetchone()
    if reason is None:
        if target is not None or administrator_accounts(conn):
            raise ValueError("已有该用户名或管理员账号；恢复现有管理员请显式使用 --recover --reason")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{2,64}", username):
            raise ValueError("新用户名须为 2 至 64 个字母、数字、点、下划线或连字符")
        admin_role = conn.execute("SELECT id FROM roles WHERE code = 'admin' AND is_system").fetchone()
        if admin_role is None:
            raise ValueError("缺少管理员角色：请先执行数据库迁移")
        user_id = conn.execute(
            "INSERT INTO users (username, password_hash, role, must_change_password) "
            "VALUES (%s, %s, 'admin', TRUE) RETURNING id", (username, hash_password(password)),
        ).fetchone()["id"]
        conn.execute("INSERT INTO user_roles (user_id, role_id) VALUES (%s, %s)", (user_id, admin_role["id"]))
        action = "user.admin_bootstrap"
    else:
        if target is None or not is_admin(effective_roles(conn, target)):
            raise ValueError("只能恢复现有管理员账号")
        user_id = target["id"]
        conn.execute(
            """
            UPDATE users SET password_hash = %s, status = 'active', must_change_password = TRUE,
                token_version = token_version + 1, failed_attempts = 0, locked_until = NULL,
                permissions = permissions || '{"manage_users": true, "manage_roles": true}'::jsonb
            WHERE id = %s
            """, (hash_password(password), user_id),
        )
        action = "user.admin_recover"
    if not active_administrators(conn):
        raise ValueError("管理员缺少用户管理权限；请检查管理员角色配置")

    write_audit(
        conn, actor=operator, action=action, table_name="users", record_id=str(user_id),
        old_value={"status": target["status"]} if target else None,
        new_value={"status": "active", "must_change_password": True, "reason": reason},
    )
    return user_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username", nargs="?", help="管理员用户名（首次初始化默认为 admin）")
    parser.add_argument("--recover", action="store_true", help="启用并重置指定的现有管理员")
    parser.add_argument("--reason", help="恢复工单号或原因")
    args = parser.parse_args()
    if args.recover and (not args.username or not args.reason):
        parser.error("恢复必须显式指定用户名和 --reason")
    if not args.recover and args.reason is not None:
        parser.error("--reason 仅与 --recover 一起使用")
    password = os.environ.get("ADMIN_PASSWORD")
    if not password:
        parser.error("请通过环境变量 ADMIN_PASSWORD 提供临时密码")
    with psycopg.connect(database_dsn(), row_factory=dict_row, connect_timeout=5) as conn:
        try:
            user_id = initialize_admin(
                conn, args.username or "admin", password, operator=f"ops:{getpass.getuser()}", reason=args.reason,
            )
        except ValueError as exc:
            sys.exit(str(exc))
    if args.recover:
        from app.admin_accounts import security_log

        security_log.warning("user.admin_recover target_id=%s", user_id)
    print("管理员已就绪，首次登录必须修改临时密码。")


if __name__ == "__main__":
    main()
