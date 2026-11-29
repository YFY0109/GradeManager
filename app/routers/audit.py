"""审计日志查询（view_audit 能力，默认 admin / grade_leader）。"""

import re
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.types.json import Jsonb

from ..auth import current_user
from ..db import get_db
from ..permissions import capabilities_for, load_scope, require_capability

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
    "a.id, a.actor, a.action, a.table_name, a.record_id, a.old_value, a.new_value, a.created_at"
)
_SCORE_KEY = re.compile(r"exam=(?P<exam_id>[0-9]+);student=(?P<student_id>[0-9]+);subject=(?P<subject_id>[0-9]+)")
_SCORE_EVENT = "(a.table_name = 'scores' OR starts_with(a.action, 'score.'))"


def _score_reference(field: str, position: int) -> str:
    # 支持存量记录只有复合键或只有载荷 ID。多个来源存在时必须一致。
    return f"""
        (SELECT CASE WHEN min(value) = max(value) AND min(value) ~ '^[0-9]{{1,10}}$'
                     THEN min(value)::bigint END
         FROM unnest(ARRAY[stored_key.parts[{position}], a.old_value->>'{field}', a.new_value->>'{field}']) AS ids(value)
        ) AS {field}
    """


_SCORE_REFERENCES = f"""
    LEFT JOIN LATERAL (
        SELECT regexp_match(a.record_id, '^exam=([0-9]+);student=([0-9]+);subject=([0-9]+)$') AS parts
    ) stored_key ON {_SCORE_EVENT}
    LEFT JOIN LATERAL (
        SELECT {_score_reference('exam_id', 1)}, {_score_reference('student_id', 2)}, {_score_reference('subject_id', 3)}
    ) score_ref ON {_SCORE_EVENT}
"""

_SCOPED_SCORES = f"""
    (NOT {_SCORE_EVENT} OR EXISTS (
        SELECT 1 FROM students st
        JOIN exam_subjects es ON es.exam_id = score_ref.exam_id AND es.subject_id = score_ref.subject_id
        JOIN exams e ON e.id = es.exam_id
        WHERE st.id = score_ref.student_id
          AND (a.old_value IS NULL OR jsonb_typeof(a.old_value) IN ('object', 'null'))
          AND (a.new_value IS NULL OR jsonb_typeof(a.new_value) IN ('object', 'null'))
          AND (%(class_ids)s::int[] IS NULL OR st.class_id = ANY(%(class_ids)s))
          AND (%(subject_ids)s::int[] IS NULL OR es.subject_id = ANY(%(subject_ids)s))
          AND (e.status = 'published' OR (e.status = 'draft' AND %(allow_drafts)s))
    ))
"""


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


def _attach_context(conn, rows: list[dict]) -> None:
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
                'exam', e.name, 'student', st.name, 'class', COALESCE(student_class.name, export_class.name),
                'subject', COALESCE(score_subject.name, export_subject.name), 'username', u.username
            )) AS context
            FROM jsonb_to_recordset(%s) AS refs(
                log_id bigint, exam_id int, student_id int, subject_id int,
                subject_pid uuid, class_pid uuid, user_id int
            )
            LEFT JOIN exams e ON e.id = refs.exam_id
            LEFT JOIN students st ON st.id = refs.student_id
            LEFT JOIN classes student_class ON student_class.id = st.class_id
            LEFT JOIN classes export_class ON export_class.public_id = refs.class_pid
            LEFT JOIN subjects score_subject ON score_subject.id = refs.subject_id
            LEFT JOIN subjects export_subject ON export_subject.public_id = refs.subject_pid
            LEFT JOIN users u ON u.id = refs.user_id
            """, (Jsonb(keys),),
        )
    }
    for row in rows:
        if context := contexts.get(row["id"]):
            row["context"] = context


def _audit_page(conn, user, clauses, params, limit, offset, *, score_references=False, include_context=False):
    scope = load_scope(conn, user)
    unrestricted = scope["all_classes"] and scope["all_subjects"]
    if not unrestricted:
        caps = capabilities_for(user)
        params.update(
            class_ids=None if scope["all_classes"] else scope["class_ids"],
            subject_ids=None if scope["all_subjects"] else scope["subject_ids"],
            allow_drafts=caps["enter_scores"] or caps["create_exam"],
        )
        clauses.append(_SCOPED_SCORES)
    joins = _SCORE_REFERENCES if score_references or not unrestricted else ""
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    source = f"FROM audit_logs a {joins} {where}"
    total = conn.execute(f"SELECT count(*) AS n {source}", params).fetchone()["n"]
    rows = conn.execute(
        f"SELECT {_LIST_FIELDS} {source} ORDER BY a.id DESC LIMIT %(limit)s OFFSET %(offset)s",
        {**params, "limit": limit, "offset": offset},
    ).fetchall()
    if include_context and unrestricted:
        _attach_context(conn, rows)
    return {"total": total, "limit": limit, "offset": offset, "items": rows}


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
        clauses.append("a.action = %(action)s")
        params["action"] = action
    if actor:
        clauses.append("a.actor = %(actor)s")
        params["actor"] = actor
    if table_name:
        clauses.append("a.table_name = %(table_name)s")
        params["table_name"] = table_name
    if date_from:
        clauses.append("a.created_at >= %(date_from)s")
        params["date_from"] = date_from
    if date_to:
        clauses.append("a.created_at < (%(date_to)s::date + 1)")
        params["date_to"] = date_to
    return _audit_page(conn, user, clauses, params, limit, offset, include_context=include_context)


@router.get("/scores")
def score_history(
    exam_pid: UUID | None = None,
    student_pid: UUID | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    conn=Depends(get_db),
    user=Depends(require_capability("view_audit")),
):
    """成绩变更历史（按考试/学生筛选）。"""
    clauses = ["a.action IN ('score.create', 'score.update')"]
    params: dict = {}

    if exam_pid:
        exam = conn.execute(
            "SELECT id FROM exams WHERE public_id = %s", (exam_pid,)
        ).fetchone()
        if exam is None:
            raise HTTPException(status_code=404, detail="考试不存在")
        clauses.append("score_ref.exam_id = %(exam_id)s")
        params["exam_id"] = exam["id"]
    if student_pid:
        student = conn.execute(
            "SELECT id FROM students WHERE public_id = %s", (student_pid,)
        ).fetchone()
        if student is None:
            raise HTTPException(status_code=404, detail="学生不存在")
        clauses.append("score_ref.student_id = %(student_id)s")
        params["student_id"] = student["id"]

    return _audit_page(conn, user, clauses, params, limit, offset, score_references=bool(params))
