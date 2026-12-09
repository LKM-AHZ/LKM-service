"""跨仓 auth 会话依赖的替代品。

**跨仓库只走网络，不走 import、不直连 auth 库。** service 不再持有 auth 库会话，
所有 auth 域读写一律经 :mod:`app.ports_http` 的 HTTP 缝调用 auth 的
``/auth/internal/*`` 端点。

本模块提供 :data:`NO_AUTH_SESSION` 哨兵，供既有 router 的
``Depends(_auth_read_session)`` / ``Depends(_auth_write_session)`` 产出——端口实现
（``app/ports_http/ports_impl.py``）**忽略** ``db`` 形参，故调用点无需改动。

哨兵而非 ``None``：``None`` 容易被误当成「无会话的合法状态」而掩盖真实的连线错误；
哨兵带类型与 repr，一旦有人试图拿它去执行 SQL，会立刻炸出可读错误。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any


class _NoAuthSession:
    """占位「auth 库会话」：标记 service 侧已无 auth 库连接。

    任何试图把它当 ``AsyncSession`` 用的代码（``.execute()`` / ``.commit()`` /
    ``.close()``）都会抛 :class:`RuntimeError` 并指向正确的 HTTP 缝用法——
    而不是抛一个难以定位的 ``AttributeError``。
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "<NO_AUTH_SESSION: 跨仓只走网络，auth 域读写请经 app.ports_http>"

    def _reject(self, op: str) -> Any:
        raise RuntimeError(
            f"service 已无 auth 库会话（跨仓库只走网络），不能对其执行 {op}。"
            "auth 域读写请经 app.ports_http.ports_impl 的 HTTP 缝实现。"
        )

    async def execute(self, *a: Any, **kw: Any) -> Any:
        return self._reject("execute()")

    async def commit(self) -> None:
        self._reject("commit()")

    async def rollback(self) -> None:
        self._reject("rollback()")

    async def close(self) -> None:
        self._reject("close()")

    async def scalar(self, *a: Any, **kw: Any) -> Any:
        return self._reject("scalar()")

    async def scalars(self, *a: Any, **kw: Any) -> Any:
        return self._reject("scalars()")


#: 单例哨兵：依赖注入产出它，端口实现忽略它。
NO_AUTH_SESSION = _NoAuthSession()


async def auth_read_session() -> AsyncIterator[Any]:
    """替代「开 auth 库只读会话」的依赖：产出哨兵，无连接、无收尾。

    保留 generator 形态，是为了不改动任何 ``Depends(...)`` 调用点。
    """
    yield NO_AUTH_SESSION


async def auth_write_session() -> AsyncIterator[Any]:
    """替代「开 auth 库写会话」的依赖：产出哨兵。

    **不再有本地事务**：写操作的原子性由 auth 侧端点保证。跨仓后 service 无法
    与 auth 库做同一事务——这是分布式化的必然代价，需要跨服务原子性的操作必须
    改用 auth 侧的单端点完成（由 auth 保证幂等与一致性）。
    """
    yield NO_AUTH_SESSION
