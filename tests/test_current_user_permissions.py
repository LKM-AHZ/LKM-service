"""CurrentUser carries the permissions returned by the authz verdict."""

import uuid

import pytest

from app.err import BizError
from app.ports_http.claims import build_current_user


def _verdict(permissions):
    verdict = {
        "ok": True,
        "cause": None,
        "account_level": "normal",
        "role": "member",
        "active_roles": ["normal:member"],
    }
    if permissions is not None:
        verdict["permissions"] = permissions
    return verdict


def test_permissions_are_carried_into_current_user():
    cur = build_current_user(
        user_id=uuid.uuid4(),
        verdict=_verdict(["member.comment_create"]),
        selected_roles=("normal:member",),
    )

    assert cur.permissions == ("member.comment_create",)


def test_missing_permissions_fail_closed():
    with pytest.raises(BizError):
        build_current_user(
            user_id=uuid.uuid4(),
            verdict=_verdict(None),
            selected_roles=("normal:member",),
        )


def test_malformed_permissions_fail_closed():
    with pytest.raises(BizError):
        build_current_user(
            user_id=uuid.uuid4(),
            verdict=_verdict("member.comment_create"),
            selected_roles=("normal:member",),
        )
