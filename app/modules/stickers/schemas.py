"""贴纸域入参（出参为 dict，字段名与 Solar ``SnSticker*`` 逐字兼容）。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class PackCreate(BaseModel):
    name: str
    description: str = ""
    prefix: str
    icon_id: str | None = None


class PackUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    prefix: str | None = None
    icon_id: str | None = None


class StickerCreate(BaseModel):
    slug: str
    name: str | None = None
    image_id: str
    size: int = 0
    mode: int = 0


class StickerUpdate(BaseModel):
    slug: str | None = None
    name: str | None = None
    image_id: str | None = None
    size: int | None = None
    mode: int | None = None


class OrderUpdate(BaseModel):
    items: list[dict] = Field(default_factory=list)


class BatchRenderingUpdate(BaseModel):
    sticker_ids: list[str] = Field(default_factory=list)
    size: int | None = None
    mode: int | None = None
