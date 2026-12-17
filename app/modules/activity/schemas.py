"""活动域请求体：字段名与桌面端 wire 一致（snake_case）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr


class NowPlayingIn(BaseModel):
    domain: str = Field(default="custom", max_length=32)
    manual_id: str = Field(default="default", max_length=128)
    title: str = Field(default="", max_length=300)
    subtitle: str | None = Field(default=None, max_length=300)
    caption: str | None = Field(default=None, max_length=300)
    artwork_url: str | None = Field(default=None, max_length=1000)
    large_image: str | None = Field(default=None, max_length=1000)
    small_image: str | None = Field(default=None, max_length=1000)
    provider: str | None = Field(default=None, max_length=64)
    provider_key: str | None = Field(default=None, max_length=200)
    meta: dict[str, Any] | None = None
    lease_minutes: int = Field(default=5, ge=1, le=1440)


class EndSessionIn(BaseModel):
    manual_id: str = Field(default="default", max_length=128)


class ScrobbleIn(BaseModel):
    domain: str = Field(default="", max_length=32)
    client_name: str = Field(default="", max_length=100)
    title: str = Field(default="", max_length=300)
    subtitle: str | None = Field(default=None, max_length=300)
    caption: str | None = Field(default=None, max_length=300)
    artwork_url: str | None = Field(default=None, max_length=1000)
    catalog_id: str | None = Field(default=None, max_length=64)
    urn: str | None = Field(default=None, max_length=300)
    listened_seconds: int = Field(default=0, ge=0)
    duration_seconds: int = Field(default=0, ge=0)


class ScrobblesIn(BaseModel):
    scrobbles: list[ScrobbleIn] = Field(min_length=1, max_length=200)


class CollectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    domain: str = Field(default="", max_length=32)
    kind: str = Field(default="watchlist", max_length=32)
    description: str | None = None
    is_public: bool = True


class CollectionPatch(BaseModel):
    """桌面 ``updateCollection`` 走 PUT：空串表示清空 description/artwork_url。"""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    is_public: bool | None = None
    artwork_url: str | None = Field(default=None, max_length=1000)


class CollectionItemIn(BaseModel):
    catalog_id: str | None = Field(default=None, max_length=64)
    title: str | None = Field(default=None, max_length=300)
    subtitle: str | None = Field(default=None, max_length=300)
    artwork_url: str | None = Field(default=None, max_length=1000)
    status: str | None = Field(default=None, max_length=32)
    rating: int | None = None
    note: str | None = None
    progress: int | None = None
    volume_progress: int | None = None
    kind: str | None = Field(default=None, max_length=32)


class CollectionItemPatch(BaseModel):
    status: str | None = Field(default=None, max_length=32)
    rating: int | None = None
    note: str | None = None
    progress: int | None = None
    volume_progress: int | None = None


class FavouriteIn(BaseModel):
    catalog_id: str | None = Field(default=None, max_length=64)
    title: str | None = Field(default=None, max_length=300)
    subtitle: str | None = Field(default=None, max_length=300)
    artwork_url: str | None = Field(default=None, max_length=1000)
    kind: str = Field(default="track", max_length=32)


class ReviewIn(BaseModel):
    catalog_id: str = Field(min_length=1, max_length=64)
    rating: int | None = None
    body: str | None = None


class BangumiPatch(BaseModel):
    sync_enabled: bool | None = None
    conflict_policy: Literal["remote", "local", "latest"] | None = None


class BangumiConnectIn(BaseModel):
    access_token: SecretStr = Field(min_length=1, max_length=4096)
