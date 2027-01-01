"""columns 行为测试（M3.B S5 拆库 dual 真 PG 迁移版）。

拆库后业务库(Base 无 users)不再有 User/Profile；列显示只带裸 int owner_id/author_id。
凡"需要一名用户身份"(service 传 user_id / 或走 HTTP 鉴权) 的用例注入 ``auth_db``：
- ``_au(auth_db,...)`` 建 auth realm 用户返回稳定 ``AuthUser``，以其裸 ``.id`` 给业务列；
- HTTP 路由用例额外注入 ``auth_seam_realm``(deps 跨 realm 裁 current user role/level)。
权限点(columns.application_create / columns.*) 与用户同在 auth realm（``auth_db``）。

真双 PG(lkm / lkm_auth) schema-per-test 跑绿。
"""

import datetime as dt
import json
import uuid
from typing import Any

import pytest
from auth.errors import AuthErr
from auth.models import AuditLog
from auth.security import create_access_token
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import now_iso
from app.err import BizError, CommonErr
from app.modules.columns.column_models import ColumnApplicationStatus
from app.modules.columns.errors import ColumnErr
from app.modules.columns.models import ColumnApplication, ColumnPostApplication
from app.modules.columns.schemas import (
    ColumnApplicationCreate,
    ColumnApplicationInfo,
    ColumnApplicationReview,
    ColumnPostApplicationReview,
    ColumnPostCreate,
    ColumnPostInfo,
)
from app.modules.columns.service import (
    create_application,
    create_post,
    get_application,
    get_column,
    get_post,
    list_applications,
    list_columns,
    list_my_column_applications,
    list_posts,
    review_application,
    review_post_application,
)
from tests.conftest import AuthUser, auth_user_uid


@pytest.fixture(autouse=True)
async def _review_audit_seam(auth_seam_realm: None) -> None:
    """审核动作现在写 ``review_column_application`` 审计（auth 独立库）→ 本模块统一启用 seam。

    ``_approved_column`` 这类夹具内部也会触发审核，逐用例声明容易漏配；seam 下审计替身
    直写本测 auth schema，业务 db 不再尝试 INSERT ``audit_logs``（那里没有这张表）。
    """


# db 与 client fixture 均由 tests/conftest.py 提供（business realm schema + httpx.AsyncClient）
# auth_db 亦为 conftest：各测试在自己的 auth schema 以 auth_user_uid 造真实 auth 用户。

# 合法的 uuid7 形态（第 3 段以 7 开头、第 4 段以 8 开头），用于"不存在"的 id 用例。
_MISSING_ID = uuid.UUID("00000000-0000-7000-8000-000000000999")


async def _au(
    auth_db: AsyncSession,
    username: str = "alice",
    email: str | None = None,
    nickname: str | None = None,
    account_level: str = "normal",
    role: str = "member",
) -> AuthUser:
    return await auth_user_uid(
        auth_db,
        username=username,
        email=email or f"{username}@example.com",
        nickname=nickname,
        account_level=account_level,
        role=role,
    )


async def _grant(db: AsyncSession, role_name: str, *perms: str) -> None:
    from auth.models import RolePermission

    for p in perms:
        db.add(RolePermission(role_name=role_name, permission=p))
    await db.flush()


async def _application(db: AsyncSession, user_id: uuid.UUID) -> ColumnApplicationInfo:
    return await create_application(
        db,
        user_id,
        ColumnApplicationCreate(
            title="数学思维训练",
            description="面向高中生的数学思维和解题方法专栏。",
            reason="希望长期整理数学学习笔记。",
        ),
    )


