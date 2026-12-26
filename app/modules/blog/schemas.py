import datetime
import uuid
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm.collections import InstrumentedList

from app.contracts import ProfileInfo
from app.modules.blog.models import BlogSeriesStatus

# ---- request schemas ----


class BlogSeriesCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    cover_url: str | None = None
    slug: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )


class BlogSeriesUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    cover_url: str | None = None
    status: BlogSeriesStatus | None = None


class BlogCommentCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    parent_id: uuid.UUID | None = None


# ---- response schemas ----


class BlogStarStatus(BaseModel):
    starred: bool
    star_count: int


class BlogSeriesInfo(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
    title: str
    description: str | None = None
    cover_url: str | None = None
    slug: str
    status: BlogSeriesStatus = BlogSeriesStatus.ACTIVE
    created_at: datetime.datetime
    updated_at: datetime.datetime
    star_count: int = 0
    is_starred: bool = False


class BlogSeriesDetail(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(from_attributes=True)

    id: uuid.UUID
    owner_id: uuid.UUID
    title: str
    description: str | None = None
    cover_url: str | None = None
    slug: str
    status: BlogSeriesStatus = BlogSeriesStatus.ACTIVE
    created_at: datetime.datetime
    updated_at: datetime.datetime
    star_count: int = 0
    is_starred: bool = False
    file_tree: list[dict[str, Any]] | None = None


class BlogCommentInfo(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    series_id: uuid.UUID
    content: str
    parent_id: uuid.UUID | None = None
    created_at: datetime.datetime
    updated_at: datetime.datetime
    profile: ProfileInfo | None = None
    replies: list["BlogCommentInfo"] = Field(default_factory=list)

    @field_validator("replies", mode="before")
    @classmethod
    def _ignore_orm_replies(cls, v: Any) -> Any:
        if isinstance(v, InstrumentedList):
            return []
        return v


BlogCommentInfo.model_rebuild()


class SeriesFileWrite(BaseModel):
    content: str = Field(max_length=2 * 1024 * 1024)
    base_version: int = Field(ge=0)
    message: str | None = Field(default=None, max_length=1000)


class BlogFileInfo(BaseModel):
    filepath: str
    content: str
    version: int
    updated_at: datetime.datetime


class BlogRevisionInfo(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(from_attributes=True)

    version: int
    author_id: uuid.UUID | None
    message: str | None
    created_at: datetime.datetime


class BlogRevisionDetail(BlogRevisionInfo):
    content: str


class SeriesFileRestore(BaseModel):
    filepath: str = Field(min_length=1, max_length=500)
    version: int = Field(ge=1)
    base_version: int = Field(ge=1)


class SeriesPublish(BaseModel):
    base_version: int = Field(ge=1)
    filepath: str
    override: dict[str, Any] | None = None
