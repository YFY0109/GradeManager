"""班级、科目、考试相关路由（含数据范围过滤）。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from ..admin_accounts import management_actor
from ..audit import write_audit
from ..auth import current_user
from ..db import get_db
from ..exam_access import can_view_exam_total, visible_exam, visible_exams
from ..permissions import (
    assert_class_allowed,
    capabilities_for,
    get_user_scope,
    require_capability,
)
from ..schemas import ExamCreate, ExamUpdate

COMMON_RESPONSES = {
    400: {"description": "请求参数或业务校验错误"},
    401: {"description": "未登录或 token 无效"},
    403: {"description": "无权访问该数据范围"},
    404: {"description": "资源不存在"},
}

MONTHLY_SUBJECTS = ["语文", "数学", "英语", "物理", "化学"]

router = APIRouter(
    prefix="/api",
    tags=["exams"],
    dependencies=[Depends(current_user)],
    responses=COMMON_RESPONSES,
)


@router.get("/classes")
def list_classes(conn=Depends(get_db), scope=Depends(get_user_scope)):
    if scope["all_classes"]:
        return conn.execute(
            "SELECT public_id, name, grade, head_teacher FROM classes ORDER BY id"
        ).fetchall()
    return conn.execute(
        """
        SELECT public_id, name, grade, head_teacher FROM classes
        WHERE id = ANY(%s) ORDER BY id
        """,
        (scope["class_ids"],),
    ).fetchall()


@router.get("/subjects")
def list_subjects(conn=Depends(get_db), scope=Depends(get_user_scope)):
    if scope["all_subjects"]:
        return conn.execute(
            "SELECT public_id, name, full_score, sort_order FROM subjects ORDER BY sort_order"
        ).fetchall()
    return conn.execute(
        """
        SELECT public_id, name, full_score, sort_order FROM subjects
        WHERE id = ANY(%s) ORDER BY sort_order
        """,
        (scope["subject_ids"],),
    ).fetchall()


@router.get("/exams")
def list_exams(conn=Depends(get_db), user=Depends(current_user), scope=Depends(get_user_scope)):
    return [{k: v for k, v in row.items() if k != "id"} for row in visible_exams(conn, user, scope)]


def _ensure_exam_name_available(conn, name: str, excluding_exam_id: int | None = None):
    # 考试名称由应用校验，允许旧数据中的重复名称；同名的新增和改名串行检查。
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('exams:name'), hashtext(%s))", (name,))
    if conn.execute(
        "SELECT 1 FROM exams WHERE name = %s AND id IS DISTINCT FROM %s",
        (name, excluding_exam_id),
    ).fetchone():
        raise HTTPException(status_code=400, detail="考试名称已存在")


@router.post("/exams")
def create_exam(
    body: ExamCreate,
    conn=Depends(get_db),
    user=Depends(require_capability("create_exam")),
):
    """创建考试：按类型自动配置科目（仅 admin）。"""
    user = management_actor(conn, user["id"], "create_exam")
    _ensure_exam_name_available(conn, body.name)

    if body.exam_type == "weekly":
        if body.subject_public_id is None:
            raise HTTPException(
                status_code=400, detail="周考必须指定 subject_public_id（单科）"
            )
        subjects = conn.execute(
            "SELECT id, name, full_score FROM subjects WHERE public_id = %s",
            (body.subject_public_id,),
        ).fetchall()
        if not subjects:
            raise HTTPException(status_code=404, detail="科目不存在")
    elif body.exam_type == "monthly":
        subjects = conn.execute(
            "SELECT id, name, full_score FROM subjects WHERE name = ANY(%s) ORDER BY sort_order",
            (MONTHLY_SUBJECTS,),
        ).fetchall()
        if len(subjects) != len(MONTHLY_SUBJECTS):
            raise HTTPException(
                status_code=400,
                detail="月考科目配置不完整（需要：语数英物化）",
            )
    else:  # midterm / final
        subjects = conn.execute(
            "SELECT id, name, full_score FROM subjects ORDER BY sort_order"
        ).fetchall()

    row = conn.execute(
        "INSERT INTO exams (name, exam_type, exam_date, status) "
        "VALUES (%s, %s, %s, 'draft') RETURNING id, public_id",
        (body.name, body.exam_type, body.exam_date),
    ).fetchone()
    exam_id = row["id"]
    for sub in subjects:
        conn.execute(
            "INSERT INTO exam_subjects (exam_id, subject_id, full_score) VALUES (%s, %s, %s)",
            (exam_id, sub["id"], sub["full_score"]),
        )
    # 创建考试时为全体在册学生建立成绩行（NULL=缺考），形成本次考试的名单快照
    conn.execute(
        """
        INSERT INTO scores (exam_id, student_id, subject_id, score)
        SELECT %s, st.id, es.subject_id, NULL
        FROM students st
        CROSS JOIN exam_subjects es
        WHERE st.status = 'active' AND es.exam_id = %s
        ON CONFLICT (exam_id, student_id, subject_id) DO NOTHING
        """,
        (exam_id, exam_id),
    )
    write_audit(
        conn,
        actor=user["username"],
        action="exam.create",
        table_name="exams",
        record_id=str(exam_id),
        new_value={
            "name": body.name,
            "exam_type": body.exam_type,
            "subjects": [s["name"] for s in subjects],
        },
    )
    return {
        "public_id": row["public_id"],
        "name": body.name,
        "exam_type": body.exam_type,
        "subjects": [s["name"] for s in subjects],
    }


@router.get("/exams/{exam_pid}")
def exam_detail(exam=Depends(visible_exam), conn=Depends(get_db), scope=Depends(get_user_scope)):
    allowed = None if scope["all_subjects"] else scope["subject_ids"]
    subjects = conn.execute(
        """
        SELECT s.public_id, s.name, es.full_score
        FROM exam_subjects es
        JOIN subjects s ON s.id = es.subject_id
        WHERE es.exam_id = %s AND (%s::int[] IS NULL OR es.subject_id = ANY(%s))
        ORDER BY s.sort_order
        """,
        (exam["id"], allowed, allowed),
    ).fetchall()
    return {**{k: v for k, v in exam.items() if k != "id"}, "subjects": subjects}


@router.patch("/exams/{exam_pid}")
def update_exam(
    exam_pid: UUID,
    body: ExamUpdate,
    conn=Depends(get_db),
    user=Depends(require_capability("create_exam")),
):
    """更新名称和日期，不改变考试的科目快照。"""
    user = management_actor(conn, user["id"], "create_exam")
    exam = conn.execute(
        "SELECT id, name, exam_type, exam_date, status FROM exams WHERE public_id = %s FOR UPDATE",
        (exam_pid,),
    ).fetchone()
    if exam is None:
        raise HTTPException(status_code=404, detail="考试不存在")

    previous = {key: exam[key] for key in ("name", "exam_date", "status")}
    updated = {**previous, **body.model_dump(exclude_unset=True)}
    if updated != previous:
        if updated["name"] != previous["name"]:
            _ensure_exam_name_available(conn, updated["name"], exam["id"])
        conn.execute(
            "UPDATE exams SET name = %s, exam_date = %s, status = %s WHERE id = %s",
            (updated["name"], updated["exam_date"], updated["status"], exam["id"]),
        )
        write_audit(
            conn,
            actor=user["username"],
            action="exam.update",
            table_name="exams",
            record_id=str(exam["id"]),
            old_value=previous,
            new_value=updated,
        )
    return {"public_id": exam_pid, "exam_type": exam["exam_type"], **updated}


@router.get("/exams/{exam_pid}/students")
def exam_students(
    class_public_id: UUID | None = None,
    exam=Depends(visible_exam),
    conn=Depends(get_db),
    user=Depends(require_capability("can_report_class")),
    scope=Depends(get_user_scope),
):
    params: dict = {"exam_id": exam["id"], "class_ids": None if scope["all_classes"] else scope["class_ids"]}
    class_clause = ""
    if class_public_id is not None:
        cls = conn.execute(
            "SELECT id FROM classes WHERE public_id = %s", (class_public_id,)
        ).fetchone()
        if cls is None:
            raise HTTPException(status_code=404, detail="班级不存在")
        assert_class_allowed(scope, cls["id"])
        class_clause = "AND st.class_id = %(class_id)s"
        params["class_id"] = cls["id"]
    else:
        if not capabilities_for(user)["can_report_grade"]:
            raise HTTPException(status_code=403, detail="无权限：查看年级报告")

    params["subject_ids"] = (
        None if scope["all_subjects"] else scope["subject_ids"]
    )
    caps = capabilities_for(user)
    params["show_subject"] = caps["view_subject"] or caps["enter_scores"]
    params["show_total"] = can_view_exam_total(caps, exam)
    return conn.execute(
        f"""
        SELECT st.public_id, st.student_no, st.name, c.name AS class,
               COALESCE(marks.scores, '{{}}'::json) AS scores,
               marks.total_score, marks.has_score
        FROM students st
        JOIN classes c ON c.id = st.class_id
        CROSS JOIN LATERAL (
            SELECT json_object_agg(sub.name, sc.score) FILTER (
                       WHERE %(show_subject)s AND (%(subject_ids)s::int[] IS NULL OR sc.subject_id = ANY(%(subject_ids)s))
                   ) AS scores,
                   CASE WHEN %(show_total)s AND count(sc.score) = (
                       SELECT count(*) FROM exam_subjects WHERE exam_id = %(exam_id)s
                   ) THEN sum(sc.score) END AS total_score,
                   CASE WHEN %(show_total)s THEN count(sc.score) > 0 END AS has_score
            FROM scores sc JOIN exam_subjects es ON es.exam_id = sc.exam_id AND es.subject_id = sc.subject_id
            JOIN subjects sub ON sub.id = sc.subject_id
            WHERE sc.exam_id = %(exam_id)s AND sc.student_id = st.id
        ) marks
        WHERE st.status = 'active' {class_clause}
          AND (%(class_ids)s::int[] IS NULL OR st.class_id = ANY(%(class_ids)s))
          AND EXISTS (
              SELECT 1 FROM scores sc
              WHERE sc.exam_id = %(exam_id)s AND sc.student_id = st.id
          )
        ORDER BY st.class_id, st.student_no
        """,
        params,
    ).fetchall()
