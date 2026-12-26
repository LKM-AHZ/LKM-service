"""
裸 SQL 门禁：业务代码走 ORM，裸 SQL 只留 DDL/探活/ClickHouse（M 类 CI 门禁）。
口径见 ``DEVELOPMENT.md``「类型门禁与 lint」：LKM-service 的 PostgreSQL 访问统一经
SQLAlchemy ORM 与 :class:`app.db.repository.AsyncRepository`。裸 SQL 会绕开软删过滤等
横切逻辑、绕开分层契约（service 只 flush、sqlalchemy import 收口在 db 层），也拿不到
ORM 的类型安全。
本脚本以 AST 静态扫描（零依赖、不需要数据库）拦截两类回潮：
- ``text(...)`` / ``sa.text(...)`` 调用——SQLAlchemy 执行原生 SQL 的入口；
- 语句以 ``SELECT `` / ``INSERT INTO`` / ``UPDATE `` / ``DELETE FROM`` 开头的字符串
  字面量（含 f-string 的静态片段）。docstring 与注释不算。
``ALLOWLIST`` 内的文件整体放行——那里是 ORM 无法表达的场景：建表/建索引/扩展装配、
列 ``server_default`` 调 PG 函数、健康探活 ``SELECT 1``、ClickHouse 专用 client。
放行文件仍会打印命中数，便于 review 新增用法。
**不覆盖**：alembic 迁移（其本职就是 DDL）。
用法：``uv run python scripts/check_raw_sql.py``（失败时非零退出）。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from _repo_paths import auth_repo_root  # noqa: E402

AUTH_ROOT = auth_repo_root()

# app / auth 均为顶层包与生产代码，同受裸 SQL 门禁约束。
# 两侧都已无独立 core/（service 侧底座并入 app/，auth 侧并入其 auth/）：
# (路径基准, 扫描根)，基准用于还原 ALLOWLIST 的相对路径。
SCAN_ROOTS: list[tuple[Path, Path]] = [(REPO_ROOT, REPO_ROOT / "app")]
if AUTH_ROOT is not None:
    SCAN_ROOTS += [(AUTH_ROOT, AUTH_ROOT / "auth")]

# 键为「相对各自路径基准」的 posix 路径：本仓条目相对 REPO_ROOT，auth 条目相对 AUTH_ROOT。
# 两仓的原 core/* 都已并入各自的 app/ 与 auth/（见 app/db、app/clickhouse.py、app/flows/）。
ALLOWLIST: dict[str, str] = {
    # 本仓（原 core/* 已并入 app/*）
    "app/db/init_db.py": "建表/索引/扩展装配与 TimescaleDB 策略，DDL 无法 ORM 化",
    "app/db/shared_objects.py": "库级共享对象（pg_trgm / uuid_generate_v7）DDL，无法 ORM 化",
    "app/db/base.py": "uuid_generate_v7() 作为列 server_default",
    "app/clickhouse.py": "ClickHouse 专用 client，无 ORM",
    "app/flows/ops_daily_body.py": "ClickHouse 按日聚合查询，无 ORM",
    "app/modules/health/router.py": "业务库探活 SELECT 1",
    "app/modules/admin/analytics_router.py": "ClickHouse 查询，无 ORM",
    # LKM-auth 仓（原 core/* 已并入其 auth/*）
    "auth/db/shared_objects.py": "库级共享对象（pg_trgm / uuid_generate_v7）DDL，无法 ORM 化",
    "auth/db/base.py": "uuid_generate_v7() 作为列 server_default",
    "auth/db/init.py": "审计 hypertable 的扩展与建表装配 DDL",
    "auth/health.py": "auth 库探活 SELECT 1",
    "auth/clickhouse.py": "ClickHouse 专用 client，无 ORM",
    "auth/flows/ops_daily_body.py": "ClickHouse 按日聚合查询，无 ORM",
}

#: 裸 SQL 语句前导关键字；按空白（空格/换行/制表）而非字面空格匹配分隔符——三引号 SQL 的
#: 关键字后常直接换行（`"SELECT\n* FROM t"`），用 startswith("SELECT ") 会漏判。
_SQL_PREFIX_RE = re.compile(
    r"^\s*(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s", re.IGNORECASE
)


def _docstring_ids(tree: ast.AST) -> set[int]:
    """收集 docstring 字符串常量的 ``id()``，扫描时据此排除。"""
    ids: set[int] = set()
    owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if not isinstance(node, owners):
            continue
        body = node.body
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            ids.add(id(body[0].value))
    return ids


def _looks_like_sql(text_value: str) -> bool:
    return _SQL_PREFIX_RE.match(text_value) is not None


def _callee_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _text_arg_ids(tree: ast.AST) -> set[int]:
    """``text(...)`` 各实参子树里的节点 id——避免同一处被 text() 与字面量各报一次。"""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _callee_name(node.func) == "text":
            for arg in node.args:
                for sub in ast.walk(arg):
                    ids.add(id(sub))
    return ids


def _fstring_part_ids(tree: ast.AST) -> set[int]:
    """f-string 静态片段的节点 id——整体已判定，避免片段再报一次。"""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for part in node.values:
                if isinstance(part, ast.Constant):
                    ids.add(id(part))
    return ids


def _scan(tree: ast.AST) -> list[tuple[int, str]]:
    """返回 ``[(行号, 命中说明)]``。"""
    hits: list[tuple[int, str]] = []
    doc_ids = _docstring_ids(tree)
    nested_ids = _text_arg_ids(tree) | _fstring_part_ids(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if _callee_name(node.func) == "text":
                hits.append((node.lineno, "调用 text() 执行原生 SQL"))
        elif id(node) in nested_ids:
            continue
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in doc_ids
            and _looks_like_sql(node.value)
        ):
            hits.append((node.lineno, "字符串字面量是一条 SQL 语句"))
        elif isinstance(node, ast.JoinedStr):
            # f-string：静态片段照抄，**每个动态片段换成一个空格**再判前缀。
            # 动态部分视作空串的话，`f"SELECT{x}* FROM t"` 会拼成 "SELECT* FROM t"，
            # 关键字后没有空白 → 判定失败、静默漏报；换成空格就能还原成 "SELECT * FROM t"。
            static = " ".join(
                part.value
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
                else " "
                for part in node.values
            )
            if _looks_like_sql(static):
                hits.append((node.lineno, "f-string 拼出 SQL 语句"))
    return hits


def main() -> int:
    errors: list[str] = []  # 裸 SQL 命中
    scan_errors: list[
        str
    ] = []  # 门禁自身故障（读不了文件/语法错/扫描根缺失/allowlist 失效）
    scanned: set[str] = set()
    if AUTH_ROOT is None:
        scan_errors.append(
            "LKM-auth 源码树不存在（需并排检出 ../LKM-auth 或 ./LKM-auth）"
        )
    for base, scan_root in SCAN_ROOTS:
        if not scan_root.is_dir():
            scan_errors.append(f"扫描根不存在或不是目录：{scan_root}")
            continue
        for path in sorted(scan_root.rglob("*.py")):
            rel = path.relative_to(base).as_posix()
            scanned.add(rel)
            try:
                source = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                # 非 UTF-8 / 读不了：与语法错误同属扫描失败，不得让裸异常把整个门禁带崩。
                scan_errors.append(f"{rel}: 无法读取，扫描失败：{exc}")
                continue
            try:
                tree = ast.parse(source, filename=str(path))
            except SyntaxError as exc:
                scan_errors.append(f"{rel}: 语法错误，无法扫描：{exc}")
                continue
            hits = _scan(tree)
            if not hits:
                continue
            if rel in ALLOWLIST:
                print(f"[放行] {rel}: {len(hits)} 处（{ALLOWLIST[rel]}）")
                continue
            errors.extend(f"{rel}:{line}: {why}" for line, why in hits)

    if not scanned:
        scan_errors.append("未扫描到任何 .py 文件（扫描根被移动/改名？）")
    # allowlist 条目指向已改名/删除的文件时，放行会静默失效（该文件重新受管是好事，
    # 但条目本身成了误导），显式提示以便清理。
    scan_errors.extend(
        f"ALLOWLIST 条目未命中任何被扫描文件（已改名/删除？）：{stale}"
        for stale in sorted(set(ALLOWLIST) - scanned)
    )

    if errors or scan_errors:
        if errors:
            print(
                "裸 SQL 门禁未通过——业务查询请改用 ORM/AsyncRepository：",
                file=sys.stderr,
            )
            for e in errors:
                print(f"  - {e}", file=sys.stderr)
            print(
                "  确属 ORM 无法表达的（DDL/探活/ClickHouse），在 "
                "scripts/check_raw_sql.py 的 ALLOWLIST 登记原因。",
                file=sys.stderr,
            )
        if scan_errors:
            print("扫描未完成（门禁自身故障，与裸 SQL 无关）：", file=sys.stderr)
            for e in scan_errors:
                print(f"  - {e}", file=sys.stderr)
        return 1
    print("裸 SQL 门禁通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
