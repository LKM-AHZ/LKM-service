"""板块归属（board_id）与 feed 按 board_ids 过滤。

覆盖三件事：
1. qa / projects / exam 建/改时校验板块**公开可见**（停用/私有板块拒收）；
2. 项目申请把板块带到审核通过的 Project 上；三模块列表都支持按 ``board_id`` 筛；
3. feed 三个源（qa / projects / columns）在 follow 流下真正消费 ``board_ids`` 形参，
   并且挂在停用/私有板块上的条目不会进入公开时间线。
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.err import BizError
from app.modules.columns.models import Column
from app.modules.content.models import ContentItem
from app.modules.content.models import Board, ContentItem
from app.modules.exam.errors import ExamErr
from app.modules.exam.models import Exam
from app.modules.exam.schemas import ExamCreate, QuestionCreate
from app.modules.exam.service import create_exam_ex, list_admin_exams
from app.modules.projects.errors import ProjectErr
from app.modules.projects.models import Project
from app.modules.projects.schemas import (
    ProjectApplicationCreate,
    ProjectPatch,
    ReviewProjectApplicationRequest,
)
from app.modules.projects.service import (
    list_projects,
    review_application,
    submit_application,
    update_project,
)
from app.modules.qa import feed_api as qa_feed
from app.modules.qa.errors import QaErr
from app.modules.qa.schemas import QuestionCreate as QaQuestionCreate
from app.modules.qa.service import create_question, list_questions
from tests.conftest import auth_user_uid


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


async def _uid(auth_db: AsyncSession, name: str, *, level: str = "normal") -> uuid.UUID:
    u = await auth_user_uid(
        auth_db,
        username=name,
        email=f"{name}@e.com",
        nickname=name,
        account_level=level,
        role="member",
        with_token=False,
    )
    return u.id


def _exam_info(board_id: uuid.UUID | None, *, title: str = "板块竞赛") -> ExamCreate:
    return ExamCreate(
        type="competition",
        board_id=board_id,
        title=title,
        pass_score=10,
        questions=[
            QuestionCreate(
                kind="single",
                content="1+1=?",
                options=[{"key": "A", "text": "2"}, {"key": "B", "text": "3"}],
                answer="A",
                score=10,
            )
        ],
    )


class TestQaBoard:
    async def test_question_carries_board_and_filters(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        board = await _mk_board(db, "qa-board-a")
        other = await _mk_board(db, "qa-board-b")
        asker = await _uid(auth_db, "qa-b1")
        q = await create_question(
            db,
            asker,
            QaQuestionCreate(title="t", situation="s", content="c", board_id=board.id),
        )
        assert q.board_id == board.id
        await create_question(
            db,
            asker,
            QaQuestionCreate(
                title="t2", situation="s2", content="c2", board_id=other.id
            ),
        )

        page = await list_questions(db, board_id=board.id)
        assert [i.id for i in page.items] == [q.id]

        # 同步到论坛的 content_items 也挂在同一板块（不再强制回落到自动建 qa 板块）。
        item = await db.scalar(
            select(ContentItem).where(ContentItem.qa_question_id == q.id)
        )
        assert item is not None
        assert item.board_id == board.id

    @pytest.mark.parametrize(
        ("status", "is_public"),
        [("inactive", True), ("active", False)],
    )
    async def test_invisible_board_rejected(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
        status: str,
        is_public: bool,
    ) -> None:
        hidden = await _mk_board(
            db, f"hidden-{status}-{is_public}", status=status, is_public=is_public
        )
        asker = await _uid(auth_db, f"qa-h-{status}-{is_public}")
        with pytest.raises(BizError) as exc:
            await create_question(
                db,
                asker,
                QaQuestionCreate(
                    title="t", situation="s", content="c", board_id=hidden.id
                ),
            )
        assert exc.value.errcode == QaErr.BOARD_NOT_FOUND


class TestProjectBoard:
    async def test_application_board_lands_on_project(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        board = await _mk_board(db, "proj-board-a")
        other = await _mk_board(db, "proj-board-b")
        applicant = await _uid(auth_db, "pj-b1")
        reviewer = await _uid(auth_db, "pj-rev", level="admin")

        app_ = await submit_application(
            db,
            applicant,
            ProjectApplicationCreate(
                title="项目一", summary="s", description="d", board_id=board.id
            ),
        )
        assert app_.board_id == board.id

        await review_application(
            db,
            app_.id,
            reviewer,
            ReviewProjectApplicationRequest(approve=True),
        )
        project = await db.scalar(
            select(Project).where(Project.applicant_id == applicant)
        )
        assert project is not None
        assert project.board_id == board.id

        listed = await list_projects(db, board_id=board.id)
        assert [p.id for p in listed] == [project.id]
        assert listed[0].board_id == board.id
        assert await list_projects(db, board_id=other.id) == []

    async def test_application_invalid_board_rejected(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        hidden = await _mk_board(db, "proj-hidden", is_public=False)
        applicant = await _uid(auth_db, "pj-h1")
        with pytest.raises(BizError) as exc:
            await submit_application(
                db,
                applicant,
                ProjectApplicationCreate(
                    title="项目二", summary="s", description="d", board_id=hidden.id
                ),
            )
        assert exc.value.errcode == ProjectErr.BOARD_NOT_FOUND

    async def test_patch_project_validates_board(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        board = await _mk_board(db, "proj-patch-ok")
        hidden = await _mk_board(db, "proj-patch-hidden", status="inactive")
        applicant = await _uid(auth_db, "pj-patch")
        reviewer = await _uid(auth_db, "pj-patch-rev", level="admin")
        app_ = await submit_application(
            db,
            applicant,
            ProjectApplicationCreate(title="项目三", summary="s", description="d"),
        )
        await review_application(
            db,
            app_.id,
            reviewer,
            ReviewProjectApplicationRequest(approve=True),
        )
        project = await db.scalar(
            select(Project).where(Project.applicant_id == applicant)
        )

        with pytest.raises(BizError) as exc:
            await update_project(
                db, project.id, applicant, ProjectPatch(board_id=hidden.id)
            )
        assert exc.value.errcode == ProjectErr.BOARD_NOT_FOUND

        out = await update_project(
            db, project.id, applicant, ProjectPatch(board_id=board.id)
        )
        assert out.board_id == board.id


class TestExamBoard:
    async def test_exam_carries_board_and_filters(self, db: AsyncSession) -> None:
        board = await _mk_board(db, "exam-board-a")
        other = await _mk_board(db, "exam-board-b")
        a = await create_exam_ex(db, _exam_info(board.id, title="竞赛 A"))
        b = await create_exam_ex(db, _exam_info(other.id, title="竞赛 B"))
        assert a.board_id == board.id

        # 新建卷默认未发布：用后台列表验 board_id 筛选（条件子句与公开列表同一份）。
        items, total = await list_admin_exams(db, board_id=board.id)
        assert total == 1
        assert [e.id for e in items] == [a.id]
        assert b.id not in {e.id for e in items}

        row = await db.scalar(select(Exam).where(Exam.id == a.id))
        assert row is not None and row.board_id == board.id

    async def test_exam_invalid_board_rejected(self, db: AsyncSession) -> None:
        hidden = await _mk_board(db, "exam-hidden", is_public=False)
        with pytest.raises(BizError) as exc:
            await create_exam_ex(db, _exam_info(hidden.id))
        assert exc.value.errcode == ExamErr.BOARD_NOT_FOUND


class TestFeedBoardIds:
    async def _exec(self, db: AsyncSession, stmt) -> list:
        return list((await db.execute(stmt)).scalars().all())

    async def test_qa_source_uses_board_ids(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        board_a = await _mk_board(db, "feed-qa-a")
        board_b = await _mk_board(db, "feed-qa-b")
        asker = await _uid(auth_db, "feed-qa-user")
        qa = await create_question(
            db,
            asker,
            QaQuestionCreate(
                title="a", situation="s", content="c", board_id=board_a.id
            ),
        )
        qb = await create_question(
            db,
            asker,
            QaQuestionCreate(
                title="b", situation="s", content="c", board_id=board_b.id
            ),
        )
        stmt = qa_feed.select_source(
            author_ids=set(),
            board_ids={board_a.id},
            before_time=None,
            before_id=None,
            after_time=None,
            after_id=None,
            limit=50,
        )
        rows = await self._exec(db, stmt)
        ids = {r.id for r in rows}
        assert qa.id in ids
        assert qb.id not in ids

    async def test_qa_source_hides_items_on_invisible_board(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        visible = await _mk_board(db, "feed-qa-vis")
        # 先建在公开板块，再转私有——覆盖「建后转私有」这条服务层建时校验拦不住的路径，
        # 必须由时间线的可见性过滤兜底，否则私有板块内容在公开流里继续露出。
        private = await _mk_board(db, "feed-qa-priv")
        asker = await _uid(auth_db, "feed-qa-user2")
        q_vis = await create_question(
            db,
            asker,
            QaQuestionCreate(
                title="v", situation="s", content="c", board_id=visible.id
            ),
        )
        q_priv = await create_question(
            db,
            asker,
            QaQuestionCreate(
                title="p", situation="s", content="c", board_id=private.id
            ),
        )
        private.is_public = False
        await db.flush()
        # 公开全站时间线（author_ids=None, board_ids=None）：私有板块上的提问不出现。
        stmt = qa_feed.select_source(
            author_ids=None,
            board_ids=None,
            before_time=None,
            before_id=None,
            after_time=None,
            after_id=None,
            limit=50,
        )
        ids = {r.id for r in await self._exec(db, stmt)}
        assert q_vis.id in ids
        assert q_priv.id not in ids

    async def test_project_source_uses_board_ids(
        self,
        db: AsyncSession,
        auth_db: AsyncSession,
        auth_seam_realm: None,
    ) -> None:
        from app.modules.projects import feed_api as projects_feed

        board_a = await _mk_board(db, "feed-pj-a")
        board_b = await _mk_board(db, "feed-pj-b")
        applicant = await _uid(auth_db, "feed-pj-user")
        reviewer = await _uid(auth_db, "feed-pj-rev", level="admin")
        ids: dict[str, uuid.UUID] = {}
        for key, bid in (("a", board_a.id), ("b", board_b.id)):
            app_ = await submit_application(
                db,
                applicant,
                ProjectApplicationCreate(
                    title=f"项目 {key}", summary="s", description="d", board_id=bid
                ),
            )
            await review_application(
                db,
                app_.id,
                reviewer,
                ReviewProjectApplicationRequest(approve=True),
            )
            project = await db.scalar(
                select(Project).where(
                    Project.applicant_id == applicant, Project.title == f"项目 {key}"
                )
            )
            assert project is not None
            ids[key] = project.id

        stmt = projects_feed.select_source(
            author_ids=set(),
            board_ids={board_a.id},
            before_time=None,
            before_id=None,
            after_time=None,
            after_id=None,
            limit=50,
        )
        got = {r.id for r in await self._exec(db, stmt)}
        assert ids["a"] in got
        assert ids["b"] not in got

    async def test_column_source_uses_column_board(self, db: AsyncSession) -> None:
        from app.modules.columns import feed_api as columns_feed

        board_a = await _mk_board(db, "feed-col-a")
        board_b = await _mk_board(db, "feed-col-b")
        author = uuid.uuid4()
        cols = {}
        posts = {}
        for key, bid in (("a", board_a.id), ("b", board_b.id)):
            col = Column(
                slug=f"col-{key}",
                title=f"专栏 {key}",
                description="d",
                owner_id=author,
                board_id=bid,
            )
            db.add(col)
            await db.flush()
            post = ContentItem(
                content_type="column_post",
                board_id=bid,
                column_id=col.id,
                author_id=author,
                title=f"连载 {key}",
                content="正文",
                excerpt="正文",
                status="published",
            )
            db.add(post)
            await db.flush()
            cols[key] = col
            posts[key] = post

        stmt = columns_feed.select_source(
            author_ids=set(),
            board_ids={board_a.id},
            before_time=None,
            before_id=None,
            after_time=None,
            after_id=None,
            limit=50,
        )
        got = {r.id for r in await self._exec(db, stmt)}
        assert posts["a"].id in got
        assert posts["b"].id not in got

    async def test_column_source_hides_invisible_board(self, db: AsyncSession) -> None:
        from app.modules.columns import feed_api as columns_feed

        visible = await _mk_board(db, "feed-col-vis")
        inactive = await _mk_board(db, "feed-col-inact", status="inactive")
        author = uuid.uuid4()
        post_ids = {}
        for key, bid in (("vis", visible.id), ("inact", inactive.id)):
            col = Column(
                slug=f"col-{key}",
                title=f"专栏 {key}",
                description="d",
                owner_id=author,
                board_id=bid,
            )
            db.add(col)
            await db.flush()
            post = ContentItem(
                content_type="column_post",
                board_id=bid,
                column_id=col.id,
                author_id=author,
                title=f"连载 {key}",
                content="正文",
                excerpt="正文",
                status="published",
            )
            db.add(post)
            await db.flush()
            post_ids[key] = post.id

        stmt = columns_feed.select_source(
            author_ids=None,
            board_ids=None,
            before_time=None,
            before_id=None,
            after_time=None,
            after_id=None,
            limit=50,
        )
        got = {r.id for r in await self._exec(db, stmt)}
        assert post_ids["vis"] in got
        assert post_ids["inact"] not in got
