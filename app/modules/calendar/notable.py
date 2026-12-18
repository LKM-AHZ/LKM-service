"""公历纪念日、真实农历/节气日期及年度放假调休安排。

农历和节气由 lunar-python 计算，放假安排使用其年度数据；允许部署 JSON 文件覆盖。
未公布年份不推测调休安排，节日日期仍按历法计算。
"""

from __future__ import annotations

import datetime
import json
from dataclasses import dataclass
from pathlib import Path

from lunar_python import Lunar, Solar
from lunar_python.util import HolidayUtil

from app.config import settings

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
    is_workday: bool | None = None
    source: str = "observance"


_HOLIDAYS: tuple[Holiday, ...] = (
    Holiday(
        "new_year",
        1,
        1,
        "元旦",
        "New Year",
        "NewYear",
        ("Holiday",),
        "公历新年的第一天。",
    ),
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
    """合并固定纪念日、农历节日、节气清明和已公布的调休；不猜测法定安排。"""
    rows = [
        (datetime.date(year, h.month, h.day), h)
        for h in _HOLIDAYS
        if h.key != "qingming"
    ]
    for key, month, day, name, english in [
        ("spring_festival", 1, 1, "春节", "Spring Festival"),
        ("lantern_festival", 1, 15, "元宵节", "Lantern Festival"),
        ("dragon_boat", 5, 5, "端午节", "Dragon Boat Festival"),
        ("qixi", 7, 7, "七夕", "Qixi Festival"),
        ("mid_autumn", 8, 15, "中秋节", "Mid-Autumn Festival"),
        ("double_ninth", 9, 9, "重阳节", "Double Ninth Festival"),
    ]:
        solar = Lunar.fromYmd(year, month, day).getSolar()
        date = datetime.date(solar.getYear(), solar.getMonth(), solar.getDay())
        rows.append(
            (
                date,
                Holiday(
                    key,
                    date.month,
                    date.day,
                    name,
                    english,
                    None,
                    ("Festival",),
                    "农历节日。",
                    source="lunar-python",
                ),
            )
        )
    spring = Lunar.fromYmd(year, 1, 1).getSolar().next(-1)
    date = datetime.date(spring.getYear(), spring.getMonth(), spring.getDay())
    if date.year == year:
        rows.append(
            (
                date,
                Holiday(
                    "new_year_eve",
                    date.month,
                    date.day,
                    "除夕",
                    "Chinese New Year's Eve",
                    None,
                    ("Festival",),
                    "农历新年前夜。",
                    source="lunar-python",
                ),
            )
        )
    qingming = Solar.fromYmd(year, 6, 1).getLunar().getJieQiTable()["清明"]
    date = datetime.date(qingming.getYear(), qingming.getMonth(), qingming.getDay())
    rows.append(
        (
            date,
            Holiday(
                "qingming",
                date.month,
                date.day,
                "清明",
                "Qingming Festival",
                None,
                ("Festival", "Memorial"),
                "清明节气当日。",
                source="lunar-python",
            ),
        )
    )
    schedules = {
        h.getDay(): {
            "name": h.getName(),
            "is_workday": h.isWork(),
            "source": "lunar-python",
        }
        for h in HolidayUtil.getHolidays(year)
    }
    if settings.notable_calendar_path:
        overrides = json.loads(Path(settings.notable_calendar_path).read_text())
        for value in overrides:
            date = datetime.date.fromisoformat(value["date"])
            if date.year == year:
                if not isinstance(value["is_workday"], bool) or not isinstance(
                    value["name"], str
                ):
                    raise ValueError("Invalid notable calendar entry")
                schedules[date.isoformat()] = {**value, "source": "deployment-calendar"}
    for raw, schedule in schedules.items():
        date = datetime.date.fromisoformat(raw)
        work = bool(schedule["is_workday"])
        name = schedule["name"] + ("（调休上班）" if work else "（放假）")
        rows.append(
            (
                date,
                Holiday(
                    "schedule_" + raw,
                    date.month,
                    date.day,
                    name,
                    name,
                    None,
                    ("Event",) if work else ("Holiday",),
                    "年度放假调休安排。",
                    is_workday=work,
                    source=schedule["source"],
                ),
            )
        )
    rows.sort(key=lambda row: (row[0], row[1].key))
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
    if parts[0].lower() != REGION:
        return None
    return next(
        (
            (date, item)
            for date, item in occurrences(day.year)
            if date == day and item.key == parts[2]
        ),
        None,
    )


def day_wire(day: datetime.date, item: Holiday) -> dict:
    """``SnNotableDay``（snake_case）形状。"""
    return {
        "date": datetime.datetime(day.year, day.month, day.day),
        "local_name": item.local_name,
        "global_name": item.global_name,
        "country_code": REGION.upper(),
        "localizable_key": item.localizable_key,
        "holidays": _tag_values(item.tags),
        "is_workday": item.is_workday,
        "source": item.source,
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
        "meta": {
            "source": key,
            "data_source": item.source,
            "occurrence_key": key,
            "is_workday": item.is_workday,
        },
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
    {
        "content": "沉舟侧畔千帆过，病树前头万木春。",
        "source": "刘禹锡",
        "language": "zh",
    },
    {"content": "山重水复疑无路，柳暗花明又一村。", "source": "陆游", "language": "zh"},
    {"content": "随风潜入夜，润物细无声。", "source": "杜甫", "language": "zh"},
    {"content": "一蓑烟雨任平生。", "source": "苏轼", "language": "zh"},
    {
        "content": "不畏浮云遮望眼，自缘身在最高层。",
        "source": "王安石",
        "language": "zh",
    },
)
