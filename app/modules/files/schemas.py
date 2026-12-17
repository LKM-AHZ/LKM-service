import datetime
import uuid
from typing import ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.common import parse_tags
from app.modules.files.models import FileClassification


class FileCreate(BaseModel):
    original_name: str = Field(..., min_length=1, max_length=255)
    mime_type: str = Field(default="application/octet-stream", max_length=100)
    category_id: str = Field(default="", max_length=50)
    description: str = Field(default="", max_length=500)
    tags: list[str] = Field(default_factory=list)
    classification: FileClassification = FileClassification.PUBLIC
    project_id: uuid.UUID | None = None
    version_of: uuid.UUID | None = None
    chat_room_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("tags", mode="before")
    @classmethod
    def _normalize_tags(cls, v: object) -> list[str]:
        return parse_tags(v)

    @model_validator(mode="after")
    def _chat_upload(self) -> "FileCreate":
        if self.chat_room_id and (self.version_of or self.project_id):
            raise ValueError(
                "Chat attachments cannot be library versions/project files"
            )
        return self


class FileInfo(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(from_attributes=True)

    id: uuid.UUID
    original_name: str
    uploader_id: uuid.UUID
    uploader_name: str = ""
    mime_type: str
    size: int
    category_id: str
    category_name: str = ""
    description: str
    tags: list[str]
    status: str
    review_comment: str | None = None
    download_count: int
    view_count: int
    created_at: datetime.datetime
    document_code: str | None = None
    classification: FileClassification = FileClassification.PUBLIC
    project_id: uuid.UUID | None = None
    version: int = 1
    root_file_id: uuid.UUID | None = None
    archive_state: str = "active"
    backed_up_at: datetime.datetime | None = None
    chat_room_id: str | None = None
    expires_at: datetime.datetime | None = None
    library_file_id: uuid.UUID | None = None

    @field_validator("tags", mode="before")
    @classmethod
    def _parse_tags(cls, v: object) -> list[str]:
        return parse_tags(v)


class UploadInitResp(BaseModel):
    mode: Literal["direct", "sync"]
    upload_id: str | None = None  # direct 时
    presigned_url: str | None = None  # direct 时
    file: FileInfo | None = None  # 预留(当前 sync 前端回退 multipart, 故常 None)

    @model_validator(mode="after")
    def _check_direct_fields(self) -> "UploadInitResp":
        if self.mode == "direct" and not (self.upload_id and self.presigned_url):
            raise ValueError("direct 模式必须返回 upload_id 与 presigned_url")
        return self


class BatchReviewIn(BaseModel):
    """批量审核入参：同一决定、有限条数、逐条独立事务（部分成功）。"""

    file_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    status: Literal["approved", "rejected"]
    review_comment: str | None = Field(default=None, max_length=500)


class BatchReviewItemResult(BaseModel):
    file_id: uuid.UUID
    ok: bool
    status: str | None = None
    error: str | None = None


class BatchReviewResult(BaseModel):
    results: list[BatchReviewItemResult]
    succeeded: int
    failed: int


class DownloadUrlInfo(BaseModel):
    """下载 URL 描述对象：frontend 依 kind 分叉下载方式。"""

    kind: Literal["backend", "presigned"]
    url: str
    expires_in: int | None = None
