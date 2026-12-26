"""跨仓契约漂移校验：**只校验跨仓契约面，不校验实现面**。

**设计前提**：为实现「跨仓库只走网络、不走 import」，service 侧与 auth 侧各持
一份同名契约模块（service 侧位于 ``app/``——本仓原独立 ``core/`` 包已并入 ``app/``；
auth 侧位于 ``LKM-auth/auth/``——该仓原独立 ``core/`` 包已并入 ``auth/``）。
两侧**允许各自演进**——实现是各仓的内部细节。
真正不能分叉的是**跨网契约**：两侧对同一份数据的理解必须一致，否则跨网调用会静默错位。

**只比对两侧都存在的契约文件**：部分跨网端口协议（snapshot / verify_keys /
chat_identity / auth_sessions / auth_profile / oauth_store）只在 service 侧声明——
auth 是**实现方**（``auth/ports_impl.py`` 绑定实现），并不 import 这些协议模块，
故 auth 侧无副本可比。这些端口的实现签名由 auth 侧自身的类型检查与测试保证。

故本脚本用 AST 提取**接口形状**（签名 / 字段 / 枚举值 / 字面量常量）做比对，
**忽略函数体、注释、文档字符串、私有符号**。这意味着：

- 某侧优化了 db 的实现、调整了注释、重排了私有辅助函数 → **放行**
- 某侧改了端口方法签名、删了 CurrentUser 字段、改了错误码值、加了角色 → **拦下**

**契约面（TIER 1，不一致即失败）**

===========================  ==========================================
文件                          校验内容
===========================  ==========================================
``ports/registry.py``      ``REQUIRED_PORTS``（两侧 validate_all 的依据）
9 个跨网端口协议             auth 实现、service 调用的端口，公开函数签名
``contracts.py``           跨网数据模型：类字段名 + 类型注解 + 枚举成员
``err.py``                 错误码：枚举成员名/值、Namespace 常量
``rbac_roles.py``          角色表与继承关系（auth 签发、service 判权）
===========================  ==========================================

跨网端口 = auth 侧 ``auth/ports_impl.py`` 绑定的那 9 个：authz / snapshot / audit /
users / verify_keys / chat_identity / auth_sessions / auth_profile / oauth_store。
其余 17 个端口由 service 侧自实现自调用，不跨网，归入 TIER 2。

**实现面（TIER 2，仅提示）**：其余同名模块，以及 TIER 1 文件中被忽略的函数体。
两侧存在差异只输出摘要，供人判断是否有意分叉；``--strict`` 下升级为失败。

用法：
    uv run python scripts/check_core_drift.py
    uv run python scripts/check_core_drift.py --strict         # 实现面差异也算失败
    uv run python scripts/check_core_drift.py --allow-missing  # 单仓检出时跳过
    uv run python scripts/check_core_drift.py -v               # 打印每处差异明细

退出码：0 = 契约一致（实现面差异仅提示）；1 = 契约漂移或（strict 下）实现漂移。
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from _repo_paths import auth_repo_root  # noqa: E402

#: auth 侧绑定实现的全部跨网端口（``auth/ports_impl.py`` 的 bind_all）。
CROSS_REPO_PORTS: tuple[str, ...] = (
    "authz",
    "snapshot",
    "audit",
    "users",
    "verify_keys",
    "chat_identity",
    "auth_sessions",
    "auth_profile",
    "oauth_store",
)

#: 其中**两侧都有协议模块**、可做形状比对的端口。其余端口的协议只在 service 侧声明
#: （auth 只提供实现、不 import 协议），无副本可比。
CROSS_REPO_PORTS_BOTH_SIDES: tuple[str, ...] = (
    "authz",
    "audit",
    "users",
)

#: TIER 1 契约文件：相对 service 侧 ``app/`` 与 auth 侧 ``auth/`` 的路径 → 校验说明。
#: 只列**两侧都存在**的文件（auth 侧仅实现、不 import 的端口协议不在此列）。
#: 值为 ``(service 侧路径, auth 侧路径, 说明)``。两侧布局不同：service 侧身份契约
#: 并入 ``app/contracts/__init__.py``（与业务 DTO 同包），auth 侧仍是 ``auth/contracts.py``。
CONTRACT_FILES: dict[str, tuple[str, str, str]] = {
    "ports/registry.py": (
        "ports/registry.py",
        "ports/registry.py",
        "REQUIRED_PORTS 等端口注册契约",
    ),
    **{
        f"ports/{p}.py": (f"ports/{p}.py", f"ports/{p}.py", f"跨网端口协议 {p}")
        for p in CROSS_REPO_PORTS_BOTH_SIDES
    },
    "contracts.py": (
        "contracts/__init__.py",
        "contracts.py",
        "跨网数据模型（CurrentUser / UserSnapshot 等）",
    ),
    "err.py": ("err.py", "err.py", "错误码枚举与 HTTP 状态映射"),
    "rbac_roles.py": ("rbac_roles.py", "rbac_roles.py", "RBAC 角色表与继承关系"),
}


# --------------------------------------------------------------------------
# AST 提取：只取接口形状，不取实现
# --------------------------------------------------------------------------


def _ann(node: ast.expr | None) -> str:
    """类型注解的规范文本（``None`` 表示无注解）。"""
    return ast.unparse(node) if node is not None else ""


def _literal(node: ast.expr | None) -> Any:
    """尝试取字面值；不可静态求值时返回占位符（避免实现细节进入契约）。"""
    if node is None:
        return None
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError):
        # frozenset({...}) / tuple(...) 之类的构造调用：剥掉外层调用再试一次。
        if isinstance(node, ast.Call) and node.args:
            try:
                inner = ast.literal_eval(node.args[0])
            except (ValueError, TypeError, SyntaxError):
                return "<expr>"
            return inner
        return "<expr>"


def _func_sig(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """函数签名：参数名 + 注解 + 默认值有无 + 返回注解。忽略函数体与装饰器。"""
    a = node.args
    parts: list[str] = []

    def push(arg: ast.arg, default: ast.expr | None) -> None:
        s = arg.arg
        if arg.annotation is not None:
            s += f": {_ann(arg.annotation)}"
        if default is not None:
            # 默认值只记「有无」+ 是否字面量，不记具体值（默认值常含 settings 读取）。
            s += f" = {_literal(default)!r}"
        parts.append(s)

    positional = [*a.posonlyargs, *a.args]
    n_defaults = len(a.defaults)
    for i, arg in enumerate(positional):
        # defaults 右对齐到位置参数尾部
        idx = i - (len(positional) - n_defaults)
        push(arg, a.defaults[idx] if idx >= 0 else None)
    if a.posonlyargs:
        parts.insert(len(a.posonlyargs), "/")
    if a.vararg is not None:
        parts.append(f"*{a.vararg.arg}")
    elif a.kwonlyargs:
        parts.append("*")
    for arg, default in zip(a.kwonlyargs, a.kw_defaults, strict=True):
        push(arg, default)
    if a.kwarg is not None:
        parts.append(f"**{a.kwarg.arg}")

    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    ret = f" -> {_ann(node.returns)}" if node.returns is not None else ""
    return f"{prefix}def {node.name}({', '.join(parts)}){ret}"


def _class_shape(node: ast.ClassDef) -> dict[str, Any]:
    """类形状：基类 + 字段（名/注解）+ 公开方法签名 + 枚举成员值。忽略方法体。"""
    shape: dict[str, Any] = {
        "bases": sorted(_ann(b) for b in node.bases),
        "fields": {},
        "methods": {},
        "members": {},
    }
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            shape["fields"][stmt.target.id] = _ann(stmt.annotation)
        elif isinstance(stmt, ast.Assign):
            # 枚举成员 / 类级常量：记字面值
            shape["members"].update(
                {
                    tgt.id: _literal(stmt.value)
                    for tgt in stmt.targets
                    if isinstance(tgt, ast.Name)
                }
            )
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            not stmt.name.startswith("_") or stmt.name == "__init__"
        ):
            # 公开方法 + __init__ 属于接口形状；私有/其它 dunder 是实现细节
            shape["methods"][stmt.name] = _func_sig(stmt)
    return shape


def extract_contract(path: Path) -> dict[str, Any]:
    """提取单文件的接口形状。失败时抛出，由调用方转为契约缺失。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: dict[str, Any] = {"functions": {}, "classes": {}, "constants": {}}
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not stmt.name.startswith("_"):
                out["functions"][stmt.name] = _func_sig(stmt)
        elif isinstance(stmt, ast.ClassDef):
            if not stmt.name.startswith("_"):
                out["classes"][stmt.name] = _class_shape(stmt)
        elif isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and not tgt.id.startswith("_"):
                    out["constants"][tgt.id] = _literal(stmt.value)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            name = stmt.target.id
            if not name.startswith("_"):
                # 有值则取字面值，否则只记类型注解
                out["constants"][name] = (
                    _literal(stmt.value)
                    if stmt.value is not None
                    else _ann(stmt.annotation)
                )
    return out


