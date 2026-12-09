import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.columns.models import Column, ColumnApplication
from app.modules.columns.schemas import (
    ColumnApplicationCreate,
    ColumnApplicationInfo,
    ColumnApplicationReview,
    ColumnPlanData,
    ColumnPostCreate,
    ColumnPostInfo,
    FeaturesPatch,
    ReviewResultData,
)
from app.modules.columns.service import (
    create_application,
    create_post,
    get_application,
    get_column,
    get_column_features,
    get_column_plan,
    list_applications,
    list_my_column_applications,
    review_application,
    update_column_features,
)
from app.modules.rbac.deps import RequirePermission
from app.modules.rbac.permissions import Permission
from app.modules.rbac.service import check_owner, user_has_permission
from core.common import (
    ApiResp,
    ModuleStatus,
    PageData,
    PaginateDep,
    PaginateParams,
)
from core.contracts import CurrentUser
from core.db.session import get_read_session, get_session
from core.err import BizError, CommonErr, respond
from core.ports import admin_guard as admin_guard_port
from core.ports.authz import RequireLevel, get_current_user

router = APIRouter(prefix="/content/columns", tags=["columns"])


@router.get("/{column_id}/features", response_model=ApiResp[dict[str, bool]])
@respond
async def read_column_features(
    column_id: uuid.UUID,
    db: AsyncSession = Depends(get_read_session),
) -> dict[str, bool]:
    """公开读资源级功能开关；专栏不存在 404。"""
    return await get_column_features(db, column_id)


@router.patch("/{column_id}/features", response_model=ApiResp[dict[str, bool]])
@respond
async def patch_column_features(
    column_id: uuid.UUID,
    patch: FeaturesPatch,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> dict[str, bool]:
    """专栏 owner 或持 ``column.owner_publish`` 的管理员合并写入；不存在 404。"""
    await get_column(db, column_id)
    await check_owner(
        db, cur, column_id, Column, "owner_id", Permission.column_owner_publish
    )
    return await update_column_features(db, column_id, patch.root)


@router.get("/status", response_model=ModuleStatus)
async def columns_status() -> ModuleStatus:
    return ModuleStatus(
        module="columns",
        status="implemented_minimal",
        responsibility="Handle column applications, approved columns, and column posts.",
        next_steps=[
            "Add authentication before write operations",
            "Restrict review APIs to administrators",
            "Add pagination, search, and board relation",
        ],
    )


@router.get("/plan", response_model=ApiResp[ColumnPlanData])
@respond
async def column_plan() -> dict[str, Any]:
    return get_column_plan()


@router.post("/applications", response_model=ApiResp[ColumnApplicationInfo])
@respond
async def apply_column(
    info: ColumnApplicationCreate,
    cur: CurrentUser = RequirePermission(Permission.columns_application_create),
    db: AsyncSession = Depends(get_session),
) -> ColumnApplicationInfo:
    return await create_application(db, cur.id, info)


@router.get("/applications", response_model=ApiResp[PageData[ColumnApplicationInfo]])
@respond
async def get_applications(
    cur: CurrentUser = RequireLevel("admin"),
    db: AsyncSession = Depends(get_read_session),
    pag: PaginateParams = Depends(PaginateDep()),
    status: str | None = Query(default=None),
) -> PageData[ColumnApplicationInfo]:
    if not await user_has_permission(db, cur, Permission.columns_application_review):
        raise BizError(CommonErr.FORBIDDEN)
    return await list_applications(db, page=pag.page, limit=pag.limit, status=status)


@router.get("/applications/me", response_model=ApiResp[list[ColumnApplicationInfo]])
@respond
async def my_column_applications(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[ColumnApplicationInfo]:
    """申请人视角：本人提交的专栏申请（状态 / 审核意见 / 提交与审核时间）。

    与管理员列表分开：本端点只看自己的行，不需要任何 review 权限点。必须注册在
    ``/applications/{application_id}`` 之前，否则 ``me`` 会被当成 UUID 路径参数。
    """
    return await list_my_column_applications(db, cur.id)


@router.get(
    "/applications/{application_id}", response_model=ApiResp[ColumnApplicationInfo]
)
@respond
async def get_application_detail(
    application_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ColumnApplicationInfo:
    # 申请人本人（column.owner_publish 判属主 app.user_id==cur.id）可看；super_admin
    # 持有 owner 权限点可代看任意申请详情；他人 403。
    await check_owner(
        db,
        cur,
        application_id,
        ColumnApplication,
        "user_id",
        Permission.column_owner_publish,
    )
    return await get_application(db, application_id)


@router.post(
    "/applications/{application_id}/review", response_model=ApiResp[ReviewResultData]
)
@respond
async def review_column_application(
    application_id: uuid.UUID,
    info: ColumnApplicationReview,
    cur: CurrentUser = admin_guard_port.require_admin_2fa(),
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not await user_has_permission(db, cur, Permission.columns_application_review):
        raise BizError(CommonErr.FORBIDDEN)
    # 职责分离：审核人不得是申请人本人。当前只有 super_admin 持审核点，属预防性护栏——
    # 将来若拆出「既可申请又可审核」的角色，没有这道检查就能自审自过。
    application = await get_application(db, application_id)
    if application.user_id == cur.id:
        raise BizError(CommonErr.FORBIDDEN, "不能审核自己提交的申请")
    return await review_application(db, application_id, info, cur.id)


@router.post("/{column_id}/posts", response_model=ApiResp[ColumnPostInfo])
@respond
async def publish_column_post(
    column_id: uuid.UUID,
    info: ColumnPostCreate,
    cur: CurrentUser = RequirePermission(Permission.columns_publish),
    db: AsyncSession = Depends(get_session),
) -> ColumnPostInfo:
    # 属主判定：普通博主（无 column.owner_publish）只能在**自己**专栏发
    # （column.owner_id==cur.id）；super_admin 持有 owner 权限点可代发任意专栏。
    # 先 get_column 保留「专栏不存在→NOT_FOUND」语义，再由 check_owner 做属主/代管判定。
    await get_column(db, column_id)
    await check_owner(
        db, cur, column_id, Column, "owner_id", Permission.column_owner_publish
    )
    return await create_post(db, column_id, info, cur.id)
