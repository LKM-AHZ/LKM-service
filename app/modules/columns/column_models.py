from enum import StrEnum


class ColumnApplicationStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ColumnStatus(StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ColumnPostStatus(StrEnum):
    """对外连载 DTO 的兼容状态（连载本体已收敛进 ``content_items``）。

    ``content_items.status`` 另有 ``pending`` / ``rejected``：一并映射为 ``draft``
    （都不在公开读口暴露），``archived`` 读回为 ``draft``。
    """

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


COLUMN_TABLE_PLAN = {
    "column_applications": [
        "id",
        "user_id",
        "title",
        "description",
        "reason",
        "status",
        "reviewer_id",
        "review_note",
        "created_at",
        "reviewed_at",
    ],
    "columns": [
        "id",
        "owner_id",
        "title",
        "description",
        "slug",
        "cover_url",
        "author_name",
        "author_title",
        "author_bio",
        "avatar_url",
        "is_verified",
        "follower_count",
        "like_count",
        "subscribe_count",
        "article_count",
        "tags",
        "badges",
        "board_id",
        "status",
        "created_at",
        "updated_at",
    ],
}
