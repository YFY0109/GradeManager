"""运行：GM_TEST_DSN=... uv run --group test python -m unittest discover -s tests。

数据库部分只使用当前连接的 pg_temp 命名空间，不加载业务数据。
"""

import datetime as dt
import gzip
import io
import json
import math
import os
import secrets
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import UUID
from zipfile import ZipFile

import openpyxl
import psycopg
from fastapi import HTTPException
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from pydantic import ValidationError
from starlette.requests import Request

ORIGIN = "https://grade.example.test"
os.environ.setdefault("GM_JWT_SECRET", secrets.token_urlsafe(32))
os.environ.setdefault("GM_PUBLIC_ORIGIN", ORIGIN)

from app import auth, request_security
from app.config import parse_origin, parse_trusted_proxies
from app.db import get_db
from app.export_config import FieldConfig, FullTemplate, StatsTemplate
from app.export_full import build_full_workbook
from app.login_audit import LoginFailureBuffer
from app.login_limits import AccountBackoff, SourceBudget
from app.main import app
from app.routers import export as export_router
from app.schemas import ExamCreate, ExamUpdate, LoginIn, ScoreBatch, ScoreItem, UserUpdate
from scripts.init_admin import initialize_admin
from scripts.maintain_db import archive_audit_batch, archive_cold_batch, purge_expired_sessions, verify_archive_schema
from scripts.publish_exams import publish_exams

PASSWORD = "sample password for fixtures"
ROOT = Path(__file__).resolve().parents[1]


def pid(value):
    return str(UUID(int=value))