# --------------------------------------------------------------------------
# 比对
# --------------------------------------------------------------------------


def _fmt(v: Any) -> str:
    s = repr(v)
    return s if len(s) <= 160 else s[:157] + "..."


def diff_contract(rel: str, svc: dict[str, Any], auth: dict[str, Any]) -> list[str]:
    """比对同一契约文件的接口形状，返回人类可读的差异列表。"""
    problems: list[str] = []

    for kind, label in (
        ("functions", "函数"),
        ("classes", "类"),
        ("constants", "常量"),
    ):
        s_map, a_map = svc.get(kind, {}), auth.get(kind, {})
        problems.extend(
            f"{label}仅 service 有：{n}" for n in sorted(set(s_map) - set(a_map))
        )
        problems.extend(
            f"{label}仅 auth 有：{n}" for n in sorted(set(a_map) - set(s_map))
        )

        for name in sorted(set(s_map) & set(a_map)):
            sv, av = s_map[name], a_map[name]
            if kind == "classes":
                # bases 是有序列表（基类顺序有意义），其余是 dict
                if sv.get("bases") != av.get("bases"):
                    problems.append(
                        f"类 {name} 基类不一致："
                        f"service={_fmt(sv.get('bases'))} auth={_fmt(av.get('bases'))}"
                    )
                for sub, sublabel in (
                    ("fields", "字段"),
                    ("methods", "方法"),
                    ("members", "成员"),
                ):
                    sm, am = sv.get(sub, {}), av.get(sub, {})
                    problems.extend(
                        f"类 {name}.{sublabel} 仅 service 有：{k}"
                        for k in sorted(set(sm) - set(am))
                    )
                    problems.extend(
                        f"类 {name}.{sublabel} 仅 auth 有：{k}"
                        for k in sorted(set(am) - set(sm))
                    )
                    problems.extend(
                        f"类 {name}.{sublabel} {k} 不一致："
                        f"service={_fmt(sm[k])} auth={_fmt(am[k])}"
                        for k in sorted(set(sm) & set(am))
                        if sm[k] != am[k]
                    )
            elif sv != av:
                problems.append(
                    f"{label} {name} 不一致：service={_fmt(sv)} auth={_fmt(av)}"
                )

    return [f"{rel}: {p}" for p in problems]


