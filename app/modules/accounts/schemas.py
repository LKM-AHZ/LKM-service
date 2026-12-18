"""账户增强域请求体：字段名与桌面端 wire 一致（snake_case）。"""

from __future__ import annotations

import datetime
import uuid
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class StatusIn(BaseModel):
    attitude: int = 0
    type: int = 0
    label: str = Field(default="", max_length=200)
    symbol: str | None = Field(default=None, max_length=64)
    icon_id: uuid.UUID | None = None
    background_id: uuid.UUID | None = None
    cleared_at: datetime.datetime | None = None


class ContactIn(BaseModel):
    type: int = Field(default=0, ge=0, le=2)
    content: str = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def validate_content(self) -> ContactIn:
        self.content = self.content.strip()
        if not self.content or (
            self.type < 2 and ("\r" in self.content or "\n" in self.content)
        ):
            raise ValueError("Invalid contact")
        if self.type == 0 and (len(self.content) > 200 or "@" not in self.content):
            raise ValueError("Invalid email contact")
        if self.type == 1 and (
            len(self.content) > 20 or not self.content.removeprefix("+").isdigit()
        ):
            raise ValueError("Invalid phone contact")
        return self


class VisibilityIn(BaseModel):
    is_public: bool = False


class NfcTagIn(BaseModel):
    uid: str = Field(min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=100)


class NfcTagUpdate(BaseModel):
    label: str | None = Field(default=None, max_length=100)
    is_active: bool | None = None


class NfcAdminRegisterIn(BaseModel):
    uid: str = Field(min_length=1, max_length=64)
    sun_key: str | None = Field(default=None, max_length=200)
    assigned_user_id: uuid.UUID | None = None


class NfcClaimIn(BaseModel):
    uid: str | None = Field(default=None, max_length=64)
    record_id: str | None = Field(default=None, max_length=64)


class AffiliationCreateIn(BaseModel):
    spell: str | None = Field(default=None, max_length=64)
    max_usages: int | None = Field(default=None, ge=1, le=10000)
    skip_tests: bool = True


class AffiliationResultIn(BaseModel):
    resource_identifier: str = Field(min_length=1, max_length=200)


class AffiliationConsumeIn(BaseModel):
    spell: str = Field(min_length=1, max_length=64)


class PunishmentCreateIn(BaseModel):
    reason: str = Field(default="", max_length=4000)
    type: int = Field(default=3, ge=0, le=3)
    expired_at: datetime.datetime | None = None
    blocked_permissions: list[str] | None = None
    social_credit_reduction: float | None = Field(default=None, ge=0)


class PunishmentUpdateIn(BaseModel):
    reason: str | None = Field(default=None, max_length=4000)
    type: int | None = Field(default=None, ge=0, le=3)
    expired_at: datetime.datetime | None = None
    blocked_permissions: list[str] | None = None


class ScopesIn(BaseModel):
    """``POST /stargate/authorized-apps/{app_id}/scopes`` 的请求体。"""

    scopes: list[str] = Field(default_factory=list)


class SecurityPreferencesIn(BaseModel):
    """``PATCH /stargate/security/preferences`` 的请求体。"""

    mode: Literal["default", "lockdown", "lockoff"]
