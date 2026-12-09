"""定位 LKM-auth 源码树。

三种布局都要认：CI 并排检出（``<root>/LKM-auth``）、LKM-service 独立检出
（``../LKM-auth``）、本仓嵌套在 LKM-Website 下时的本地 sibling（``../../LKM-auth``）。
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def auth_repo_root() -> Path | None:
    """返回含 ``auth/`` 的 LKM-auth 根目录；找不到返回 None。"""
    candidates = (
        REPO_ROOT / "LKM-auth",
        REPO_ROOT.parent / "LKM-auth",
        REPO_ROOT.parent.parent / "LKM-auth",
    )
    for candidate in candidates:
        if (candidate / "auth").is_dir():
            return candidate
    return None
