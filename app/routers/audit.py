"""审计日志查询（view_audit 能力，默认 admin / grade_leader）。"""

import re
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.types.json import Jsonb

from ..auth import current_user
from ..db import get_db
from ..permissions import load_scope, require_capability

router = APIRouter(
    prefix="/api/audit-logs",
    tags=["audit"],
    dependencies=[Depends(current_user)],
    responses={
        401: {"description": "未登录或 token 无效"},
        403: {"description": "无查看审计权限"},
    },
)

_LIST_FIELDS = (
    "id, actor, action, table_name, record_id, old_value, new_value, created_at"
)
_SCORE_KEY = re.compile(r"exam=(?P<exam_id>[0-9]+);student=(?P<student_id>[0-9]+);subject=(?P<subject_id>[0-9]+)")


def _internal_id(value) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
        value = int(value)
    return value if type(value) is int and 0 < value <= 2_147_483_647 else None


def _public_id(value) -> str | None:
    if isinstance(value, str):
        try:
            return str(UUID(value))
        except ValueError:
            pass
    return None


def _reference_keys(row: dict) -> dict:
    record_id = row["record_id"] or ""
    before = row["old_value"] if isinstance(row["old_value"], dict) else {}
    after = row["new_value"] if isinstance(row["new_value"], dict) else {}
    match row["table_name"]:
        case "scores":
            match = _SCORE_KEY.fullmatch(record_id)
            return {
                field: _internal_id(after.get(field)) or _internal_id(before.get(field))
                or (_internal_id(match[field]) if match else None)
                for field in ("exam_id", "student_id", "subject_id")
            }
        case "exams":
            return {"exam_id": _internal_id(record_id)}
        case "exports":
            keys = {"exam_id": _internal_id(record_id)}
            if after.get("kind") in ("grade_rank", "class_rank"):
                keys["subject_pid"] = _public_id(after.get("subject_public_id"))
                keys["class_pid"] = _public_id(after.get("class_public_id"))
            return keys
        case "users":
            return {"user_id": _internal_id(record_id)}
    return {}


def _attach_context(conn, rows: list[dict], user: dict) -> None:
    # 审计权限本身不扩大班级或科目数据范围。
    scope = load_scope(conn, user)
    if not (scope["all_classes"] and scope["all_subjects"]):
        return
    keys = []
    for row in rows:
        refs = _reference_keys(row)
        if any(refs.values()):
            keys.append({"log_id": row["id"], **refs})
    if not keys:
        return
    contexts = {
        row["log_id"]: row["context"]
        for row in conn.execute(
            """
            SELECT refs.log_id, jsonb_strip_nulls(jsonb_build_object(
                'exam', e.name, 'student', st.name, 'class', c.name,
                'subject', s.name, 'username', u.username
            )) AS context
            FROM jsonb_to_recordset(%s) AS refs(
                log_id bigint, exam_id int, student_id int, subject_id int,
                subject_pid uuid, class_pid uuid, user_id int
            )
            LEFT JOIN exams e ON e.id = refs.exam_id
            LEFT JOIN students st ON st.id = refs.student_id
            LEFT JOIN classes c ON c.id = st.class_id OR c.public_id = refs.class_pid
            LEFT JOIN subjects s ON s.id = refs.subject_id OR s.public_id = refs.subject_pid
            LEFT JOIN users u ON u.id = refs.user_id
            """, (Jsonb(keys),),
        )
    }
    for row in rows:
        if context := contexts.get(row["id"]):
            row["context"] = context


@router.get("")
def list_audit_logs(
    action: str | None = None,
    actor: str | None = None,
    table_name: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    include_context: bool = False,
    conn=Depends(get_db),
    user=Depends(require_capability("view_audit")),
):
    clauses: list[str] = []
    params: dict = {}
    if action:
        clauses.append("action = %(action)s")
        params["action"] = action
    if actor:
        clauses.append("actor = %(actor)s")
        params["actor"] = actor
    if table_name:
        clauses.append("table_name = %(table_name)s")
        params["table_name"] = table_name
    if date_from:
        clauses.append("created_at >= %(date_from)s")
        params["date_from"] = date_from
    if date_to:
        clauses.append("created_at < (%(date_to)s::date + 1)")
        params["date_to"] = date_to
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""

    total = conn.execute(
        f"SELECT count(*) AS n FROM audit_logs {where}", params
    ).fetchone()["n"]
    rows = conn.execute(
        f"""
        SELECT {_LIST_FIELDS}
        FROM audit_logs
        {where}
        ORDER BY id DESC
        LIMIT %(limit)s OFFSET %(offset)s
        """,
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    if include_context and rows:
        _attach_context(conn, rows, user)
    return {"total": total, "limit": limit, "offset": offset, "items": rows}


@router.get("/scores")
def score_history(
    exam_pid: UUID | None = None,
    student_pid: UUID | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    conn=Depends(get_db),
    _user=Depends(require_capability("view_audit")),
):
    """成绩变更历史（按考试/学生筛选）。"""
    clauses = ["action IN ('score.create', 'score.update')"]
    params: dict = {"limit": limit, "offset": offset}

    if exam_pid:
        exam = conn.execute(
            "SELECT id FROM exams WHERE public_id = %s", (exam_pid,)
        ).fetchone()
        if exam is None:
            raise HTTPException(status_code=404, detail="考试不存在")
        clauses.append(
            "COALESCE((new_value->>'exam_id')::int, (old_value->>'exam_id')::int) = %(exam_id)s"
        )
        params["exam_id"] = exam["id"]
    if student_pid:
        student = conn.execute(
            "SELECT id FROM students WHERE public_id = %s", (student_pid,)
        ).fetchone()
        if student is None:
            raise HTTPException(status_code=404, detail="学生不存在")
        clauses.append(
            "COALESCE((new_value->>'student_id')::int, (old_value->>'student_id')::int) = %(student_id)s"
        )
        params["student_id"] = student["id"]

    where = "WHERE " + " AND ".join(clauses)
    total = conn.execute(
        f"SELECT count(*) AS n FROM audit_logs {where}", params
    ).fetchone()["n"]
    rows = conn.execute(
        f"""
        SELECT {_LIST_FIELDS}
        FROM audit_logs
        {where}
        ORDER BY id DESC
        LIMIT %(limit)s OFFSET %(offset)s
        """,
        params,
    ).fetchall()
    return {"total": total, "limit": limit, "offset": offset, "items": rows}
