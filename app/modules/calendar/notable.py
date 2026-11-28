"""内置纪念日/节假日数据源（公历）。

Solar 的 notable day 体系来自外部数据；本服务没有该数据源，故内置一张小而稳定的
公历表（不含农历），供月历、倒计时、搜索与 ``/stargate/notable`` 兼容面共用。
occurrence key 形如 ``cn|2026-12-25|christmas``，与桌面端回传格式一致。
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

REGION = "cn"

#: 桌面的 ``NotableDayTagFilter``：0 Holiday, 1 Event, 2 Anniversary, 3 Memorial,
#: 4 Festival。
TAG_NAMES = {
    0: "Holiday",
    1: "Event",
    2: "Anniversary",
    3: "Memorial",
    4: "Festival",
}


@dataclass(frozen=True)
class Holiday:
    key: str
    month: int
    day: int
    local_name: str
    global_name: str
    localizable_key: str | None
    tags: tuple[str, ...]
    description: str


_HOLIDAYS: tuple[Holiday, ...] = (
    Holiday("new_year", 1, 1, "元旦", "New Year", "NewYear", ("Holiday",), "公历新年的第一天。"),
    Holiday(
        "valentines_day",
        2,
        14,
        "情人节",
        "Valentine's Day",
        None,
        ("Festival",),
        "表达爱意的日子。",
    ),
    Holiday(
        "womens_day",
        3,
        8,
        "妇女节",
        "International Women's Day",
        None,
        ("Holiday",),
        "庆祝女性的社会、经济、文化和政治成就。",
    ),
    Holiday(
        "qingming",
        4,
        5,
        "清明",
        "Qingming Festival",
        None,
        ("Festival", "Memorial"),
        "扫墓祭祖与踏青的传统节日。",
    ),
    Holiday(
        "labour_day",
        5,
        1,
        "劳动节",
        "Labour Day",
        None,
        ("Holiday",),
        "致敬劳动者的节日。",
    ),
    Holiday(
        "youth_day",
        5,
        4,
        "青年节",
        "Youth Day",
        None,
        ("Festival",),
        "纪念五四运动、致敬青年的节日。",
    ),
    Holiday(
        "childrens_day",
        6,
        1,
        "儿童节",
        "Children's Day",
        None,
        ("Festival",),
        "属于孩子们的节日。",
    ),
    Holiday(
        "teachers_day",
        9,
        10,
        "教师节",
        "Teachers' Day",
        None,
        ("Festival",),
        "感谢师恩的日子。",
    ),
    Holiday(
        "national_day",
        10,
        1,
        "国庆节",
        "National Day",
        None,
        ("Holiday",),
        "庆祝国家成立的日子。",
    ),
    Holiday(
        "christmas",
        12,
        25,
        "圣诞节",
        "Christmas",
        "Christmas",
        ("Holiday", "Festival"),
        "庆祝耶稣诞生的西方传统节日。",
    ),
)


def _tag_values(tags: tuple[str, ...]) -> list[int]:
    return [value for value, name in TAG_NAMES.items() if name in tags]


def occurrences(year: int) -> list[tuple[datetime.date, Holiday]]:
    """给定年份的全部纪念日（按日期升序）。"""
    rows = [
        (datetime.date(year, item.month, item.day), item) for item in _HOLIDAYS
    ]
    rows.sort(key=lambda row: row[0])
    return rows


def between(
    start: datetime.date, end: datetime.date
) -> list[tuple[datetime.date, Holiday]]:
    rows: list[tuple[datetime.date, Holiday]] = []
    for year in range(start.year, end.year + 1):
        for day, item in occurrences(year):
            if start <= day <= end:
                rows.append((day, item))
    return rows


def next_after(day: datetime.date) -> tuple[datetime.date, Holiday] | None:
    rows = between(day, datetime.date(day.year + 1, 12, 31))
    return rows[0] if rows else None


def recent_before(day: datetime.date) -> tuple[datetime.date, Holiday] | None:
    rows = between(datetime.date(day.year - 1, 1, 1), day)
    return rows[-1] if rows else None


def occurrence_key(day: datetime.date, item: Holiday) -> str:
    return f"{REGION}|{day.isoformat()}|{item.key}"


def parse_occurrence_key(key: str) -> tuple[datetime.date, Holiday] | None:
    parts = key.split("|")
    if len(parts) != 3:
        return None
    try:
        day = datetime.date.fromisoformat(parts[1])
    except ValueError:
        return None
    for item in _HOLIDAYS:
        if item.key == parts[2]:
            if day.month != item.month or day.day != item.day:
                return None
            return day, item
    return None


def day_wire(day: datetime.date, item: Holiday) -> dict:
    """``SnNotableDay``（snake_case）形状。"""
    return {
        "date": datetime.datetime(day.year, day.month, day.day),
        "local_name": item.local_name,
        "global_name": item.global_name,
        "country_code": REGION.upper(),
        "localizable_key": item.localizable_key,
        "holidays": _tag_values(item.tags),
    }


def detail_wire(day: datetime.date, item: Holiday) -> dict:
    """``SnNotableDayDetail`` + 详情弹窗直读的键（两者都带）。"""
    key = occurrence_key(day, item)
    return {
        "date": datetime.datetime(day.year, day.month, day.day),
        "local_name": item.local_name,
        "global_name": item.global_name,
        "localizable_key": item.localizable_key,
        "country_code": REGION.upper(),
        "description": item.description,
        "meta": {"source": key},
        "occurrence_key": key,
        "holidays": list(item.tags),
        "tags": list(item.tags),
    }


def search(
    *,
    query: str | None,
    tag: int | None,
    start: datetime.date | None,
    end: datetime.date | None,
) -> list[tuple[datetime.date, Holiday]]:
    first = start or datetime.date.today()
    last = end or datetime.date(first.year + 1, 12, 31)
    if last < first:
        first, last = last, first
    lowered = query.strip().lower() if query else None
    tag_name = TAG_NAMES.get(tag) if tag is not None else None
    rows = []
    for day, item in between(first, last):
        if lowered is not None and lowered not in (
            f"{item.local_name} {item.global_name} {item.key}".lower()
        ):
            continue
        if tag_name is not None and tag_name not in item.tags:
            continue
        rows.append((day, item))
    return rows


#: 桌面 check-in 卡片的随机吉语池。字段形状对应 ``SnFortuneSaying``。
FORTUNES: tuple[dict[str, str], ...] = (
    {"content": "行到水穷处，坐看云起时。", "source": "王维", "language": "zh"},
    {"content": "莫愁前路无知己，天下谁人不识君。", "source": "高适", "language": "zh"},
    {"content": "长风破浪会有时，直挂云帆济沧海。", "source": "李白", "language": "zh"},
    {"content": "沉舟侧畔千帆过，病树前头万木春。", "source": "刘禹锡", "language": "zh"},
    {"content": "山重水复疑无路，柳暗花明又一村。", "source": "陆游", "language": "zh"},
    {"content": "随风潜入夜，润物细无声。", "source": "杜甫", "language": "zh"},
    {"content": "一蓑烟雨任平生。", "source": "苏轼", "language": "zh"},
    {"content": "不畏浮云遮望眼，自缘身在最高层。", "source": "王安石", "language": "zh"},
)
