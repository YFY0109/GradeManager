"""数据库连接。"""

from contextlib import contextmanager

import psycopg
from fastapi import HTTPException, Request
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout, TooManyRequests

from .config import DSN


@contextmanager
def get_conn():
    """一次性运维脚本的连接；Web 请求使用应用生命周期内的连接池。"""
    with psycopg.connect(DSN, row_factory=dict_row, connect_timeout=5) as conn:
        yield conn


def create_pool() -> ConnectionPool:
    return ConnectionPool(
        DSN, min_size=0, max_size=6, max_waiting=8, timeout=2, open=False,
        kwargs={"row_factory": dict_row, "connect_timeout": 5},
    )


def get_db(request: Request):
    try:
        with request.app.state.db_pool.connection() as conn:
            yield conn
    except (PoolTimeout, TooManyRequests) as exc:
        raise HTTPException(503, "数据库繁忙，请稍后重试", headers={"Retry-After": "2"}) from exc
