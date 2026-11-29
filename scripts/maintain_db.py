"""执行数据库定期维护。"""

import argparse

import psycopg

if __package__:
    from .script_db import database_dsn
else:
    from script_db import database_dsn


def purge_expired_sessions(conn) -> int:
    return conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= now()").rowcount


def archive_audit_batch(conn, retention_days: int, limit: int = 5000) -> int:
    return conn.execute(
        """
        WITH batch AS (
            SELECT id FROM audit_logs
            WHERE created_at < now() - make_interval(days => %s)
            ORDER BY created_at, id LIMIT %s FOR UPDATE SKIP LOCKED
        ), moved AS (
            DELETE FROM audit_logs a USING batch WHERE a.id = batch.id RETURNING a.*
        )
        INSERT INTO audit_logs_archive
            (id, actor, action, table_name, record_id, old_value, new_value, created_at, login_hour, login_key)
        SELECT id, actor, action, table_name, record_id, old_value, new_value, created_at, login_hour, login_key
        FROM moved
        """, (retention_days, limit),
    ).rowcount


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-days", type=int, default=90, help="在线审计保留天数（默认 90）")
    parser.add_argument("--sessions-only", action="store_true", help="只清理已过期会话")
    args = parser.parse_args()
    if args.audit_days < 1:
        parser.error("--audit-days 必须是正整数")

    with psycopg.connect(database_dsn(), connect_timeout=5) as conn:
        with conn.transaction():
            expired = purge_expired_sessions(conn)
        print(f"已清理过期会话撤销记录：{expired}")
        if args.sessions_only:
            return
        archived = 0
        for _ in range(20):
            with conn.transaction():
                count = archive_audit_batch(conn, args.audit_days)
            archived += count
            if count < 5000:
                break
    print(f"已归档审计记录：{archived}")


if __name__ == "__main__":
    main()
