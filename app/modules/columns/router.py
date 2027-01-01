import uuid
from typing import Any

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
from app.db.session import get_read_session, get_session
from app.err import BizError, CommonErr, respond
from app.modules.columns.errors import ColumnErr
from app.modules.columns.models import Column, ColumnApplication
from app.modules.columns.schemas import (
    ColumnApplicationCreate,
    ColumnApplicationInfo,
    ColumnApplicationReview,
    ColumnPlanData,
    ColumnPostApplicationCreate,
    ColumnPostApplicationInfo,
    ColumnPostApplicationReview,
    ColumnPostCreate,
    ColumnPostInfo,
    FeaturesPatch,
    ReviewResultData,
)
from app.modules.columns.service import (
    create_application,
    create_post,
    create_post_application,
    get_application,
    get_column,
    get_column_features,
    get_column_plan,
    get_post_application,
    list_applications,
    list_column_post_applications,
    list_my_column_applications,
    list_my_post_applications,
    review_application,
    review_post_application,
    update_column_features,
)
from app.modules.rbac.deps import RequirePermission
from app.modules.rbac.permissions import Permission
from app.modules.rbac.service import check_owner, user_has_permission
from app.ports import admin_guard as admin_guard_port
from app.ports.authz import RequireLevel, get_current_user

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
        status="implemented",
        responsibility="Handle column applications, approved columns, and column posts.",
        next_steps=[
            "扩展专栏检索能力",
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


# ————— 文章投稿申请（columnMode=apply；字面路由先于动态段注册）—————


@router.post(
    "/post-applications", response_model=ApiResp[ColumnPostApplicationInfo]
)
@respond
async def submit_post_application(
    info: ColumnPostApplicationCreate,
    cur: CurrentUser = RequirePermission(Permission.columns_application_create),
    db: AsyncSession = Depends(get_session),
) -> ColumnPostApplicationInfo:
    return await create_post_application(
        db,
        column_id=info.column_id,
        post_id=info.post_id,
        account_id=cur.id,
        note=info.note,
    )


@router.get(
    "/post-applications/me", response_model=ApiResp[list[ColumnPostApplicationInfo]]
)
@respond
async def my_post_applications(
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> list[ColumnPostApplicationInfo]:
    return await list_my_post_applications(db, cur.id)


@router.get(
    "/post-applications/{application_id}",
    response_model=ApiResp[ColumnPostApplicationInfo],
)
@respond
async def get_post_application_detail(
    application_id: uuid.UUID,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_read_session),
) -> ColumnPostApplicationInfo:
    app = await get_post_application(db, application_id)
    column = await db.get(Column, app.column_id)
    if column is None:
        raise BizError(ColumnErr.NOT_FOUND)
    if column.owner_id != cur.id and app.account_id != cur.id:
        raise BizError(CommonErr.FORBIDDEN)
    return app


@router.get(
    "/{column_id}/post-applications",
    response_model=ApiResp[PageData[ColumnPostApplicationInfo]],
)
@respond
async def list_column_post_applications_route(
    column_id: uuid.UUID,
    status: str | None = Query(default=None),
    pag: PaginateParams = Depends(PaginateDep),
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> PageData[ColumnPostApplicationInfo]:
    return await list_column_post_applications(
        db,
        reviewer_id=cur.id,
        column_id=column_id,
        status=status,
        page=pag.page,
        limit=pag.limit,
    )


@router.post(
    "/post-applications/{application_id}/review",
    response_model=ApiResp[ColumnPostApplicationInfo],
)
@respond
async def review_column_post_application(
    application_id: uuid.UUID,
    info: ColumnPostApplicationReview,
    cur: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> ColumnPostApplicationInfo:
    # 仅专栏主理人可审（service 内按 column.owner_id 判定），无跨专栏越权面。
    return await review_post_application(db, application_id, info, cur.id)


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
