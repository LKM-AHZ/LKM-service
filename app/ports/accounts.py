"""账户展示和状态聚合读口，由业务装配绑定。"""

from functools import wraps
from inspect import signature
from typing import Any

from app.ports.registry import get


async def account_profiles(db: Any, ids: Any, base_url: str) -> Any:
    return await get("account_reader").account_profiles(db, ids, base_url)


async def hydrate_accounts(db: Any, value: Any, base_url: str) -> Any:
    return await get("account_reader").hydrate_accounts(db, value, base_url)


async def current_statuses(db: Any, ids: Any) -> Any:
    return await get("account_reader").current_statuses(db, ids)


def account_data(fn: Any) -> Any:
    sig = signature(fn)

    @wraps(fn)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        value = await fn(*args, **kwargs)
        return await hydrate_accounts(
            bound.arguments["db"], value, bound.arguments.get("base_url", "")
        )

    return wrapped
