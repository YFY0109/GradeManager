"""执行数据库定期维护。"""

import argparse
import datetime as dt
import filecmp
import gzip
import hashlib
import os
import tempfile
from pathlib import Path

import psycopg
from psycopg.rows import tuple_row

if __package__:
    from .script_db import database_dsn
else:
    from script_db import database_dsn


def purge_expired_sessions(conn) -> int:
    return conn.execute("DELETE FROM revoked_sessions WHERE expires_at <= now()").rowcount


def verify_archive_schema(conn) -> None:
    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute("""
            SELECT count(*) = 4 FROM pg_attribute
            WHERE attrelid IN (to_regclass('audit_logs'), to_regclass('audit_logs_archive')) AND NOT attisdropped
              AND ((attname = 'login_hour' AND atttypid = 'timestamptz'::regtype)
                OR (attname = 'login_key' AND atttypid = 'bytea'::regtype))
        """)
        if not cur.fetchone()[0]:
            raise RuntimeError("审计归档表结构不完整：请按顺序执行 db/007 和 db/008；旧归档表可重跑 db/008 补齐列。")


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


def archive_cold_batch(conn, before: dt.datetime, directory: Path, limit: int = 5000) -> int:
    """先发布并同步私有归档文件，再提交从数据库归档表移出的记录。"""
    ids = []
    digest = hashlib.sha256()
    with conn.transaction(), tempfile.NamedTemporaryFile(dir=directory, prefix=".audit-", suffix=".jsonl.gz") as temp:
        with gzip.GzipFile(fileobj=temp, mode="wb", filename="", mtime=0) as archive:
            with conn.cursor(name="gm_cold_audit", row_factory=tuple_row) as cur:
                cur.itersize = 32
                cur.execute("""
                    SELECT id, to_jsonb(a)::text FROM audit_logs_archive a WHERE created_at < %s
                    ORDER BY created_at, id LIMIT %s FOR UPDATE SKIP LOCKED
                """, (before, limit))
                for audit_id, event in cur:
                    line = event.encode("utf-8") + b"\n"
                    archive.write(line)
                    digest.update(line)
                    ids.append(audit_id)
        if not ids:
            return 0

        temp.flush()
        os.fsync(temp.fileno())
        destination = directory / f"audit-{digest.hexdigest()}.jsonl.gz"
        try:
            os.link(temp.name, destination)
        except FileExistsError:
            # 数据库事务回滚后重跑时，可复用内容一致的完整文件。
            if (destination.is_symlink() or not destination.is_file() or destination.stat().st_mode & 0o077
                    or not filecmp.cmp(temp.name, destination, shallow=False)):
                raise RuntimeError(f"冷归档文件已存在但不匹配：{destination}")
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        deleted = conn.execute("DELETE FROM audit_logs_archive WHERE id = ANY(%s)", (ids,)).rowcount
        if deleted != len(ids):
            raise RuntimeError("冷归档写入行数与数据库移出行数不一致")
        return deleted


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit-days", type=int, default=90, help="在线审计保留天数（默认 90）")
    parser.add_argument("--sessions-only", action="store_true", help="只清理已过期会话")
    parser.add_argument("--cold-days", type=int, help="超过多少天的数据库归档转入文件（须配合 --cold-dir）")
    parser.add_argument("--cold-dir", type=Path, help="已有的私有、持久化冷归档目录")
    args = parser.parse_args()
    if args.audit_days < 1:
        parser.error("--audit-days 必须是正整数")
    if (args.cold_days is None) != (args.cold_dir is None):
        parser.error("--cold-days 和 --cold-dir 须同时设置")
    cutoff = None
    if args.cold_dir is not None:
        if args.sessions_only or args.cold_days <= args.audit_days:
            parser.error("冷归档须启用审计归档，且 --cold-days 须大于 --audit-days")
        if not args.cold_dir.is_dir() or args.cold_dir.stat().st_mode & 0o077:
            parser.error("--cold-dir 必须是已有且仅所有者可访问的目录（如 0700）")
        try:
            cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=args.cold_days)
        except OverflowError:
            parser.error("--cold-days 超出可表示的日期范围")

    with psycopg.connect(database_dsn(), connect_timeout=5) as conn:
        if not args.sessions_only:
            try:
                with conn.transaction():
                    verify_archive_schema(conn)
            except RuntimeError as exc:
                parser.exit(1, f"{exc}\n")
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
        if cutoff is not None:
            cold = 0
            for _ in range(20):
                count = archive_cold_batch(conn, cutoff, args.cold_dir)
                cold += count
                if count < 5000:
                    break
            print(f"已转入冷归档：{cold}")


if __name__ == "__main__":
    main()