async def _approved_column(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    application = await _application(db, user_id=user_id)
    result: dict[str, Any] = await review_application(
        db,
        application.id,
        ColumnApplicationReview(
            status=ColumnApplicationStatus.APPROVED,
            review_note="方向明确，允许开设。",
        ),
        user_id,
    )
    return result["column"]


async def _post(
    db: AsyncSession, column_id: uuid.UUID, author_id: uuid.UUID
) -> ColumnPostInfo:
    return await create_post(
        db,
        column_id,
        ColumnPostCreate(
            title="如何建立函数思想",
            summary="从变量关系和图像理解入门函数思想。",
            content="函数思想的核心，是用变化关系理解问题。",
        ),
        author_id,
    )


class TestColumnApplications:
    async def should_create_application(self, db: AsyncSession, auth_db: AsyncSession):
        user = await _au(auth_db)

        application = await _application(db, user_id=user.id)

        assert isinstance(application.id, uuid.UUID)
        assert application.user_id == user.id
        assert application.status == ColumnApplicationStatus.PENDING

    async def should_list_applications(self, db: AsyncSession, auth_db: AsyncSession):
        user = await _au(auth_db)
        await _application(db, user_id=user.id)

        applications = await list_applications(db)
        assert applications.total == 1
        assert applications.items[0].title == "数学思维训练"

        pending = await list_applications(db, status="pending")
        assert pending.total == 1
        approved = await list_applications(db, status="approved")
        assert approved.total == 0

    async def should_list_only_my_applications(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        other = await _au(auth_db, username="someone_else")
        mine = await _application(db, user_id=user.id)
        await _application(db, user_id=other.id)

        rows = await list_my_column_applications(db, user.id)

        assert [row.id for row in rows] == [mine.id]
        assert rows[0].status == ColumnApplicationStatus.PENDING
        assert rows[0].review_note is None
        assert rows[0].created_at is not None

    async def should_reject_second_pending_application(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        await _application(db, user_id=user.id)

        with pytest.raises(BizError) as exc:
            await _application(db, user_id=user.id)

        assert exc.value.errcode == ColumnErr.APPLICATION_PENDING_EXISTS

    async def should_enforce_cooldown_after_rejection(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        reviewer = await _au(
            auth_db, username="cooldown_reviewer", account_level="admin"
        )
        application = await _application(db, user_id=user.id)
        await review_application(
            db,
            application.id,
            ColumnApplicationReview(
                status=ColumnApplicationStatus.REJECTED, review_note="暂不符合"
            ),
            reviewer.id,
        )

        with pytest.raises(BizError) as exc:
            await _application(db, user_id=user.id)

        assert exc.value.errcode == ColumnErr.APPLICATION_COOLDOWN
        assert exc.value.headers is not None
        assert int(exc.value.headers["Retry-After"]) > 0

    async def should_allow_reapply_after_cooldown(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        reviewer = await _au(auth_db, username="later_reviewer", account_level="admin")
        application = await _application(db, user_id=user.id)
        await review_application(
            db,
            application.id,
            ColumnApplicationReview(status=ColumnApplicationStatus.REJECTED),
            reviewer.id,
        )
        row = await db.get(ColumnApplication, application.id)
        assert row is not None
        row.reviewed_at = now_iso() - dt.timedelta(hours=25)
        await db.flush()

        again = await _application(db, user_id=user.id)

        assert again.status == ColumnApplicationStatus.PENDING

    async def should_get_application(self, db: AsyncSession, auth_db: AsyncSession):
        user = await _au(auth_db)
        application = await _application(db, user_id=user.id)

        found = await get_application(db, application.id)

        assert found.id == application.id

    async def should_reject_nonexistent_application(self, db: AsyncSession):
        with pytest.raises(BizError) as exc:
            await get_application(db, _MISSING_ID)

        assert exc.value.errcode == ColumnErr.APPLICATION_NOT_FOUND


class TestColumnReview:
    async def should_create_column_when_application_is_approved(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        reviewer = await _au(auth_db, username="column_reviewer", account_level="admin")
        application = await _application(db, user_id=user.id)

        result: dict[str, Any] = await review_application(
            db,
            application.id,
            ColumnApplicationReview(
                status=ColumnApplicationStatus.APPROVED, review_note="方向明确"
            ),
            reviewer.id,
        )

        assert result["application"]["status"] == ColumnApplicationStatus.APPROVED
        assert isinstance(result["column"]["id"], uuid.UUID)
        assert result["column"]["owner_id"] == user.id
        assert result["column"]["application_id"] == application.id
        audit = (
            await auth_db.execute(
                select(AuditLog).where(AuditLog.action == "review_column_application")
            )
        ).scalar_one()
        assert audit.user_id == reviewer.id
        payload = json.loads(audit.detail or "{}")
        assert payload["target_id"] == str(application.id)
        assert payload["applicant_id"] == str(user.id)
        assert payload["decision"] == "approved"
        assert payload["reason"] == "方向明确"

    async def should_not_create_column_when_application_is_rejected(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        application = await _application(db, user_id=user.id)

        result: dict[str, Any] = await review_application(
            db,
            application.id,
            ColumnApplicationReview(
                status=ColumnApplicationStatus.REJECTED,
                review_note="内容方向还不够清晰。",
            ),
            user.id,
        )

        assert result["application"]["status"] == ColumnApplicationStatus.REJECTED
        assert result["column"] is None
        assert (await list_columns(db)).items == []

    async def should_reject_reviewing_already_reviewed_application(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        application = await _application(db, user_id=user.id)
        review = ColumnApplicationReview(status=ColumnApplicationStatus.APPROVED)

        await review_application(db, application.id, review, user.id)

        with pytest.raises(BizError) as exc:
            await review_application(db, application.id, review, user.id)

        assert exc.value.errcode == ColumnErr.APPLICATION_ALREADY_REVIEWED


class TestColumns:
    async def should_list_columns(self, db: AsyncSession, auth_db: AsyncSession):
        user = await _au(auth_db)
        await _approved_column(db, user_id=user.id)

        columns = await list_columns(db)

        assert columns.total == 1
        assert columns.items[0].title == "数学思维训练"

    async def should_get_column(self, db: AsyncSession, auth_db: AsyncSession):
        user = await _au(auth_db)
        column = await _approved_column(db, user_id=user.id)

        found = await get_column(db, column["id"])

        assert found.id == column["id"]

    async def should_reject_nonexistent_column(self, db: AsyncSession):
        with pytest.raises(BizError) as exc:
            await get_column(db, _MISSING_ID)

        assert exc.value.errcode == ColumnErr.NOT_FOUND


class TestColumnPosts:
    async def should_create_post(self, db: AsyncSession, auth_db: AsyncSession):
        user = await _au(auth_db)
        column = await _approved_column(db, user_id=user.id)

        post = await _post(db, column_id=column["id"], author_id=user.id)

        assert isinstance(post.id, uuid.UUID)
        assert post.column_id == column["id"]
        assert post.author_id == user.id
        assert post.status == "published"

    async def should_list_posts_under_column(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        column = await _approved_column(db, user_id=user.id)
        await _post(db, column_id=column["id"], author_id=user.id)

        posts = await list_posts(db, column["id"])

        assert posts.total == 1
        assert posts.items[0].title == "如何建立函数思想"

    async def should_get_post_with_column_scope(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        column = await _approved_column(db, user_id=user.id)
        post = await _post(db, column_id=column["id"], author_id=user.id)

        found = await get_post(db, post.id, column_id=column["id"])

        assert found.id == post.id

    async def should_reject_post_from_wrong_column_scope(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)
        column = await _approved_column(db, user_id=user.id)
        post = await _post(db, column_id=column["id"], author_id=user.id)

        with pytest.raises(BizError) as exc:
            await get_post(db, post.id, column_id=_MISSING_ID)

        assert exc.value.errcode == ColumnErr.POST_NOT_FOUND

    async def should_reject_post_for_nonexistent_column(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        user = await _au(auth_db)

        with pytest.raises(BizError) as exc:
            await _post(db, column_id=_MISSING_ID, author_id=user.id)

        assert exc.value.errcode == ColumnErr.NOT_FOUND


class TestColumnRoutes:
    async def _setup_user(
        self, db: AsyncSession, auth_db: AsyncSession, grant: bool = True
    ) -> AuthUser:
        """建 auth realm 用户并授 columns.application_create（供发帖/申请路 macth）。"""
        if grant:
            await _grant(auth_db, "normal:member", "columns.application_create")
        return await _au(
            auth_db,
            username="testuser",
            email="test@example.com",
            nickname="testuser",
            account_level="normal",
            role="member",
        )

    async def should_reject_application_without_auth_header(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        application_data: dict[str, Any] = {
            "title": "数学思维训练",
            "description": "面向高中生的数学思维和解题方法专栏。",
            "reason": "希望长期整理数学学习笔记。",
        }

        response = await client.post(
            "/api/v1/content/columns/applications", json=application_data
        )

        assert response.status_code == 403
        assert response.json()["code"] == CommonErr.FORBIDDEN

    async def should_accept_application_when_token_user_matches_body_user(
        self,
        client: AsyncClient,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        user = await self._setup_user(db, auth_db)
        resp = await client.post(
            "/api/v1/content/columns/applications",
            headers={"Authorization": f"Bearer {user.token}"},
            json={
                "title": "数学专栏",
                "description": "整理数学学习内容。",
                "reason": "长期输出学习笔记。",
            },
        )

        assert resp.status_code == 200
        assert resp.json()["code"] == 0
        assert resp.json()["data"]["user_id"] == str(user.id)

    async def should_reject_applications_list_for_non_admin(
        self,
        client: AsyncClient,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        user = await self._setup_user(db, auth_db)
        resp = await client.get(
            "/api/v1/content/columns/applications",
            headers={"Authorization": f"Bearer {user.token}"},
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == AuthErr.ACCOUNT_LEVEL_INSUFFICIENT

    async def should_return_only_own_applications(
        self,
        client: AsyncClient,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        """``/applications/me`` 不被 ``/applications/{id}`` 吞掉，且只回本人行。"""
        user = await self._setup_user(db, auth_db)
        other = await _au(auth_db, username="http_other")
        mine = await _application(db, user_id=user.id)
        await _application(db, user_id=other.id)

        resp = await client.get(
            "/api/v1/content/columns/applications/me",
            headers={"Authorization": f"Bearer {user.token}"},
        )

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert [item["id"] for item in data] == [str(mine.id)]
        assert data[0]["status"] == "pending"
        assert data[0]["review_note"] is None

    async def should_return_retry_after_in_cooldown(
        self,
        client: AsyncClient,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        """冷却期内再次提交：429 + Retry-After（秒）+ 语义化错误码。"""
        user = await self._setup_user(db, auth_db)
        reviewer = await _au(
            auth_db, username="http_cooldown_reviewer", account_level="admin"
        )
        application = await _application(db, user_id=user.id)
        await review_application(
            db,
            application.id,
            ColumnApplicationReview(
                status=ColumnApplicationStatus.REJECTED, review_note="暂不符合"
            ),
            reviewer.id,
        )

        resp = await client.post(
            "/api/v1/content/columns/applications",
            headers={"Authorization": f"Bearer {user.token}"},
            json={
                "title": "再试一次",
                "description": "补充说明。",
                "reason": "希望重新申请。",
            },
        )

        assert resp.status_code == 429
        assert int(resp.headers["retry-after"]) > 0
        assert resp.json()["code"] == ColumnErr.APPLICATION_COOLDOWN

    async def should_reject_my_applications_without_auth(
        self, client: AsyncClient, db: AsyncSession
    ) -> None:
        resp = await client.get("/api/v1/content/columns/applications/me")
        assert resp.status_code == 403
        assert resp.json()["code"] == CommonErr.FORBIDDEN

    async def should_reject_review_for_non_admin(
        self,
        client: AsyncClient,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        # review 走后台 cookie 会话（require_admin_2fa）：普通用户无 admin cookie → FORBIDDEN，
        # 而非旧前台 RequireLevel(admin) 的 ACCOUNT_LEVEL_INSUFFICIENT。与 boards/projects 审核一致。
        user = await self._setup_user(db, auth_db)
        application = await _application(db, user_id=user.id)
        resp = await client.post(
            f"/api/v1/content/columns/applications/{application.id}/review",
            json={"status": "approved"},
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == CommonErr.FORBIDDEN

    async def should_reject_post_for_non_owner(
        self,
        client: AsyncClient,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        owner = await _au(auth_db, username="col_owner", role="columnist")
        await _grant(auth_db, "normal:columnist", "columns.publish")
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])
        intruder = await _au(auth_db, username="intruder", role="columnist")
        token = create_access_token(
            user_id=intruder.id, account_level="normal", role="member"
        )
        resp = await client.post(
            f"/api/v1/content/columns/{column['id']}/posts",
            headers={"Authorization": f"Bearer {token}"},
            json={"title": "越权帖", "content": "x"},
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == CommonErr.FORBIDDEN


class TestColumnPostApplications:
    """columnMode 统一后的文章投稿契约：join_existing 直挂 / apply 待审。

    帖子经由 ``posts.create_post`` 建（真实 create 链路，含 _apply_column_participation）。
    """

    @staticmethod
    async def _post(
        db: AsyncSession,
        author_id: uuid.UUID,
        *,
        column_mode: str | None = None,
        column_apply_id: str | None = None,
        column_apply_note: str | None = None,
    ):
        from app.modules.posts.schemas import PostCreate
        from app.modules.posts.service import create_post as posts_create_post

        payload = PostCreate(
            title="一篇想挂专栏的文章",
            content="正文内容。",
            published_at=dt.datetime.now(dt.UTC),
            column_mode=column_mode,
            column_apply_id=column_apply_id,
            column_apply_note=column_apply_note,
        )
        return await posts_create_post(
            db, account_id=author_id, organization_name=None, payload=payload
        )

    async def should_join_existing_own_column(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])

        post = await self._post(
            db, owner.id, column_mode="join_existing", column_apply_id=column["id"]
        )

        assert post.column_id is not None
        assert str(post.column_id) == column["id"]

    async def should_reject_join_existing_for_non_owner(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])
        author = await _au(auth_db, username="post_author")

        with pytest.raises(BizError) as exc:
            await self._post(
                db, author.id, column_mode="join_existing", column_apply_id=column["id"]
            )

        assert exc.value.errcode == CommonErr.FORBIDDEN

    async def should_reject_join_existing_for_missing_column(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        author = await _au(auth_db)

        with pytest.raises(BizError) as exc:
            await self._post(
                db, author.id, column_mode="join_existing", column_apply_id=str(_MISSING_ID)
            )

        assert exc.value.errcode == CommonErr.NOT_FOUND

    async def should_clear_column_on_mode_none(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])
        post = await self._post(
            db, owner.id, column_mode="join_existing", column_apply_id=column["id"]
        )

        from app.modules.posts.schemas import PostUpdate
        from app.modules.posts.service import update_post as posts_update_post

        await posts_update_post(
            db,
            account_id=owner.id,
            post=post,
            payload=PostUpdate(column_mode="none"),
        )

        assert post.column_id is None

    async def should_create_pending_application(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])
        author = await _au(auth_db, username="post_author")

        post = await self._post(
            db,
            author.id,
            column_mode="apply",
            column_apply_id=column["id"],
            column_apply_note="与专栏主题契合。",
        )

        assert post.column_id is None
        rows = (
            await db.execute(select(ColumnPostApplication))
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].status == ColumnApplicationStatus.PENDING
        assert rows[0].post_id == post.id
        assert str(rows[0].column_id) == column["id"]
        assert rows[0].note == "与专栏主题契合。"

    async def should_replace_pending_application_target(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        first = await _approved_column(db, user_id=owner.id)
        first["id"] = str(first["id"])
        second = await _approved_column(db, user_id=owner.id)
        second["id"] = str(second["id"])
        author = await _au(auth_db, username="post_author")

        await self._post(
            db, author.id, column_mode="apply", column_apply_id=first["id"]
        )
        post2 = await self._post(
            db, author.id, column_mode="apply", column_apply_id=second["id"]
        )

        # 第一篇的申请仍在（每帖一条 pending）；第二篇改投目标后指向 second。
        rows = (
            await db.execute(
                select(ColumnPostApplication).where(
                    ColumnPostApplication.post_id == post2.id
                )
            )
        ).scalars().all()
        assert len(rows) == 1
        assert str(rows[0].column_id) == second["id"]

    async def should_reject_apply_to_own_column(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])

        with pytest.raises(BizError) as exc:
            await self._post(
                db, owner.id, column_mode="apply", column_apply_id=column["id"]
            )

        assert exc.value.errcode == ColumnErr.POST_APPLICATION_SELF

    async def should_approve_application_and_attach_column(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])
        author = await _au(auth_db, username="post_author")
        post = await self._post(
            db,
            author.id,
            column_mode="apply",
            column_apply_id=column["id"],
        )
        application = (
            await db.execute(
                select(ColumnPostApplication).where(
                    ColumnPostApplication.post_id == post.id
                )
            )
        ).scalars().one()

        result = await review_post_application(
            db,
            application.id,
            ColumnPostApplicationReview(status=ColumnApplicationStatus.APPROVED),
            owner.id,
        )

        assert result.status == ColumnApplicationStatus.APPROVED
        assert post.column_id is not None
        assert str(post.column_id) == column["id"]

    async def should_reject_non_owner_review(
        self, db: AsyncSession, auth_db: AsyncSession
    ):
        owner = await _au(auth_db)
        column = await _approved_column(db, user_id=owner.id)
        column["id"] = str(column["id"])
        author = await _au(auth_db, username="post_author")
        post = await self._post(
            db, author.id, column_mode="apply", column_apply_id=column["id"]
        )
        application = (
            await db.execute(
                select(ColumnPostApplication).where(
                    ColumnPostApplication.post_id == post.id
                )
            )
        ).scalars().one()

        with pytest.raises(BizError) as exc:
            await review_post_application(
                db,
                application.id,
                ColumnPostApplicationReview(status=ColumnApplicationStatus.APPROVED),
                author.id,
            )

        assert exc.value.errcode == ColumnErr.POST_APPLICATION_FORBIDDEN


def should_test():
    pass
