import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common import (
    ApiResp,
    ModuleStatus,
    PageData,
    PaginateDep,
    PaginateParams,
)
from app.contracts import CurrentUser
from app.db.repository import VersionConflictError
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr, ErrCode, respond
from app.modules.content.boards.errors import (
    BoardErr,  # noqa: F401  (副作用注册已由 main 统一)
)
from app.modules.content.boards.schemas import (
    BanRequest,
    BoardApplicationCreate,
    BoardApplicationOut,
    BoardCreate,
    BoardOut,
    BoardUpdate,
    FeaturesPatch,
    ReviewBoardApplicationRequest,
)
from app.modules.content.boards.service import (
    ban_user,
    create_board_ex,
    get_board_ex,
    get_board_features,
    get_visible_board,
    list_board_applications,
    list_my_board_applications,
    list_visible_boards,
    review_application,
    submit_application,
    unban_user,
    update_board_ex,
    update_board_features,
)
from app.modules.content.models import Board
from app.modules.rbac.deps import RequirePermission
from app.modules.rbac.permissions import Permission
from app.modules.rbac.service import check_owner, user_has_permission
from app.ports import admin_guard as admin_guard_port
from app.ports.authz import get_current_user

CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]
# 危险操作（审核通过/驳回等破坏性写操作）：需已通过 2FA 且信任未过期（1 小时）；
# 2FA 之上再叠加 boards_review_application 权限点（handler 内判定）。
Admin2FADep = Annotated[CurrentUser, admin_guard_port.require_admin_2fa()]


def _status() -> ModuleStatus:
    return ModuleStatus(
        module="boards",
        status="implemented",
        responsibility="主题板块：帖子/专栏按板块组织，板块申请与负责人流，禁言与发言准入。",
        next_steps=[
            "前端板块页接线（forum/column 改用 boardId）",
            "积分/通知联动（阶段4）",
            "板块聚合页（按 board_id 拉 qa/projects/exam 内容）",
        ],
    )


router = APIRouter(prefix="/boards", tags=["content", "boards"])


@router.get("/{board_id}/features", response_model=ApiResp[dict[str, bool]])
@respond
async def read_board_features(
    board_id: uuid.UUID,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, bool]:
    """公开读资源级功能开关；板块不存在 404。"""
    return await get_board_features(db, board_id)


