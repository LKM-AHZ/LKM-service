"""search REST 出参：命中项内联内容摘要与计数，避免前端逐条回拉详情（N+1）。"""

import datetime
import uuid

from pydantic import BaseModel


class SearchHit(BaseModel):
    """统一内容检索命中项（字段与内容列表项对齐，便于前端复用卡片渲染）。"""

    id: uuid.UUID
    content_type: str
    board_id: uuid.UUID | None
    title: str
    excerpt: str = ""
    slug: str | None = None
    author_id: uuid.UUID | None = None
    author_name: str = ""
    like_count: int
    comment_count: int
    view_count: int
    published_at: datetime.datetime | None = None
    created_at: datetime.datetime
    document_code: str | None = None
    version: int | None = None
    project_id: uuid.UUID | None = None
    # 目录型命中（board/project/column）的展示字段；内容命中保持默认缺席。
    description: str = ""
    tags: list[str] = []
    progress: int | None = None
    article_count: int | None = None
    follower_count: int | None = None


class SearchCounts(BaseModel):
    """统一搜索计数（缺口 4）：九类切换条的各类命中数，一次请求拿全。

    ``content`` 为全部已发布内容命中数；``content_by_type`` 按内容类型拆分
    （discussion/article/column_post/blog_post/qa）。账号与聊天信息暂不在服务端
    计数面：账号检索与消息检索是独立域（且消息是会话内私有数据），前端沿用
    各自入口，服务端不聚合。
    """

    content: int
    content_by_type: dict[str, int] = {}
    library_file: int
    board: int
    project: int
    column: int


class TagCount(BaseModel):
    """共现标签计数项。"""

    tag: str
    count: int


class TagStats(BaseModel):
    """标签统计（缺口 3）：严格命中内容数 + 高频共现标签。"""

    tag: str
    content_count: int
    related_tags: list[TagCount] = []


class ActivePerson(BaseModel):
    """活跃人员榜项：窗口内作者的发布与互动贡献。"""

    account_id: uuid.UUID
    name: str
    content_count: int
    engagement: int


class SearchSuggestion(BaseModel):
    """搜索联想项（缺口 7）：``kind`` 为 ``content``（命中内容标题）或 ``tag``（标签前缀）。

    ``hint`` 为展示辅助：内容项是 ``content_type``，标签项是近似相关内容数。
    """

    kind: str
    text: str
    hint: str = ""
    content_id: uuid.UUID | None = None
