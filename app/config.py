"""应用配置：从项目根目录 .env 读取。"""

import os
import re
from ipaddress import ip_network
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_AUTHORITY = re.compile(rf"(?:{_DNS_LABEL}(?:\.{_DNS_LABEL})*|\[[0-9a-f:.]+\])(?::[0-9]{{1,5}})?", re.I | re.ASCII)


def parse_origin(value: str, *, referer: bool = False) -> tuple[str, str, int] | None:
    if not value.isascii() or "\\" in value or any(c <= " " or c == "\x7f" for c in value):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not _AUTHORITY.fullmatch(parts.netloc):
            return None
        if not referer and (parts.path or "?" in value or "#" in value):
            return None
        port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
        return (parts.scheme, parts.hostname, port) if port else None
    except ValueError:
        return None


def parse_trusted_proxies(value: str):
    networks = []
    for address in value.split(","):
        address = address.strip()
        if not address:
            continue
        try:
            networks.append(ip_network(address))
        except ValueError as exc:
            raise RuntimeError(
                f"GM_TRUSTED_PROXIES 包含无效地址 {address!r}：请使用逗号分隔的 IP 或 CIDR 网络，如 127.0.0.1,::1,10.0.0.0/24"
            ) from exc
    return tuple(networks)


ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DSN = os.getenv("GM_DSN", "postgresql://grademanager@127.0.0.1:15432/grademanager")
JWT_SECRET = os.getenv("GM_JWT_SECRET", "")
JWT_ALG = "HS256"
try:
    JWT_EXPIRE_MINUTES = int(os.getenv("GM_JWT_EXPIRE_MINUTES", "240"))
    if JWT_EXPIRE_MINUTES < 1:
        raise ValueError
except ValueError as exc:
    raise RuntimeError("GM_JWT_EXPIRE_MINUTES 必须为正整数（分钟）") from exc
DEVELOPMENT = os.getenv("GM_ENV", "production") == "development"
TRUSTED_PROXIES = parse_trusted_proxies(os.getenv("GM_TRUSTED_PROXIES", "127.0.0.1,::1"))
_public_origin = os.getenv("GM_PUBLIC_ORIGIN", "")
PUBLIC_ORIGIN = parse_origin(_public_origin.removesuffix("/"))
if _public_origin and (PUBLIC_ORIGIN is None or (not DEVELOPMENT and PUBLIC_ORIGIN[0] != "https")):
    raise RuntimeError("GM_PUBLIC_ORIGIN 必须是站点源，例如 https://grade.example.com；生产必须使用 HTTPS")

if not JWT_SECRET:
    raise RuntimeError("GM_JWT_SECRET 未设置：请先运行 uv run python scripts/init_env.py")