@router.patch("/{board_id}/features", response_model=ApiResp[dict[str, bool]])
@respond
async def patch_board_features(
    board_id: uuid.UUID,
    patch: FeaturesPatch,
    cur: CurrentUserDep,
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    """板块 owner 或持 ``board.owner_manage`` 的管理员合并写入；不存在 404。

    先取板块再判权，避免 ``check_owner`` 对缺失资源报 403 掩盖 404。
    """
    await get_board_ex(db, board_id)
    await check_owner(
        db, cur, board_id, Board, "owner_id", Permission.board_owner_manage
    )
    return await update_board_features(db, board_id, patch.root)


@router.get("/status", response_model=ModuleStatus)
async def boards_status() -> ModuleStatus:
    return _status()


# 管理端
@router.post("", response_model=ApiResp[BoardOut])
@respond
async def admin_create_board(
    info: BoardCreate,
    _cur: CurrentUser = RequirePermission(Permission.boards_manage),
    db: AsyncSession = Depends(get_session),
) -> BoardOut:
    return await create_board_ex(db, info, owner_id=None)


@router.get("/applications", response_model=ApiResp[PageData[BoardApplicationOut]])
@respond
async def admin_list_applications(
    _cur: CurrentUser = RequirePermission(Permission.boards_review_application),
    pag: PaginateParams = Depends(PaginateDep()),
    status: str | None = Query(default="pending"),
    db: AsyncSession = Depends(get_read_session),
) -> PageData[BoardApplicationOut]:
    """后台审核列表：默认待审，按提交时间先到先审。"""
    return await list_board_applications(
        db, page=pag.page, limit=pag.limit, status=status
    )


@router.get("/applications/me", response_model=ApiResp[list[BoardApplicationOut]])
@respond
async def my_board_applications(
    cur: CurrentUserDep,
    db: AsyncSession = Depends(get_read_session),
) -> list[BoardApplicationOut]:
    """申请人视角：本人提交的板块申请（状态 / 审核意见 / 提交与审核时间）。"""
    return await list_my_board_applications(db, cur.id)


@router.post("/applications", response_model=ApiResp[BoardApplicationOut])
@respond
async def submit_app(
    info: BoardApplicationCreate,
    cur: CurrentUser = RequirePermission(Permission.boards_create_application),
    db: AsyncSession = Depends(get_session),
) -> BoardApplicationOut:
    return await submit_application(db, cur.id, info)


@router.post(
    "/applications/{app_id}/review", response_model=ApiResp[BoardApplicationOut]
)
@respond
async def review_app(
    app_id: uuid.UUID,
    body: ReviewBoardApplicationRequest,
    _cur: Admin2FADep,
    db: AsyncSession = Depends(get_session),
) -> BoardApplicationOut:
    if not await user_has_permission(db, _cur, Permission.boards_review_application):
        raise BizError(CommonErr.FORBIDDEN)
    return await review_application(db, app_id, _cur.id, body)


# 负责人
@router.patch("/{board_id}", response_model=ApiResp[BoardOut])
@respond
async def owner_update_board(
    board_id: uuid.UUID,
    patch: BoardUpdate,
    cur: CurrentUserDep,
    db: AsyncSession = Depends(get_session),
) -> BoardOut | tuple[ErrCode, dict[str, Any]]:
    # 对象级权限：板块属主放行，或拥有 board_owner_manage（super_admin 代管）放行。
    delegated = await check_owner(
        db, cur, board_id, Board, "owner_id", Permission.board_owner_manage
    )
    # 乐观锁冲突（蓝图 §6.1）：同 patch_article，转 (errcode, 当前值) 元组带出 409 + data。
    try:
        return await update_board_ex(db, board_id, cur.id, patch, is_admin=delegated)
    except VersionConflictError as exc:
        return (exc.errcode, exc.current)


@router.post("/{board_id}/bans", response_model=ApiResp[dict[str, bool]])
@respond
async def ban(
    board_id: uuid.UUID,
    body: BanRequest,
    cur: CurrentUserDep,
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    delegated = await check_owner(
        db, cur, board_id, Board, "owner_id", Permission.board_owner_manage
    )
    board = await get_board_ex(db, board_id)
    await ban_user(db, board, cur.id, body, is_admin=delegated)
    return {"ok": True}


@router.delete(
    "/{board_id}/bans/{target_user_id}", response_model=ApiResp[dict[str, bool]]
)
@respond
async def unban(
    board_id: uuid.UUID,
    target_user_id: uuid.UUID,
    cur: CurrentUserDep,
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    delegated = await check_owner(
        db, cur, board_id, Board, "owner_id", Permission.board_owner_manage
    )
    board = await get_board_ex(db, board_id)
    await unban_user(db, board, cur.id, target_user_id, is_admin=delegated)
    return {"ok": True}


# ———————— 公开读（匿名可访问） ————————
# 刻意声明在所有字面量路径（/status、/applications、/applications/me）**之后**：
# FastAPI 按声明顺序匹配，`GET /{board_id}` 若提前会把这些字面量路径当成 uuid 吞掉。


@router.get("", response_model=ApiResp[list[BoardOut]])
@respond
async def public_list_boards(
    db: AsyncSession = Depends(get_read_session),
) -> list[BoardOut]:
    """公开板块列表（板块广场）：仅在用且公开的板块，按 id 升序。

    与 GraphQL ``boards`` 字段的全量口径不同——那里含停用与私有板块，供管理端使用。
    """
    return await list_visible_boards(db)


@router.get("/{board_id}", response_model=ApiResp[BoardOut])
@respond
async def public_get_board(
    board_id: uuid.UUID,
    db: AsyncSession = Depends(get_read_session),
) -> BoardOut:
    """公开板块详情；不存在或不可见统一 404（不泄露「该 id 存在但你看不见」）。"""
    return await get_visible_board(db, board_id)
