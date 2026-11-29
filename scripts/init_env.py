"""生成项目 .env（若不存在）：DSN + JWT secret。"""

import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
env_path = ROOT / ".env"

if env_path.exists():
    print(f".env 已存在，跳过: {env_path}")
else:
    secret = secrets.token_urlsafe(48)
    content = (
        "GM_DSN=postgresql://grademanager@127.0.0.1:15432/grademanager\n"
        f"GM_JWT_SECRET={secret}\n"
        "GM_JWT_EXPIRE_MINUTES=240\n"
        "GM_ENV=production\n"
        "# 生产部署前取消注释，并设置为实际站点源。\n"
        "# GM_PUBLIC_ORIGIN=https://grade.example.com\n"
    )
    env_path.write_text(content, encoding="utf-8")
    print(f"已生成: {env_path} (JWT secret 已随机生成)")
    print("生产启动前必须设置 GM_PUBLIC_ORIGIN；Nginx 与应用分属容器时，还需设置 GM_TRUSTED_PROXIES。")
