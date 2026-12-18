"""notable day / fortune 的 ``/stargate`` 兼容面（桌面 check-in 与日历详情）。

数据来自公历纪念日、农历/节气计算及年度放假调休表；出参是裸 JSON 的 ``SnNotableDay`` /
``SnNotableDayDetail`` / ``SnFortuneSaying`` 形状。
"""

from __future__ import annotations

import datetime
import secrets

from fastapi import APIRouter
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from . import notable

router = APIRouter(tags=["calendar-notable"])


def _json(payload: object) -> JSONResponse:
    return JSONResponse(content=jsonable_encoder(payload))


@router.get("/stargate/notable/me/next")
async def next_notable_day() -> JSONResponse:
    found = notable.next_after(datetime.date.today())
    if found is None:
        return _json(None)
    day, item = found
    return _json(notable.day_wire(day, item))


@router.get("/stargate/notable/me/recent")
async def recent_notable_day() -> JSONResponse:
    found = notable.recent_before(datetime.date.today())
    return _json([] if found is None else [notable.day_wire(*found)])


@router.get("/stargate/accounts/me/calendar/notable-days/{occurrence_key}")
async def notable_day_detail(occurrence_key: str) -> JSONResponse:
    parsed = notable.parse_occurrence_key(occurrence_key)
    if parsed is None:
        return _json({})
    day, item = parsed
    return _json(notable.detail_wire(day, item))


@router.get("/stargate/fortune/random")
async def random_fortune() -> JSONResponse:
    # SDK 从列表里取第一条。
    return _json([secrets.choice(notable.FORTUNES)])


@router.get("/stargate/fortune/daily")
async def daily_fortune() -> JSONResponse:
    # 以日期为种子，保证同一天稳定。
    index = datetime.date.today().toordinal() % len(notable.FORTUNES)
    return _json(notable.FORTUNES[index])
