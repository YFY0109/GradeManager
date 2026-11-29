"""考试列表和按标识访问共用的发布状态、班级及科目边界。"""

from uuid import UUID

from fastapi import Depends, HTTPException

from .auth import current_user
from .db import get_db
from .permissions import capabilities_for, get_user_scope


def can_view_exam_total(capabilities: dict, exam: dict) -> bool:
    return capabilities["view_total"] and exam["subjects_complete"]


def visible_exams(conn, user: dict, scope: dict, exam_pid: UUID | None = None):
    caps = capabilities_for(user)
    if not any(caps[key] for key in ("create_exam", "enter_scores", "can_report_class", "can_rank", "export")):
        return []
    return conn.execute(
        """
        SELECT e.id, e.public_id, e.name, e.exam_type, e.exam_date, e.status, e.created_at,
               roster.score_rows, NOT EXISTS (
                   SELECT 1 FROM exam_subjects es WHERE es.exam_id = e.id
                   AND %(subjects)s::int[] IS NOT NULL AND NOT (es.subject_id = ANY(%(subjects)s))
               ) AS subjects_complete
        FROM exams e CROSS JOIN LATERAL (
            SELECT count(*) AS score_rows FROM scores sc
            JOIN students st ON st.id = sc.student_id
            JOIN exam_subjects es ON es.exam_id = sc.exam_id AND es.subject_id = sc.subject_id
            WHERE sc.exam_id = e.id AND st.status = 'active'
              AND (%(classes)s::int[] IS NULL OR st.class_id = ANY(%(classes)s))
              AND (%(subjects)s::int[] IS NULL OR sc.subject_id = ANY(%(subjects)s))
        ) roster
        WHERE (%(pid)s::uuid IS NULL OR e.public_id = %(pid)s)
          AND (%(manager)s OR e.status = 'published' OR (e.status = 'draft' AND %(editor)s))
          AND (%(manager)s OR %(unrestricted)s OR roster.score_rows > 0)
        ORDER BY e.id DESC
        """,
        {"pid": exam_pid, "manager": caps["create_exam"], "editor": caps["enter_scores"],
         "classes": None if scope["all_classes"] else scope["class_ids"],
         "subjects": None if scope["all_subjects"] else scope["subject_ids"],
         "unrestricted": scope["all_classes"] and scope["all_subjects"]},
    ).fetchall()


def visible_exam(exam_pid: UUID, conn=Depends(get_db), user=Depends(current_user), scope=Depends(get_user_scope)):
    rows = visible_exams(conn, user, scope, exam_pid)
    if not rows:
        raise HTTPException(404, "考试不存在")
    return rows[0]
