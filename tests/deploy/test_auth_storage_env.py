"""auth 必须注入对象存储配置（否则头像上传落回 local 相对路径）。

auth 进程写头像走 ``auth/storage/factory.py``；缺 ``LKM_STORAGE_BACKEND`` 时默认
``local`` + 相对路径 ``files_store``，容器 cwd 属 root，uid 10001 写盘报
``Permission denied: 'files_store'``，``POST /api/v1/auth/avatar`` 500。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[3]  # LKM-Website

_STORAGE_KEYS = {
    "LKM_STORAGE_BACKEND",
    "LKM_S3_ENDPOINT_URL",
    "LKM_S3_BUCKET",
    "LKM_S3_PREFIX",
    "LKM_S3_ACCESS_KEY",
    "LKM_S3_SECRET_KEY",
}


def test_compose_auth_has_s3_storage_env() -> None:
    compose = yaml.safe_load(
        (_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    )
    env: dict[str, Any] = compose["services"]["auth"].get("environment") or {}
    missing = sorted(_STORAGE_KEYS - set(env))
    assert not missing, f"compose auth 缺对象存储变量：{missing}"
    assert env["LKM_STORAGE_BACKEND"] == "s3"
