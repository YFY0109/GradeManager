"""执行数据库定期维护。"""

import psycopg

if __package__:
    from .script_db import database_dsn
else:
    from script_db import database_dsn


def purge_expired_sessions(conn) -> int:
    return conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= now()").rowcount


def main() -> None:
    with psycopg.connect(database_dsn(), connect_timeout=5) as conn:
        expired = purge_expired_sessions(conn)
    print(f"已清理过期会话撤销记录：{expired}")


if __name__ == "__main__":
    main()
