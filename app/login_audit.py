"""即时提交真实密码校验失败；合并无需哈希的登录失败。"""

import asyncio
import datetime as dt
import logging
from dataclasses import dataclass, replace
from threading import Lock

import psycopg
from psycopg.types.json import Jsonb


@dataclass(frozen=True)
class LoginFailure:
    key: bytes
    record_id: str | None
    ip: str
    first_seen: dt.datetime
    last_seen: dt.datetime
    count: int = 1
    throttled: int = 0

    @property
    def hour(self) -> dt.datetime:
        return self.first_seen.replace(minute=0, second=0, microsecond=0)


def write_login_failures(conn, failures) -> None:
    records = [
        {"key": item.key.hex(), "record_id": item.record_id, "ip": item.ip,
         "hour": item.hour.isoformat(), "first_seen": item.first_seen.isoformat(),
         "last_seen": item.last_seen.isoformat(), "attempts": item.count, "throttled": item.throttled}
        for item in failures
    ]
    conn.execute(
        """
        INSERT INTO audit_logs (actor, action, table_name, record_id, new_value, login_hour, login_key, created_at)
        SELECT 'auth', 'auth.login.failed', 'users', item.record_id,
               jsonb_build_object('count', item.attempts, 'throttled', item.throttled,
                                  'ip', item.ip, 'last_seen', item.last_seen),
               item.hour, decode(item.key, 'hex'), item.first_seen
        FROM jsonb_to_recordset(%s) AS item(key text, record_id text, ip text, hour timestamptz,
            first_seen timestamptz, last_seen timestamptz, attempts bigint, throttled bigint)
        ON CONFLICT (login_hour, login_key) WHERE action = 'auth.login.failed' AND login_hour IS NOT NULL
        DO UPDATE SET created_at = least(audit_logs.created_at, EXCLUDED.created_at),
            new_value = jsonb_build_object(
                'count', (audit_logs.new_value->>'count')::bigint + (EXCLUDED.new_value->>'count')::bigint,
                'throttled', (audit_logs.new_value->>'throttled')::bigint + (EXCLUDED.new_value->>'throttled')::bigint,
                'ip', CASE WHEN (audit_logs.new_value->>'last_seen')::timestamptz > (EXCLUDED.new_value->>'last_seen')::timestamptz
                           THEN audit_logs.new_value->>'ip' ELSE EXCLUDED.new_value->>'ip' END,
                'last_seen', greatest((audit_logs.new_value->>'last_seen')::timestamptz,
                                      (EXCLUDED.new_value->>'last_seen')::timestamptz)
            )
        """, (Jsonb(records),),
    )


class LoginFailureBuffer:
    def __init__(self, max_buckets: int = 1024):
        self.max_buckets = max_buckets
        self.pending: dict[tuple[dt.datetime, bytes], LoginFailure] = {}
        self.lock = Lock()
        self.flush_lock = Lock()

    def add(self, failure: LoginFailure) -> bool:
        key = failure.hour, failure.key
        with self.lock:
            previous = self.pending.get(key)
            if previous is None:
                if len(self.pending) >= self.max_buckets:
                    return False
            else:
                newest = failure if failure.last_seen >= previous.last_seen else previous
                failure = replace(newest, first_seen=min(failure.first_seen, previous.first_seen),
                                  count=previous.count + failure.count, throttled=previous.throttled + failure.throttled)
            self.pending[key] = failure
        return True

    def flush(self, connect) -> None:
        with self.flush_lock:
            with self.lock:
                batch = self.pending.copy()
            if not batch:
                return
            with connect() as conn:
                write_login_failures(conn, batch.values())
            # 仅在事务提交后扣除已写入的计数；写库期间仍可累计新事件。
            with self.lock:
                for key, sent in batch.items():
                    current = self.pending[key]
                    if current.count == sent.count:
                        del self.pending[key]
                    else:
                        self.pending[key] = replace(current, count=current.count - sent.count,
                                                    throttled=current.throttled - sent.throttled)


async def flush_login_failures(buffer: LoginFailureBuffer, pool, stop: asyncio.Event) -> None:
    async def flush():
        try:
            await asyncio.to_thread(buffer.flush, pool.connection)
        except psycopg.Error as exc:
            logging.getLogger(__name__).warning("登录审计暂未写入 (%s)", type(exc).__name__)

    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=5)
        except TimeoutError:
            await flush()
    await flush()