def _hash(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--allow-missing",
        action="store_true",
        help="找不到 auth 仓时跳过（单仓检出 / 只跑 service 的场景）",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="实现面（TIER 2）差异也判失败",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="打印差异明细")
    args = parser.parse_args()

    # service 侧契约模块位于 app/（本仓原独立 core/ 包已并入 app/）。
    svc_core = REPO_ROOT / "app"
    if not svc_core.is_dir():
        print(f"[FAIL] 本仓缺少 app/：{svc_core}")
        return 1

    auth_root = auth_repo_root()
    if auth_root is None:
        msg = "找不到 LKM-auth 仓（跨仓契约无法比对）"
        if args.allow_missing:
            print(f"[SKIP] {msg}")
            return 0
        print(f"[FAIL] {msg}")
        print(
            "       期望布局：../LKM-auth 或 ./LKM-auth；单仓场景请加 --allow-missing"
        )
        return 1

    # auth 侧契约模块位于其 auth/ 包内（该仓已无独立 core/ 包）。
    auth_core = auth_root / "auth"
    if not auth_core.is_dir():
        print(f"[FAIL] LKM-auth 缺少 auth/：{auth_core}")
        return 1

    # ---- TIER 1：契约面 ----
    contract_problems: list[str] = []
    checked = 0
    for rel, (svc_rel, auth_rel, desc) in CONTRACT_FILES.items():
        sp, ap = svc_core / svc_rel, auth_core / auth_rel
        if not sp.is_file():
            contract_problems.append(f"{rel}: service 侧缺失（{desc}）")
            continue
        if not ap.is_file():
            contract_problems.append(f"{rel}: auth 侧缺失（{desc}）")
            continue
        try:
            svc_shape = extract_contract(sp)
            auth_shape = extract_contract(ap)
        except SyntaxError as exc:
            contract_problems.append(f"{rel}: 语法错误，无法提取契约：{exc}")
            continue
        checked += 1
        contract_problems.extend(diff_contract(rel, svc_shape, auth_shape))

    # ---- TIER 2：实现面（仅摘要） ----
    # auth 侧目录是整个 auth/ 包（含大量认证域专有模块），与 service 侧 app/ 天然
    # 不对称，故这里只比对**两侧同名**的模块，不再报告「仅一侧有」（那已无意义）。
    svc_files = {
        str(p.relative_to(svc_core))
        for p in svc_core.rglob("*.py")
        if "__pycache__" not in p.parts
    }
    auth_files = {
        str(p.relative_to(auth_core))
        for p in auth_core.rglob("*.py")
        if "__pycache__" not in p.parts
    }
    impl_notes: list[str] = [
        f"实现有差异：{rel}"
        for rel in sorted(svc_files & auth_files)
        # 契约文件已按接口形状校验，不重复按字节判
        if rel not in CONTRACT_FILES and _hash(svc_core / rel) != _hash(auth_core / rel)
    ]

    # ---- 输出 ----
    if contract_problems:
        print(f"[FAIL] 跨仓契约存在 {len(contract_problems)} 处漂移：")
        for p in contract_problems:
            print(f"  - {p}")
        print()
        print("契约是跨网边界，两侧必须一致。修复方式：把契约改动同步到另一侧。")
        print("注意：只同步接口形状即可，实现体可以各自演进。")
        return 1

    print(f"[OK] 跨仓契约一致：{checked} 个契约文件接口形状相同")
    print(
        f"     覆盖 {len(CROSS_REPO_PORTS_BOTH_SIDES)} 个双侧端口协议"
        " + 数据/错误码/角色契约"
    )
    print(
        f"     另有 {len(CROSS_REPO_PORTS) - len(CROSS_REPO_PORTS_BOTH_SIDES)} 个端口"
        "仅 service 侧声明协议（auth 只提供实现），不参与比对"
    )

    if impl_notes:
        tag = "[FAIL]" if args.strict else "[INFO]"
        print(f"{tag} 实现面存在 {len(impl_notes)} 处差异（契约未受影响）：")
        shown = impl_notes if args.verbose else impl_notes[:12]
        for n in shown:
            print(f"  - {n}")
        if not args.verbose and len(impl_notes) > len(shown):
            print(f"  … 另有 {len(impl_notes) - len(shown)} 处，加 -v 查看全部")
        if not args.strict:
            print("     实现是各仓内部细节，允许分叉；若非有意，请人工确认。")
        return 1 if args.strict else 0

    print("[OK] 双侧同名模块实现逐字节一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
