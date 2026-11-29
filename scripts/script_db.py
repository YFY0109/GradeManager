"""命令行工具必须显式指定目标库，环境变量优先于项目 .env。"""

import os
from pathlib import Path

from dotenv import load_dotenv


def database_dsn() -> str:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    dsn = os.environ.get("GM_DSN")
    if not dsn:
        raise SystemExit("请在环境变量或项目 .env 中设置 GM_DSN")
    return dsn
