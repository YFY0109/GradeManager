"""GradeManager API 入口。"""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .db import create_pool
from .config import DEVELOPMENT, PUBLIC_ORIGIN
from .login_audit import LoginFailureBuffer, flush_login_failures
from .request_security import RequestSecurity

from .routers import (
    audit,
    auth,
    config_api,
    exams,
    export,
    overview,
    rankings,
    roles,
    scores,
    subjects,
    users,
)

@asynccontextmanager
async def lifespan(app: FastAPI):
    with create_pool() as pool:
        app.state.db_pool = pool
        buffer = LoginFailureBuffer()
        app.state.login_failures = buffer
        stop = asyncio.Event()
        flush_task = asyncio.create_task(flush_login_failures(buffer, pool, stop))
        try:
            yield
        finally:
            stop.set()
            await flush_task
            del app.state.login_failures


if not DEVELOPMENT and PUBLIC_ORIGIN is None:
    raise RuntimeError("生产需设置 GM_PUBLIC_ORIGIN，例如 https://grade.example.com")

app = FastAPI(
    lifespan=lifespan,
    docs_url="/docs" if DEVELOPMENT else None,
    redoc_url="/redoc" if DEVELOPMENT else None,
    openapi_url="/openapi.json" if DEVELOPMENT else None,
    title="GradeManager API",
    description="成绩管理系统后端 API",
    version="0.5.0",
)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, error: RequestValidationError):
    # 不回显密码、原始请求体或无法编码为 JSON 的非有限数。
    return JSONResponse(status_code=422, content={"detail": [
        {key: entry[key] for key in ("loc", "msg", "type")} for entry in error.errors()
    ]})


app.add_middleware(RequestSecurity)


app.include_router(auth.router)
app.include_router(users.router)
app.include_router(roles.router)
app.include_router(subjects.router)
app.include_router(audit.router)
app.include_router(config_api.router)
app.include_router(exams.router)
app.include_router(scores.router)
app.include_router(rankings.router)
app.include_router(overview.router)
app.include_router(export.router)


@app.get("/health")
def health():
    return {"status": "ok"}