class SecurityBoundaries(unittest.TestCase):
    @unittest.skipUnless(os.getenv("GM_TEST_DSN"), "GM_TEST_DSN 未设置")
    def test_pool_reuses_clean_connections(self):
        with patch("app.db.DSN", os.environ["GM_TEST_DSN"]), TestClient(app, base_url=ORIGIN):
            pool = app.state.db_pool
            with pool.connection() as conn:
                first = conn.info.backend_pid
            with self.assertRaises(ValueError), pool.connection() as conn:
                conn.execute("SELECT 1")
                raise ValueError("模拟请求中断")
            with pool.connection() as conn:
                self.assertEqual(conn.info.backend_pid, first)
                self.assertEqual(conn.execute("SELECT 1 AS n").fetchone()["n"], 1)
        self.assertTrue(pool.closed)

    def test_source_budget_is_bounded_and_expires(self):
        budget = SourceBudget(60, per_source=1, max_sources=2)
        with patch("app.login_limits.monotonic", return_value=10):
            self.assertTrue(budget.admit("a"))
            self.assertTrue(budget.admit("b"))
            self.assertFalse(budget.admit("b"))
            self.assertTrue(budget.admit("c"))
            self.assertEqual(list(budget.windows), ["b", "c"])
        with patch("app.login_limits.monotonic", return_value=71):
            self.assertTrue(budget.admit("b"))

    def test_account_backoff_is_bounded_and_does_not_extend_on_denial(self):
        backoff = AccountBackoff(max_accounts=2)
        with patch("app.login_limits.monotonic", return_value=10) as now:
            for delay in (0, 0, 1, 2, 4, 8, 16, 32, 64, 120, 120):
                self.assertTrue(backoff.begin(b"a"))
                self.assertFalse(backoff.begin(b"a"))
                backoff.finish(b"a", failed=True)
                if delay:
                    now.return_value += delay - 0.5
                    self.assertFalse(backoff.begin(b"a"))
                    now.return_value += 0.5
            now.return_value += 30 * 60
            self.assertTrue(backoff.begin(b"a"))
            backoff.finish(b"a", failed=True)
            self.assertEqual(backoff.failures[b"a"].count, 9)
            now.return_value += 64
            self.assertTrue(backoff.begin(b"a"))
            backoff.finish(b"a", failed=False)
            self.assertNotIn(b"a", backoff.failures)
            for key in (b"a", b"b", b"c"):
                self.assertTrue(backoff.begin(key))
                backoff.finish(key, failed=True)
            self.assertEqual(list(backoff.failures), [b"b", b"c"])

    def test_password_work_and_invalid_hash(self):
        with patch.object(auth, "_ph", wraps=auth._ph) as ph:
            self.assertFalse(auth.verify_password(None, PASSWORD))
            ph.verify.assert_called_once()
            self.assertFalse(auth.verify_password("invalid", PASSWORD))
        with auth._password_work(), auth._password_work(), self.assertRaises(HTTPException) as exc:
            auth.verify_password(None, PASSWORD)
        self.assertEqual(exc.exception.status_code, 429)

    def test_inputs(self):
        for mark in (math.nan, math.inf, -math.inf):
            with self.assertRaises(ValidationError):
                ScoreItem(student_public_id=pid(1), subject_public_id=pid(2), score=mark)
        item = ScoreItem(student_public_id=pid(1), subject_public_id=pid(2), score=None)
        with self.assertRaises(ValidationError):
            ScoreBatch(items=[item] * 5001)
        for model, fields in [
            (LoginIn, {"username": "a" * 65, "password": PASSWORD}),
            (UserUpdate, {"display_name": "a" * 101}), (FieldConfig, {"label": "a" * 101}),
            (ExamCreate, {"name": "a" * 101}), (ExamUpdate, {"name": "a" * 101}),
            (FullTemplate, {"title": "{unsupported}"}), (StatsTemplate, {"title": "{"}),
        ]:
            with self.subTest(model=model), self.assertRaises(ValidationError):
                model(**fields)

    def test_class_worksheet_names_are_legal_and_unique(self):
        prefix = '甲' * 31
        names = ['年级', 'A/B', 'a:b', prefix + '1', prefix + '2', "'", 'History', '😀' * 16]
        data = {
            'exam': {'name': '示例'}, 'subjects': [{'id': 1, 'name': '数学'}], 'score_map': {},
            'classes': [{'id': i, 'name': name} for i, name in enumerate(names, 1)],
            'students': [{'id': i, 'student_no': str(i), 'name': '示例', 'class_id': i, 'class_name': name}
                         for i, name in enumerate(names, 1)],
        }
        book = openpyxl.Workbook()
        titles = build_full_workbook(book, data, FullTemplate())
        self.assertEqual(titles, book.sheetnames)
        self.assertEqual(titles, ['年级', '年级 (2)', 'A_B', 'a_b (2)', prefix, prefix[:27] + ' (2)', '班级', 'History (2)', '😀' * 15])
        with io.BytesIO() as output:
            book.save(output)
        classes_only = openpyxl.Workbook()
        self.assertEqual(build_full_workbook(classes_only, data, FullTemplate(sheets={'grade': False})), classes_only.sheetnames)
        self.assertNotIn('Sheet', classes_only.sheetnames)

    def test_proxy_boundary(self):
        headers = [(b"x-forwarded-for", b"192.0.2.1, 198.51.100.3"), (b"x-forwarded-proto", b"https")]
        def request(peer):
            return Request({"type": "http", "scheme": "http", "headers": headers, "client": (peer, 80)})
        self.assertEqual(request_security.client_ip(request("127.0.0.1")), "198.51.100.3")
        self.assertTrue(request_security.is_https(request("127.0.0.1")))
        self.assertEqual(request_security.client_ip(request("192.0.2.9")), "192.0.2.9")
        self.assertFalse(request_security.is_https(request("192.0.2.9")))
        self.assertEqual([str(n) for n in parse_trusted_proxies("127.0.0.1, ::1,10.0.0.0/24")],
                         ["127.0.0.1/32", "::1/128", "10.0.0.0/24"])
        with self.assertRaisesRegex(RuntimeError, "GM_TRUSTED_PROXIES.*10.0.0.1/24"):
            parse_trusted_proxies("10.0.0.1/24")

    def test_production_host_and_origin_are_canonical(self):
        with patch.object(request_security, "DEVELOPMENT", False), patch.object(request_security, "PUBLIC_ORIGIN", parse_origin(ORIGIN)):
            client = TestClient(app, base_url=ORIGIN)
            for host in ("wrong.example.test", "grade.example.test:8443", "grade.example.test/path"):
                with self.subTest(host=host):
                    self.assertEqual(client.get("/health", headers={"Host": host}).status_code, 400)
            self.assertEqual(client.get("/health", headers={"Host": "GRADE.EXAMPLE.TEST:443"}).status_code, 200)
            self.assertEqual(client.get("/health", headers=[("Host", "grade.example.test")] * 2).status_code, 400)
            self.assertEqual(client.post("/api/auth/login", json={}, headers={"Origin": ORIGIN + "/path"}).status_code, 403)
            self.assertEqual(client.post("/api/auth/login", json={}, headers=[("Origin", ORIGIN)] * 2).status_code, 403)
            with TestClient(app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 40100)) as probe:
                self.assertEqual(probe.get("/health").status_code, 200)

    def test_container_proxy_preserves_public_port_and_requires_trusted_peer(self):
        origin = parse_origin("https://school.example.test:8443")
        proxies = parse_trusted_proxies("172.30.0.2/32")
        with patch.object(request_security, "DEVELOPMENT", False), patch.object(request_security, "PUBLIC_ORIGIN", origin), \
             patch.object(request_security, "TRUSTED_PROXIES", proxies):
            headers = {"X-Forwarded-Proto": "https"}
            base_url = "http://school.example.test:8443"
            with TestClient(app, base_url=base_url, client=("172.30.0.2", 40100)) as proxy:
                self.assertEqual(proxy.post("/api/auth/token", headers=headers, content="{}").status_code, 415)
                self.assertEqual(proxy.get("/health", headers={**headers, "Host": "school.example.test"}).status_code, 400)
            with TestClient(app, base_url=base_url, client=("172.30.0.3", 40100)) as direct:
                self.assertEqual(direct.post("/api/auth/token", headers=headers, content="{}").status_code, 403)

    def test_request_policy_before_database(self):
        with patch.object(request_security, "DEVELOPMENT", False):
            client = TestClient(app, base_url=ORIGIN)
            for path in ("/docs", "/redoc", "/openapi.json"):
                self.assertEqual(client.get(path).status_code, 404)
            client.cookies.set("gm_token", "fixture")
            for headers in ({}, {"Origin": ORIGIN + ":8888"}, {"Referer": "https://other.example.test/"}):
                result = client.post("/api/auth/logout", headers=headers)
                self.assertEqual(result.status_code, 403)
                self.assertEqual(result.headers["cache-control"], "no-store")
            with patch.object(request_security, "MAX_BODY_BYTES", 8):
                data = client.post("/api/auth/login", content=iter([b"12345", b"67890"]), headers={"Origin": ORIGIN})
                self.assertEqual(data.status_code, 413)
            self.assertEqual(client.get("http://grade.example.test/api/exams").status_code, 403)
            for header in ("content-security-policy", "strict-transport-security", "x-frame-options", "x-content-type-options", "referrer-policy"):
                self.assertIn(header, client.get("/health").headers)

    def test_token_requires_json_before_database(self):
        client = TestClient(app, base_url=ORIGIN)
        for headers in ({}, {"content-type": "text/plain"}, {"content-type": "application/x-www-form-urlencoded"}):
            with self.subTest(headers=headers):
                self.assertEqual(client.post("/api/auth/token", content=b"{}", headers=headers).status_code, 415)
        client.cookies.set("gm_token", "fixture")
        self.assertEqual(client.post("/api/auth/token", json={}).status_code, 403)


