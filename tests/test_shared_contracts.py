"""auth 与 app 的共享契约形状必须一致（拆仓后各自持有一份副本，不再共享类对象）。"""

import dataclasses
import inspect

import pytest
from auth import deps, schemas, snapshot
from auth.security import PASSWORD_MAX_LENGTH
from pydantic import ValidationError

from app import contracts


def _model_fields(cls: type) -> set[str]:
    return set(getattr(cls, "model_fields", {}))


def _dataclass_fields(cls: type) -> set[str]:
    return {field.name for field in dataclasses.fields(cls)}


def test_auth_reexports_shared_contracts() -> None:
    # 拆仓后两侧各持一份定义，跨仓不再共享类对象；保持字段面一致即可。
    assert _model_fields(schemas.ProfileInfo) == _model_fields(contracts.ProfileInfo)
    assert _model_fields(schemas.ProfileRole) == _model_fields(contracts.ProfileRole)
    assert _model_fields(schemas.ProfileUpdate) == _model_fields(
        contracts.ProfileUpdate
    )
    assert _model_fields(deps.CurrentUser) == _model_fields(contracts.CurrentUser)
    assert _dataclass_fields(snapshot.UserSnapshot) == _dataclass_fields(
        contracts.UserSnapshot
    )
    assert _dataclass_fields(snapshot.UserManagementItem) == _dataclass_fields(
        contracts.UserManagementItem
    )
    assert list(inspect.signature(snapshot.profile_info_from_snap).parameters) == list(
        inspect.signature(contracts.profile_info_from_snap).parameters
    )

    info = schemas.UserRegNormal(
        username="alice", password="secret", email=" Alice@Example.COM "
    )
    assert info.email == "Alice@Example.COM"
    for password in ("short", "x" * (PASSWORD_MAX_LENGTH + 1)):
        with pytest.raises(ValidationError):
            schemas.UserRegLocal(username="alice", password=password)
