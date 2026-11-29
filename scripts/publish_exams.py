"""预览历史考试；仅发布 --apply 明确选择的考试。"""

import argparse
import getpass
import json
import sys
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.audit import write_audit
from scripts.script_db import database_dsn


def publish_exams(conn, exam_ids: list[UUID], *, apply: bool, actor: str) -> list[dict]:
    if apply and not exam_ids:
        raise ValueError("发布必须显式指定考试 UUID")
    lock = "FOR UPDATE" if apply else ""
    rows = conn.execute(
        f"""
        SELECT id, public_id, name, exam_type, exam_date, status
        FROM exams WHERE (%(ids)s::uuid[] IS NULL AND status = 'draft') OR public_id = ANY(%(ids)s)
        ORDER BY id {lock}
        """, {"ids": exam_ids or None},
    ).fetchall()
    missing = set(exam_ids) - {row["public_id"] for row in rows}
    if missing:
        raise ValueError(f"找不到考试：{', '.join(sorted(map(str, missing)))}")
    for row in rows:
        exam_id = row.pop("id")
        if apply and row["status"] == "draft":
            conn.execute("UPDATE exams SET status = 'published' WHERE id = %s", (exam_id,))
            write_audit(
                conn, actor=actor, action="exam.update", table_name="exams", record_id=str(exam_id),
                old_value={"status": "draft"}, new_value={"status": "published", "source": "bulk_publish"},
            )
            row["status"] = "published"
            row["changed"] = True
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exam_ids", metavar="UUID", type=UUID, nargs="*", help="考试公开 ID（不指定时预览全部草稿）")
    parser.add_argument("--apply", action="store_true", help="发布明确指定的考试")
    args = parser.parse_args()
    if args.apply and not args.exam_ids:
        parser.error("--apply 至少需要一个考试 UUID")
    with psycopg.connect(database_dsn(), row_factory=dict_row, connect_timeout=5) as conn:
        if not args.apply:
            conn.execute("SET TRANSACTION READ ONLY")
        try:
            rows = publish_exams(conn, args.exam_ids, apply=args.apply, actor=f"ops:{getpass.getuser()}")
        except ValueError as exc:
            sys.exit(str(exc))
    print(json.dumps(rows, ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    main()