@unittest.skipUnless(os.getenv("GM_TEST_DSN"), "GM_TEST_DSN 未设置")
class PostgresSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = auth.hash_password(PASSWORD)

    def setUp(self):
        self.conn = psycopg.connect(os.environ["GM_TEST_DSN"], row_factory=dict_row)
        self.addCleanup(self.conn.close)
        self.conn.execute("SET search_path TO pg_temp, pg_catalog")
        db_dir = ROOT / "db"
        for migration in [db_dir / "schema.sql", *sorted(db_dir.glob("[0-9]*.sql"))]:
            ddl = migration.read_text().replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE IF NOT EXISTS")
            self.conn.execute(ddl)
        self.assertTrue(self.conn.execute("SELECT to_regclass('users') = to_regclass('pg_temp.users') AS isolated").fetchone()["isolated"])
        self.conn.execute("""
            INSERT INTO classes(name) VALUES ('A'), ('B');
            INSERT INTO subjects(name, full_score) VALUES ('=样例科目', 100), ('历史', 100);
            INSERT INTO students(student_no, name, class_id) VALUES ('001', '=甲', 1), ('002', '其他班学生', 2);
            INSERT INTO exams(name, exam_type, status) VALUES ('示例/考试', 'midterm', 'published'),
              ('草稿', 'midterm', 'draft'), ('不可见', 'weekly', 'published');
            INSERT INTO exam_subjects(exam_id, subject_id, full_score) VALUES (1,1,100), (1,2,100), (2,1,100), (3,2,100);
            INSERT INTO scores(exam_id, student_id, subject_id, score) VALUES (1,1,1,0), (1,1,2,80),
              (1,2,1,100), (1,2,2,NULL), (2,1,1,NULL), (3,2,2,100);
        """)
        self.users = {}
        for username, role in (("root-fixture", "admin"), ("reader", "viewer"), ("head", "head_teacher"), ("writer", "teacher"), ("scoped", None), ("manager", None), ("peer", None)):
            self.users[username] = self.conn.execute(
                "INSERT INTO users(username, role, password_hash) VALUES (%s,%s,%s) RETURNING id, public_id",
                (username, role, self.password_hash),
            ).fetchone()
        self.conn.execute("INSERT INTO user_classes SELECT id,1 FROM users WHERE role IS DISTINCT FROM 'admin'")
        self.conn.execute("INSERT INTO user_subjects SELECT id,1 FROM users WHERE role IS DISTINCT FROM 'admin'")
        self.conn.execute("UPDATE users SET permissions = %s WHERE username = 'scoped'", ('{"report_grade":true,"view_stats":true,"view_total":true,"view_subject":true,"export":true}',))
        self.conn.execute("UPDATE users SET permissions = %s WHERE username IN ('manager','peer')", ('{"manage_users":true}',))
        self.exams = self.ids("exams")
        self.classes = self.ids("classes")
        self.subjects = self.ids("subjects")
        self.students = self.ids("students")
        self.conn.commit()

        def transactional_db():
            try:
                yield self.conn
                self.conn.commit()
            except BaseException:
                self.conn.rollback()
                raise

        app.dependency_overrides[get_db] = transactional_db
        self.addCleanup(app.dependency_overrides.pop, get_db)
        self.client = TestClient(app, base_url=ORIGIN, client=("192.0.2.8", 40100))
        self.addCleanup(self.client.close)
        self.enterContext(patch("app.request_security.login_attempts", SourceBudget(60, 600, 4096)))
        self.enterContext(patch("app.routers.auth.account_backoff", AccountBackoff()))
        self.enterContext(patch("app.auth.reauth_backoff", AccountBackoff()))

    def ids(self, table):
        return [str(row["public_id"]) for row in self.conn.execute(f"SELECT public_id FROM {table} ORDER BY id")]

    def as_user(self, name):
        self.client.headers["Authorization"] = "Bearer " + auth.create_token(self.users[name]["id"], name, "", 0)

    def test_login_budget_cookie_bearer_and_revocation(self):
        self.conn.execute("UPDATE users SET locked_until=now()+interval '1 hour' WHERE username='reader'")
        self.conn.commit()
        for username in ("unknown", "reader"):
            failure = self.client.post("/api/auth/login", json={"username": username, "password": "wrong"}, headers={"Origin": ORIGIN})
            self.assertEqual((failure.status_code, failure.json()["detail"]), (401, "用户名或密码错误"))
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM audit_logs").fetchone()["n"], 2)
        other = self.client.post("/api/auth/token", json={"username":"reader", "password":PASSWORD}, headers={"Content-Type":"application/json; charset=utf-8"})
        self.assertEqual(other.status_code, 200)
        self.assertNotIn("set-cookie", other.headers)
        login = self.client.post("/api/auth/login", json={"username":"reader", "password":PASSWORD}, headers={"Origin":ORIGIN})
        self.assertEqual(login.status_code, 200)
        self.assertNotIn("access_token", login.json())
        self.assertIn("Secure", login.headers["set-cookie"])
        cookie = self.client.cookies.get("gm_token")
        self.assertEqual(self.client.get("/api/auth/me").status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout", headers={"Referer":ORIGIN + '/profile'}).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization":"Bearer " + cookie}).status_code, 401)
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization":"Bearer " + other.json()['access_token']}).status_code, 200)
        with patch("app.request_security.login_attempts", SourceBudget(60, 0, 1)):
            limited = self.client.post("/api/auth/token", json={"username":"reader", "password":PASSWORD})
            self.assertEqual(limited.status_code, 429)
            self.assertIn("retry-after", limited.headers)

    def test_shared_device_cookie_and_jwt_use_the_shorter_lifetime(self):
        for configured, chosen in ((240, 30), (15, 15)):
            with patch("app.routers.auth.JWT_EXPIRE_MINUTES", configured):
                login = self.client.post("/api/auth/login", headers={"Origin": ORIGIN}, json={
                    "username": "reader", "password": PASSWORD, "shared_device": True,
                }).raise_for_status()
            token = auth.decode_token(self.client.cookies.get(auth.COOKIE_NAME))
            self.assertEqual(token["exp"] - token["iat"], chosen * 60)
            self.assertIn(f"Max-Age={chosen * 60}", login.headers["set-cookie"])

    def test_login_failure_counts_survive_other_accounts_and_sources(self):
        other = TestClient(app, base_url=ORIGIN, client=("198.51.100.3", 40100))
        self.addCleanup(other.close)
        with patch("app.routers.auth.verify_password", return_value=False) as verify, patch("app.login_limits.monotonic", return_value=100):
            names = ("reader", "reader", "reader", "random-a", "random-b", "random-c", "reader", "writer")
            for client, username in zip((self.client, other) * 4, names):
                failure = client.post("/api/auth/token", json={"username": username, "password": "wrong"})
                self.assertEqual((failure.status_code, failure.json()["detail"]), (401, "用户名或密码错误"))
            self.assertEqual(verify.call_count, 4)
        with patch("app.routers.auth.verify_password", side_effect=auth.PasswordWorkBusy()):
            busy = self.client.post("/api/auth/token", json={"username": "writer", "password": "wrong"})
            self.assertEqual(busy.status_code, 429)
        rows = self.conn.execute("SELECT record_id, actor, new_value FROM audit_logs WHERE action='auth.login.failed'").fetchall()
        self.assertEqual({row['actor'] for row in rows}, {'auth'})
        self.assertEqual({row['record_id']: (row['new_value']['count'], row['new_value']['throttled']) for row in rows}, {
            str(self.users['reader']['id']): (4, 1), str(self.users['writer']['id']): (2, 1), None: (3, 0),
        })

    def test_unverified_login_failures_are_batched_and_retried_after_failed_flush(self):
        buffer = LoginFailureBuffer()
        app.state.login_failures = buffer
        self.addCleanup(delattr, app.state, "login_failures")
        for name in ("missing-a", "reader", "missing-b"):
            response = self.client.post("/api/auth/token", json={"username": name, "password": "wrong"})
            self.assertEqual(response.status_code, 401)
        known = str(self.users["reader"]["id"])
        self.assertEqual(self.conn.execute("SELECT record_id FROM audit_logs").fetchone()["record_id"], known)
        self.conn.commit()

        @contextmanager
        def transaction(fail=False):
            with self.conn.transaction():
                yield self.conn
                if fail:
                    raise psycopg.OperationalError("synthetic failed commit")

        with self.assertRaises(psycopg.OperationalError):
            buffer.flush(lambda: transaction(fail=True))
        buffer.flush(transaction)
        buffer.flush(transaction)
        rows = self.conn.execute("SELECT record_id, new_value FROM audit_logs").fetchall()
        self.assertEqual({row["record_id"]: row["new_value"]["count"] for row in rows}, {known: 1, None: 2})

    def test_maintenance_removes_only_expired_revocations(self):
        self.conn.execute("INSERT INTO revoked_sessions VALUES (%s, now() - interval '1 minute'), (%s, now() + interval '1 minute')",
                          (b"expired", b"still-revoked"))
        self.assertEqual(purge_expired_sessions(self.conn), 1)
        self.assertEqual(purge_expired_sessions(self.conn), 0)
        self.assertEqual(self.conn.execute("SELECT digest FROM revoked_sessions").fetchone()["digest"], b"still-revoked")

    def test_audit_archive_moves_complete_events_once(self):
        self.conn.execute("""
            INSERT INTO audit_logs(actor, action, table_name, old_value, new_value, created_at) VALUES
                ('fixture', 'score.update', 'scores', '{"score":1}', '{"score":2}', now() - interval '100 days'),
                ('fixture', 'export.download', 'exports', NULL, '{"kind":"full"}', now() - interval '91 days'),
                ('fixture', 'export.download', 'exports', NULL, '{"kind":"stats"}', now());
        """)
        old_rows = self.conn.execute("SELECT * FROM audit_logs ORDER BY id LIMIT 2").fetchall()
        self.assertEqual(archive_audit_batch(self.conn, 90, limit=1), 1)
        self.assertEqual(archive_audit_batch(self.conn, 90), 1)
        self.assertEqual(archive_audit_batch(self.conn, 90), 0)
        self.assertEqual(self.conn.execute("SELECT * FROM audit_logs_archive ORDER BY id").fetchall(), old_rows)
        self.assertEqual(self.conn.execute("SELECT new_value FROM audit_logs").fetchone()["new_value"], {"kind": "stats"})

    def test_archive_schema_reports_missing_rollup_columns_and_can_be_repaired(self):
        self.conn.execute("ALTER TABLE pg_temp.audit_logs_archive DROP COLUMN login_key")
        with self.assertRaisesRegex(RuntimeError, "db/007.*db/008"):
            verify_archive_schema(self.conn)
        migration = (ROOT / "db" / "008_audit_archive.sql").read_text()
        migration = migration.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE IF NOT EXISTS")
        self.conn.execute(migration)
        verify_archive_schema(self.conn)
        with self.assertRaisesRegex(psycopg.errors.RaiseException, "007_login_audit_rollups"), self.conn.transaction():
            self.conn.execute("ALTER TABLE pg_temp.audit_logs DROP COLUMN login_hour")
            self.conn.execute(migration)
        verify_archive_schema(self.conn)

    def test_cold_archive_writes_private_files_and_recovers_after_transaction_rollback(self):
        self.conn.execute("""
            INSERT INTO audit_logs_archive(id, actor, action, table_name, new_value, created_at) VALUES
                (10, 'fixture', 'score.update', 'scores', '{"score":1}', now() - interval '400 days'),
                (20, 'fixture', 'export.download', 'exports', '{"kind":"stats"}', now() - interval '91 days');
        """)
        self.conn.commit()
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=365)
        with tempfile.TemporaryDirectory() as dest:
            directory = Path(dest)
            with self.assertRaises(ValueError), self.conn.transaction():
                self.assertEqual(archive_cold_batch(self.conn, cutoff, directory), 1)
                raise ValueError("synthetic rollback after file publication")
            self.assertEqual(archive_cold_batch(self.conn, cutoff, directory), 1)
            self.assertEqual(archive_cold_batch(self.conn, cutoff, directory), 0)
            file, = directory.glob("*.jsonl.gz")
            self.assertEqual(file.stat().st_mode & 0o077, 0)
            with gzip.open(file, "rt", encoding="utf-8") as source:
                event, = map(json.loads, source)
            self.assertEqual((event["id"], event["new_value"]), (10, {"score": 1}))
        self.assertEqual(self.conn.execute("SELECT id FROM audit_logs_archive").fetchone()["id"], 20)

    def test_audit_list_requires_permission_and_paginates(self):
        self.conn.execute("""
            INSERT INTO audit_logs(actor, action, table_name, new_value) VALUES
                ('fixture', 'export.download', 'exports', '{"kind":"full"}'),
                ('fixture', 'export.download', 'exports', '{"kind":"stats"}'),
                ('other', 'export.download', 'exports', '{"kind":"full"}');
        """)
        self.conn.commit()
        self.as_user("reader")
        self.assertEqual(self.client.get("/api/audit-logs").status_code, 403)
        self.as_user("root-fixture")
        response = self.client.get("/api/audit-logs", params={
            "actor": "fixture", "action": "export.download", "limit": 1, "offset": 1,
        })
        response.raise_for_status()
        self.assertEqual(response.json()["total"], 2)
        self.assertEqual([row["new_value"] for row in response.json()["items"]], [{"kind": "full"}])

    def test_audit_context_resolves_historical_names_within_the_data_boundary(self):
        self.conn.execute("""
            INSERT INTO audit_logs(actor, action, table_name, record_id, old_value, new_value) VALUES
                ('fixture', 'score.update', 'scores', 'exam=1;student=1;subject=1', '{"score":0}', NULL),
                ('fixture', 'score.create', 'scores', NULL, NULL, '{"exam_id":true,"student_id":"9999999999","subject_id":-1}'),
                ('fixture', 'user.password_reset', 'users', %s, NULL, NULL),
                ('fixture', 'export.download', 'exports', '1', NULL, jsonb_build_object(
                    'kind', 'class_rank', 'class_public_id', %s::text, 'subject_public_id', %s::text));
        """, (str(self.users['reader']['id']), self.classes[0], self.subjects[1]))
        self.conn.commit()
        self.as_user("root-fixture")
        path = "/api/audit-logs"
        raw = self.client.get(path).raise_for_status().json()["items"]
        rows = self.client.get(path, params={"include_context": True}).raise_for_status().json()["items"]
        self.assertEqual([row.get("context") for row in rows], [
            {"exam": "示例/考试", "class": "A", "subject": "历史"},
            {"username": "reader"},
            None,
            {"exam": "示例/考试", "student": "=甲", "class": "A", "subject": "=样例科目"},
        ])
        self.assertEqual([{k: v for k, v in row.items() if k != "context"} for row in rows], raw)
        self.assertEqual(raw[-1]["old_value"], {"score": 0})
        self.assertIsNone(raw[-1]["new_value"])

        self.conn.execute("UPDATE users SET permissions = '{\"view_audit\":true}' WHERE username = 'reader'")
        self.conn.commit()
        self.as_user("reader")
        limited = self.client.get(path, params={"include_context": True}).raise_for_status().json()
        self.assertEqual(limited["items"], [row for row in raw if row["id"] != raw[2]["id"]])

    def test_score_audit_filters_class_subject_and_draft_before_pagination(self):
        self.conn.execute("""
            UPDATE users SET permissions = '{"view_audit":true}' WHERE username = 'writer';
            INSERT INTO audit_logs(actor, action, table_name, record_id, old_value, new_value) VALUES
                ('fixture', 'score.update', 'scores', 'exam=1;student=1;subject=1', '{"score":0}', NULL),
                ('fixture', 'score.create', 'scores', NULL, NULL, '{"exam_id":1,"student_id":1,"subject_id":1,"score":10}'),
                ('fixture', 'score.create', 'scores', 'exam=1;student=2;subject=1', NULL, '{"score":99}'),
                ('fixture', 'score.create', 'scores', 'exam=1;student=1;subject=2', NULL, '{"score":98}'),
                ('fixture', 'score.update', 'scores', 'exam=1;student=1;subject=1', '{"student_id":2,"score":97}', NULL),
                ('fixture', 'score.create', 'scores', NULL, NULL, '{"exam_id":"999999999999","student_id":1,"subject_id":1,"score":96}'),
                ('fixture', 'score.create', 'scores', 'exam=2;student=1;subject=1', NULL, '{"score":95}');
            UPDATE users SET permissions = permissions || '{"enter_scores":false}' WHERE username = 'writer';
        """)
        self.conn.commit()
        self.as_user("writer")
        for path in ("/api/audit-logs", "/api/audit-logs/scores"):
            page = self.client.get(path, params={"limit": 1, "offset": 1}).raise_for_status().json()
            self.assertEqual(page["total"], 2)
            self.assertEqual([row["old_value"] for row in page["items"]], [{"score": 0}])
        history = "/api/audit-logs/scores"
        outside = self.client.get(history, params={"student_pid": self.students[1]}).raise_for_status().json()
        self.assertEqual(outside["total"], 0)
        inside = self.client.get(history, params={"exam_pid": self.exams[0]}).raise_for_status().json()
        self.assertEqual(inside["total"], 2)
        self.as_user("root-fixture")
        self.assertEqual(self.client.get(history).raise_for_status().json()["total"], 7)

    def test_reset_hierarchy_and_forced_change(self):
        self.as_user("manager")
        for target in ("peer", "root-fixture", "manager"):
            status = self.client.patch(f"/api/users/{self.users[target]['public_id']}", json={"password":"temporary secret", "confirm_password":PASSWORD}).status_code
            self.assertEqual(status, 403, target)
        self.as_user("root-fixture")
        url = f"/api/users/{self.users['reader']['public_id']}"
        self.assertEqual(self.client.patch(url, json={"password":"temporary secret"}).status_code, 403)
        changed = self.client.patch(url, json={"password":"temporary secret", "confirm_password":PASSWORD})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertTrue(changed.json()["must_change_password"])
        self.assertEqual(self.client.patch(url, json={"must_change_password":False}).status_code, 400)
        audit = self.conn.execute("SELECT new_value FROM audit_logs WHERE action='user.password_reset'").fetchone()
        self.assertNotIn("password", audit["new_value"])
        self.assertNotIn("confirm_password", audit["new_value"])
        del self.client.headers["Authorization"]
        self.client.post("/api/auth/login", json={"username":"reader", "password":"temporary secret"}, headers={"Origin":ORIGIN}).raise_for_status()
        self.assertTrue(self.client.get("/api/auth/me").json()["must_change_password"])
        self.assertEqual(self.client.get("/api/exams").status_code, 403)
        self.client.post("/api/auth/change-password", json={"old_password":"temporary secret", "new_password":"updated secret"}, headers={"Origin":ORIGIN}).raise_for_status()
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)
        self.client.post("/api/auth/login", json={"username":"reader", "password":"updated secret"}, headers={"Origin":ORIGIN}).raise_for_status()
        self.assertEqual(self.client.get("/api/exams").status_code, 200)

    def test_management_writes_recheck_stale_permissions_and_alert_on_privileged_role_creation(self):
        role = {"code": "review_fixture", "name": "测试角色", "permissions": {"view_audit": True}}
        stale_actor = {
            "id": self.users["manager"]["id"], "role": "admin",
            "permissions": {}, "must_change_password": False,
        }
        writes = (
            ("POST", "/api/roles", role),
            ("PATCH", f"/api/exams/{self.exams[0]}", {"status": "draft"}),
            ("PATCH", f"/api/subjects/{self.subjects[0]}", {"full_score": 90}),
            ("PUT", "/api/config/export/full", {}),
            ("PUT", "/api/config/stats", {}),
        )
        with patch.dict(app.dependency_overrides, {auth.current_user: lambda: stale_actor}):
            for method, path, body in writes:
                self.assertEqual(self.client.request(method, path, json=body).status_code, 403, path)
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM audit_logs").fetchone()["n"], 0)

        self.as_user("root-fixture")
        with self.assertLogs("grademanager.admin", level="WARNING") as alerts:
            self.client.post("/api/roles", json=role).raise_for_status()
        self.assertIn("role.create", alerts.output[0])
        self.assertEqual(self.conn.execute("SELECT action FROM audit_logs").fetchone()["action"], "role.create")

    def test_operator_and_personal_reverification_share_account_backoff(self):
        self.as_user("root-fixture")
        target = f"/api/users/{self.users['reader']['public_id']}"
        with patch("app.login_limits.monotonic", return_value=100) as clock:
            wrong = self.client.patch(target, json={"password": "temporary secret", "confirm_password": "wrong"})
            self.assertEqual(wrong.status_code, 403)
            wrong = self.client.patch("/api/roles/admin", json={"permissions": {"manage_users": True}, "confirm_password": "wrong"})
            self.assertEqual(wrong.status_code, 403)
            wrong = self.client.post("/api/auth/change-password", json={"old_password": "wrong", "new_password": "new example password"})
            self.assertEqual(wrong.status_code, 400)
            reset = {"password": "temporary secret", "confirm_password": PASSWORD}
            with patch("app.auth.verify_password") as verify:
                blocked = self.client.patch(target, json=reset)
                self.assertEqual(blocked.status_code, 429)
                self.assertEqual(blocked.headers["retry-after"], "1")
                verify.assert_not_called()
            clock.return_value = 101
            self.client.patch(target, json=reset).raise_for_status()

    def test_administrator_handover_requires_reverification_and_keeps_last_admin(self):
        self.as_user("root-fixture")
        role_path = "/api/roles/admin"
        permissions = self.client.get("/api/roles").json()[0]["permissions"]
        drop_management = {"permissions": {**permissions, "manage_users": False}}
        self.assertEqual(self.client.patch(role_path, json=drop_management).status_code, 403)
        drop_management["confirm_password"] = PASSWORD
        self.assertEqual(self.client.patch(role_path, json=drop_management).status_code, 409)
        self.assertTrue(self.client.get("/api/roles").json()[0]["permissions"]["manage_users"])

        create = {"username": "second-admin", "role_codes": ["admin"], "password": PASSWORD}
        self.assertEqual(self.client.post("/api/users", json=create).status_code, 403)
        with self.assertLogs("grademanager.admin", level="WARNING") as alerts:
            response = self.client.post("/api/users", json={**create, "confirm_password": PASSWORD})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("user.admin_create", alerts.output[0])
        target = f"/api/users/{response.json()['public_id']}"
        self.assertEqual(self.client.delete(target).status_code, 403)
        self.assertEqual(self.client.patch(target, json={"status": "disabled", "confirm_password": "wrong"}).status_code, 403)
        self.assertTrue(self.client.request("DELETE", target, json={"confirm_password": PASSWORD}).raise_for_status().json()["ok"])
        self.assertEqual(self.conn.execute("SELECT status FROM users WHERE username='second-admin'").fetchone()["status"], "disabled")
        self.assertEqual(self.client.patch(target, json={"status": "active", "password": "new temporary secret",
                                                        "confirm_password": PASSWORD}).json()["must_change_password"], True)
        rows = self.conn.execute("SELECT action, new_value FROM audit_logs ORDER BY id").fetchall()
        self.assertEqual([row["action"] for row in rows], ["user.admin_create", "user.admin_update", "user.password_reset"])
        for row in rows:
            self.assertNotIn("confirm_password", row["new_value"])
            self.assertNotIn("password", row["new_value"])
        self.client.delete(f"/api/users/{self.users['reader']['public_id']}").raise_for_status()
        self.assertEqual(self.conn.execute("SELECT action FROM audit_logs ORDER BY id DESC LIMIT 1").fetchone()["action"], "user.disable")

    def test_bootstrap_and_break_glass(self):
        password = "temporary credential for synthetic recovery"
        with self.assertRaisesRegex(ValueError, "--recover"):
            initialize_admin(self.conn, "new-admin", password, operator="fixture")
        with self.assertRaisesRegex(ValueError, "只能恢复现有管理员"):
            initialize_admin(self.conn, "reader", password, operator="fixture", reason="drill")
        self.conn.execute("UPDATE users SET status = 'disabled', permissions = '{\"manage_users\":false}' WHERE username = 'root-fixture'")
        initialize_admin(self.conn, "root-fixture", password, operator="fixture", reason="drill")
        self.conn.commit()
        self.as_user("root-fixture")
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)
        del self.client.headers["Authorization"]
        self.client.post("/api/auth/login", json={"username": "root-fixture", "password": password}, headers={"Origin": ORIGIN}).raise_for_status()
        self.assertEqual(self.client.get("/api/users").status_code, 403)
        self.client.post("/api/auth/change-password", json={"old_password": password, "new_password": PASSWORD}, headers={"Origin": ORIGIN}).raise_for_status()
        self.client.post("/api/auth/login", json={"username": "root-fixture", "password": PASSWORD}, headers={"Origin": ORIGIN}).raise_for_status()
        self.assertEqual(self.client.get("/api/users").status_code, 200)
        audit = self.conn.execute("SELECT new_value FROM audit_logs WHERE action = 'user.admin_recover'").fetchone()
        self.assertEqual(audit["new_value"]["reason"], "drill")

        self.conn.execute("DELETE FROM pg_temp.users WHERE username = 'root-fixture'")
        with self.assertRaises(ValueError):
            initialize_admin(self.conn, "new-admin", "x" * 20, operator="fixture")
        new_id = initialize_admin(self.conn, "new-admin", password, operator="fixture")
        row = self.conn.execute("SELECT must_change_password FROM users WHERE id = %s", (new_id,)).fetchone()
        self.assertTrue(row["must_change_password"])

    def test_exam_scope_and_publication(self):
        self.as_user("scoped")
        self.assertEqual([exam['public_id'] for exam in self.client.get('/api/exams').json()], self.exams[:1])
        url = f"/api/exams/{self.exams[0]}"
        details = self.client.get(url).json()
        self.assertEqual([subject['public_id'] for subject in details['subjects']], self.subjects[:1])
        self.assertFalse(details['subjects_complete'])
        roster = self.client.get(url + '/students').json()
        self.assertEqual([row['public_id'] for row in roster], self.students[:1])
        for suffix in ('', '/students', '/stats', '/overview', '/rankings/total', '/export.xlsx'):
            self.assertEqual(self.client.get(f"/api/exams/{self.exams[1]}{suffix}").status_code, 404)
        self.as_user("writer")
        self.assertIn(self.exams[1], [exam['public_id'] for exam in self.client.get('/api/exams').json()])
        self.as_user("root-fixture")
        self.client.patch(f"/api/exams/{self.exams[1]}", json={"status":"published"}).raise_for_status()
        self.as_user("scoped")
        self.assertEqual(self.client.get(f"/api/exams/{self.exams[1]}").status_code, 200)

    def test_bulk_publication_is_explicit_and_respects_read_only_visibility(self):
        untouched = self.conn.execute("INSERT INTO exams (name, exam_type) VALUES ('仍在录入', 'midterm') RETURNING public_id").fetchone()["public_id"]
        self.conn.execute("UPDATE users SET permissions = '{\"enter_scores\":false}' WHERE username = 'head'")
        self.conn.commit()
        selected = UUID(self.exams[1])
        preview = publish_exams(self.conn, [], apply=False, actor="fixture")
        self.assertEqual([(row["public_id"], row["status"]) for row in preview], [(selected, "draft"), (untouched, "draft")])
        with self.assertRaises(ValueError):
            publish_exams(self.conn, [selected, UUID(int=0)], apply=True, actor="fixture")
        for user in ("head", "reader"):
            self.as_user(user)
            self.assertNotIn(self.exams[1], [row["public_id"] for row in self.client.get("/api/exams").json()])
        self.assertTrue(publish_exams(self.conn, [selected], apply=True, actor="fixture")[0]["changed"])
        self.assertNotIn("changed", publish_exams(self.conn, [selected], apply=True, actor="fixture")[0])
        self.assertEqual(publish_exams(self.conn, [], apply=False, actor="fixture")[0]["public_id"], untouched)
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM audit_logs WHERE action='exam.update'").fetchone()["n"], 1)
        self.conn.commit()
        for user in ("head", "reader"):
            self.as_user(user)
            self.assertIn(self.exams[1], [row["public_id"] for row in self.client.get("/api/exams").json()])
            self.assertEqual(self.client.get(f"/api/exams/{selected}/overview", params={"class_pid": self.classes[0]}).status_code, 200)
            self.assertEqual(self.client.get(f"/api/exams/{selected}/overview", params={"class_pid": self.classes[1]}).status_code, 403)

    def test_scoped_aggregates(self):
        self.conn.execute("UPDATE users SET permissions = permissions || '{\"rank\":true,\"rank_grade\":true,\"rank_class\":true}' WHERE username = 'scoped'")
        self.conn.commit()
        self.as_user("scoped")
        url = f"/api/exams/{self.exams[0]}"
        data = self.client.get(url + '/overview').json()
        self.assertEqual([row['class'] for row in data['classes']], ['A'])
        self.assertEqual(data['students'], 1)
        self.assertEqual(data['subjects'][0]['avg'], 0)
        self.assertEqual(data['absentees'], [])
        self.assertIsNone(data['total'])
        self.assertIsNone(data['full_total'])
        self.assertIsNone(data['classes'][0]['complete'])
        self.assertIsNone(data['classes'][0]['total_rank'])
        self.assertEqual(data['analytics']['critical']['total'], [])
        self.assertIsNone(data['subjects'][0]['above_avg_rate'])
        for line in data['analytics']['cutoffs']['lines']:
            self.assertEqual([row['class'] for row in line['classes']], ['A'])
            self.assertIsNone(line['total'])
            self.assertIsNone(line['classes'][0]['eligible'])
            self.assertIsNone(line['classes'][0]['contribution_rate'])
        stats = self.client.get(url + '/stats').json()
        self.assertEqual(stats['grade']['subject_avg'], {'=样例科目':0.0})
        self.assertIsNone(stats['full_total'])
        self.assertIsNone(stats['grade']['total_avg'])
        self.assertIsNone(self.client.get(url + '/students').json()[0]['total_score'])
        for path in ('/rankings/total', f'/rankings/classes/{self.classes[0]}/total', '/export.xlsx', '/export.xlsx?kind=full'):
            self.assertEqual(self.client.get(url + path).status_code, 403)
        self.assertEqual(self.client.get(url + f'/rankings/subjects/{self.subjects[0]}').status_code, 200)
        response = self.client.get(url + '/export.xlsx', params={'kind': 'stats'})
        response.raise_for_status()
        workbook = openpyxl.load_workbook(io.BytesIO(response.content), read_only=True)
        self.assertIsNone(workbook['年级统计']['B4'].value)
        self.assertNotIn('历史', [cell[0] for cell in workbook['年级统计'].values])
        workbook.close()
        self.as_user("reader")
        local = self.client.get(url + '/overview', params={'class_pid':self.classes[0]}).json()
        self.assertEqual(local['advantages']['z_scores'], {})
        self.assertIsNone(local['analytics']['rank_bands'])
        ranks = self.client.get(url + f'/rankings/classes/{self.classes[0]}/total').json()
        self.assertIsNone(ranks[0]['grade_rank'])
        self.assertEqual(ranks[0]['value'], 80)

    def test_scores_and_workbooks(self):
        self.as_user("root-fixture")
        url = f"/api/exams/{self.exams[0]}"
        item = {"student_public_id":self.students[0], "subject_public_id":self.subjects[0]}
        response = self.client.post(url + '/scores', json={'items':[{**item,'score':20}, {**item,'score':30}]})
        self.assertEqual(response.json(), {'saved':1, 'changed':1})
        with self.assertRaises(psycopg.errors.CheckViolation), self.conn.transaction():
            self.conn.execute("UPDATE pg_temp.scores SET score = 'NaN'::numeric")
        self.conn.execute("INSERT INTO app_config(key,value) VALUES ('export.stats.template', %s::jsonb)", ('{"title":"={exam_name}"}',))
        self.conn.commit()
        for kind in ('full', 'grade_rank', 'class_rank', 'stats'):
            params = {'kind':kind}
            if kind == 'class_rank':
                params['class_pid'] = self.classes[0]
            response = self.client.get(url + '/export.xlsx', params=params)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(int(response.headers['content-length']), len(response.content))
            if kind == 'full':
                self.assertIn('%2F', response.headers['content-disposition'])
            with ZipFile(io.BytesIO(response.content)) as archive:
                for name in archive.namelist():
                    if name.startswith('xl/worksheets/'):
                        self.assertNotIn(b'<f>', archive.read(name))
            workbook = openpyxl.load_workbook(io.BytesIO(response.content))
            cells = [cell for sheet in workbook for row in sheet for cell in row]
            self.assertTrue(any(cell.data_type == 's' and str(cell.value).startswith('=') for cell in cells))
            self.assertFalse(any(cell.data_type == 'f' for cell in cells))
            workbook.close()

    def test_exports_enforce_dataset_workbook_and_concurrency_limits(self):
        self.as_user("root-fixture")
        path = f"/api/exams/{self.exams[0]}/export.xlsx"
        with patch.object(export_router, "MAX_EXPORT_SCORE_ROWS", 1):
            self.assertEqual(self.client.get(path, params={"kind": "full"}).status_code, 413)
        with patch("app.xlsx_style.MAX_WORKBOOK_CELLS", 1):
            for kind in ("full", "stats", "grade_rank"):
                with self.subTest(kind=kind):
                    self.assertEqual(self.client.get(path, params={"kind": kind}).status_code, 413)
        export_router._export_slots.acquire()
        try:
            busy = self.client.get(path)
            self.assertEqual(busy.status_code, 429)
            self.assertIn("retry-after", busy.headers)
        finally:
            export_router._export_slots.release()
        self.assertEqual(self.client.get(path).status_code, 200)
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM audit_logs WHERE action = 'export.download'").fetchone()["n"], 1)
