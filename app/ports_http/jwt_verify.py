"""service 侧 JWT 验签原语（RS256-only + JWKS 拉取）。

**service 是纯验签方**：只持公钥，绝不签发。与 auth 侧 ``auth/jwt_keys.py`` 的差别
只有一处——本模块**没有** ``encode``：私钥只在 auth 进程，service 拿不到也不该拿到。

其余语义与 auth 侧逐字对齐（改一处必须同步另一处，否则两侧验签结论会不一致）：

- 只接受 ``alg == RS256``，其余一律拒（不做「按算法列表逐个试」，防 alg confusion）
- 强制 ``aud`` / ``exp`` / ``iat`` 存在
- token 长度上界 8192
- 公钥来源：显式公钥 → **运行期从 auth 的 JWKS 拉取并缓存**

跨仓边界：本模块只依赖 ``core.config`` / ``core.secrets`` 与 PyJWT，**不 import auth**。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import jwt
import jwt.algorithms
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from core.config import settings
from core.secrets import reveal

logger = logging.getLogger("lkm.jwt_verify")

RS256 = "RS256"

#: 前台 access token 的 audience（与 auth 侧 ``auth.security._AUD_WEB`` 同值）。
AUD_WEB = "lkm:web"
#: 后台 admin access cookie 的 audience（与 auth 侧 ``auth.admin_session._ADMIN_AUD`` 同值）。
AUD_ADMIN = "lkm:admin"
#: access token 的 type 标记（与 auth 侧 ``auth.security._ACCESS_TYPE`` 同值）。
ACCESS_TYPE = "access"
#: admin access token 的 type 标记（与 auth 侧 ``auth.admin_session`` 同值）。
ADMIN_ACCESS_TYPE = "admin_access"

#: 运行期从 JWKS 拉到的公钥 PEM（本地配了公钥时不会被写入）。
_fetched_public_pem: str | None = None
#: 后台刷新 task（幂等启动）。
_refresh_task: asyncio.Task[None] | None = None
#: 出站 client 工厂（可注入：测试用 httpx.MockTransport 离线驱动）。
_jwks_client_factory: Any = None


def _pem(value: Any, path: str = "") -> str | None:
    """取 PEM 文本：内联（SecretStr）优先，其次读 ``path`` 指向的文件；都没有则 ``None``。

    显式配了却解析为空（Secret 卷没挂上）必须抛——静默降级成「无密钥」会让验签
    全线 401 且难以定位，比启动期直接失败危险得多。
    """
    if value is not None:
        text = reveal(value).strip()
        if text:
            return text
        if not path:
            raise RuntimeError(
                "JWT key is configured but empty (blank PEM value and no *_file path)"
            )
    if path:
        try:
            text = Path(path).read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise RuntimeError(f"无法读取 JWT 密钥文件 {path}: {exc}") from exc
        return text or None
    return None


@functools.lru_cache(maxsize=4)
def _load_public(pem: str) -> rsa.RSAPublicKey:
    key = serialization.load_pem_public_key(pem.encode())
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("LKM_JWT_PUBLIC_KEY must be an RSA public key (PEM)")
    return key


def public_key() -> rsa.RSAPublicKey | None:
    """验签公钥：显式配置 → 运行期从 JWKS 拉到的；都无则 ``None``。

    **service 侧不推导私钥**：本进程不应持有私钥，配了私钥属部署错误。
    """
    pem = _pem(settings.jwt_public_key, settings.jwt_public_key_file)
    if pem is not None:
        return _load_public(pem)
    if _fetched_public_pem is not None:
        return _load_public(_fetched_public_pem)
    return None


def decode(token: str, *, audience: str) -> dict[str, Any]:
    """验签 + 校验 ``aud``，返回 payload。

    只接受 ``alg == RS256``；无公钥即拒（fail-closed，绝不「无密钥也放行」）。
    异常沿用 PyJWT 原生类型，调用方既有 ``except jwt.*`` 分支无需改动。
    """
    if len(token) > 8192:
        raise jwt.DecodeError("JWT too large")
    alg = jwt.get_unverified_header(token).get("alg")
    if alg != RS256:
        raise jwt.InvalidAlgorithmError(f"unsupported JWT alg: {alg!r}")
    key = public_key()
    if key is None:
        raise jwt.InvalidAlgorithmError(
            "RS256 token presented but no public key configured"
        )
    return jwt.decode(
        token,
        key,
        algorithms=[RS256],
        audience=audience,
        options={"require": ["aud", "exp", "iat"]},
    )


def decode_access_token(token: str) -> dict[str, Any]:
    """解签前台 access token（同时校验 audience 与 type 标记）。"""
    payload = decode(token, audience=AUD_WEB)
    if payload.get("type") != ACCESS_TYPE:
        raise ValueError("non-access token")
    return payload


def decode_admin_access(token: str) -> dict[str, Any]:
    """解签后台 admin access cookie（独立 audience，防被其它会话冒用）。"""
    payload = decode(token, audience=AUD_ADMIN)
    if payload.get("type") != ADMIN_ACCESS_TYPE:
        raise ValueError("non-admin-access token")
    return payload


# ─────────────────────── JWKS 拉取 ───────────────────────


def _thumbprint(jwk: dict[str, Any]) -> str:
    """RFC 7638 JWK thumbprint：仅 kty/n/e 三个必需成员，键字典序、无空白后取 SHA-256。"""
    core = {"e": jwk["e"], "kty": jwk["kty"], "n": jwk["n"]}
    canonical = json.dumps(core, separators=(",", ":"), sort_keys=True).encode()
    return (
        base64.urlsafe_b64encode(hashlib.sha256(canonical).digest())
        .rstrip(b"=")
        .decode()
    )


def _b64u_to_int(value: str) -> int:
    """base64url（无填充）→ int。JWK 的 ``n``/``e`` 都是这种编码。"""
    return int.from_bytes(
        base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)), "big"
    )


def _build_jwks_client() -> Any:
    if _jwks_client_factory is not None:
        return _jwks_client_factory()
    import httpx

    return httpx.AsyncClient(timeout=settings.auth_http_timeout_s)


async def refresh_public_key_from_jwks() -> bool:
    """从 auth 的 ``/.well-known/jwks.json`` 拉公钥并缓存。

    成功返回 True；auth 不可达 / 无可用 key 返回 False（**不抛**——验签方没有公钥时
    应保持「拒签」而不是让进程崩掉）。已缓存则跳过。
    """
    global _fetched_public_pem
    if _pem(settings.jwt_public_key, settings.jwt_public_key_file) is not None:
        return True  # 本地已配公钥，无需拉取

    base = (settings.auth_http_url or "").strip().rstrip("/")
    if not base:
        return False
    url = f"{base}/.well-known/jwks.json"

    try:
        async with _build_jwks_client() as client:
            resp = await client.get(url)
        if resp.status_code != 200:
            logger.warning("JWKS 拉取失败：HTTP %s", resp.status_code)
            return False
        doc = resp.json()
    except Exception as exc:
        logger.warning("JWKS 拉取异常：%s", exc)
        return False

    keys = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(keys, list) or not keys:
        return False

    jwk = next(
        (k for k in keys if isinstance(k, dict) and k.get("kty") == "RSA"), None
    )
    if jwk is None:
        return False

    try:
        pub = rsa.RSAPublicNumbers(
            e=_b64u_to_int(jwk["e"]), n=_b64u_to_int(jwk["n"])
        ).public_key()
    except (KeyError, ValueError) as exc:
        logger.warning("JWKS 公钥解析失败：%s", exc)
        return False

    _fetched_public_pem = pub.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    logger.info("已从 JWKS 缓存验签公钥（kid=%s）", _thumbprint(jwk))
    return True


def verification_status() -> dict[str, Any]:
    """验签能力自检（供 /health 与运维排障）。"""
    has_local = _pem(settings.jwt_public_key, settings.jwt_public_key_file) is not None
    return {
        "algorithm": RS256,
        "local_public_key": has_local,
        "fetched_from_jwks": _fetched_public_pem is not None,
        "can_verify": public_key() is not None,
        "can_sign": False,  # service 恒为 False：私钥只在 auth
    }


async def _refresh_loop() -> None:
    interval = max(60.0, float(getattr(settings, "jwks_refresh_interval_s", 300)))
    while True:
        try:
            await asyncio.sleep(interval)
            await refresh_public_key_from_jwks()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("JWKS 周期刷新异常：%s", exc)


async def start_public_key_refresh() -> None:
    """启动 JWKS 周期刷新（幂等；已有 task 则不重复起）。"""
    global _refresh_task
    if _refresh_task is not None and not _refresh_task.done():
        return
    await refresh_public_key_from_jwks()  # 启动即拉一次，避免首请求 401
    _refresh_task = asyncio.create_task(_refresh_loop())


async def stop_public_key_refresh() -> None:
    """停止 JWKS 周期刷新并等待收尾（幂等）。"""
    global _refresh_task
    task = _refresh_task
    _refresh_task = None
    if task is None or task.done():
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
