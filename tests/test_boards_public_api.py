"""boards 公开 REST 读端点（板块广场列表 / 详情）。

覆盖三条口径：
1. 列表只返回 ``status='active' AND is_public`` 的板块（停用与私有板块不外泄）；
2. 详情对「不存在」与「不可见」统一 404——回 403 会让调用方能枚举私有板块 id；
3. 匿名可访问（不挂任何鉴权依赖）。

写路径仍由 ``test_boards.py`` / ``test_boards_rbac.py`` 覆盖，本文件只管公开读。
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.content.models import Board
from tests.conftest import DB, Client


async def _mk_board(
    db: AsyncSession,
    slug: str,
    *,
    status: str = "active",
    is_public: bool = True,
) -> Board:
    board = Board(
        slug=slug,
        title=slug.upper(),
        description=f"{slug} 板块",
        status=status,
        is_public=is_public,
    )
    db.add(board)
    await db.flush()
    return board


async def test_public_list_only_returns_active_public_boards(
    db: DB, client: Client
) -> None:
    await _mk_board(db, "pub-ok")
    await _mk_board(db, "pub-inactive", status="inactive")
    await _mk_board(db, "pub-private", is_public=False)

    r = await client.get("/api/v1/content/boards")
    assert r.status_code == 200
    slugs = {b["slug"] for b in r.json()["data"]}
    assert "pub-ok" in slugs
    assert "pub-inactive" not in slugs
    assert "pub-private" not in slugs


async def test_public_list_is_anonymous(db: DB, client: Client) -> None:
    """不带任何 Authorization / 后台 cookie 也能读（板块广场是公开页）。"""
    await _mk_board(db, "anon-board")
    r = await client.get("/api/v1/content/boards")
    assert r.status_code == 200


async def test_public_detail_returns_board(db: DB, client: Client) -> None:
    board = await _mk_board(db, "detail-ok")
    r = await client.get(f"/api/v1/content/boards/{board.id}")
    assert r.status_code == 200
    assert r.json()["data"]["slug"] == "detail-ok"


async def test_public_detail_hides_inactive_board(db: DB, client: Client) -> None:
    board = await _mk_board(db, "detail-inactive", status="inactive")
    r = await client.get(f"/api/v1/content/boards/{board.id}")
    assert r.status_code == 404


async def test_public_detail_hides_private_board(db: DB, client: Client) -> None:
    """私有板块必须与「不存在」同样回 404，否则等于泄露「该 id 存在」。"""
    board = await _mk_board(db, "detail-private", is_public=False)
    r = await client.get(f"/api/v1/content/boards/{board.id}")
    assert r.status_code == 404


async def test_public_detail_unknown_id_404(db: DB, client: Client) -> None:
    r = await client.get(f"/api/v1/content/boards/{uuid.uuid4()}")
    assert r.status_code == 404


async def test_status_and_applications_paths_not_shadowed(
    db: DB, client: Client
) -> None:
    """``GET /{board_id}`` 声明在字面量路径之后，不能把 /status、/applications 吞成 uuid。"""
    r = await client.get("/api/v1/content/boards/status")
    assert r.status_code == 200
    assert r.json()["module"] == "boards"
