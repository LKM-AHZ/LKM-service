"""问卷域（``/sphere/surveys`` 兼容面）：问卷 CRUD/发布/作答/反馈/统计。"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import DB, AuthUser, Client, auth_user_uid

_QUESTIONS = [
    {
        "id": "00000000-0000-0000-0000-000000000000",
        "type": 0,
        "title": "Pick one",
        "order": 0,
        "is_required": True,
        "options": [
            {"id": "00000000-0000-0000-0000-000000000000", "label": "A", "order": 0},
            {"id": "00000000-0000-0000-0000-000000000000", "label": "B", "order": 1},
        ],
    },
    {
        "id": "00000000-0000-0000-0000-000000000000",
        "type": 1,
        "title": "Pick many",
        "order": 1,
        "is_required": False,
        "options": [
            {"id": "00000000-0000-0000-0000-000000000000", "label": "X", "order": 0},
            {"id": "00000000-0000-0000-0000-000000000000", "label": "Y", "order": 1},
        ],
    },
    {
        "id": "00000000-0000-0000-0000-000000000000",
        "type": 2,
        "title": "Agree?",
        "order": 2,
        "is_required": False,
        "options": None,
    },
    {
        "id": "00000000-0000-0000-0000-000000000000",
        "type": 3,
        "title": "Rate",
        "order": 3,
        "is_required": False,
        "options": None,
    },
]


async def _user(auth_db: AsyncSession, name: str) -> AuthUser:
    return await auth_user_uid(
        auth_db,
        username=name,
        email=f"{name}@x.test",
        nickname=name.title(),
        account_level="normal",
        role="member",
    )


def _h(user: AuthUser) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


async def _publisher(client: Client, user: AuthUser, name: str = "pub") -> dict:
    resp = await client.post(
        "/api/v1/sphere/organizations",
        headers=_h(user),
        json={"name": name, "nick": name},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _create(client: Client, user: AuthUser, **extra: object) -> dict:
    resp = await client.post(
        "/api/v1/sphere/surveys",
        params={"org": "pub"},
        headers=_h(user),
        json={
            "title": "Survey",
            "description": "desc",
            "questions": _QUESTIONS,
            **extra,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_survey_crud_and_question_ids(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)

    created = await _create(client, alice)
    assert created["title"] == "Survey"
    assert created["status"] == 0
    assert created["publisher"]["name"] == "pub"
    questions = created["questions"]
    assert len(questions) == 4
    assert all(q["id"] != "00000000-0000-0000-0000-000000000000" for q in questions)
    assert len({q["id"] for q in questions}) == 4
    assert all(
        o["id"] != "00000000-0000-0000-0000-000000000000"
        for o in questions[0]["options"]
    )
    assert questions[0]["is_required"] is True

    listed = await client.get(
        "/api/v1/sphere/surveys/me",
        params={"org": "pub"},
        headers=_h(alice),
    )
    assert listed.headers["x-total"] == "1"
    assert listed.json()[0]["id"] == created["id"]
    assert "stats" in listed.json()[0]
    assert listed.json()[0]["user_answer"] is None

    detail = await client.get(
        f"/api/v1/sphere/surveys/{created['id']}", headers=_h(alice)
    )
    assert detail.status_code == 200
    assert detail.json()["user_answer"] is None

    updated = await client.patch(
        f"/api/v1/sphere/surveys/{created['id']}",
        params={"org": "pub"},
        headers=_h(alice),
        json={"title": "Renamed", "questions": _QUESTIONS[:1]},
    )
    assert updated.status_code == 200
    assert updated.json()["title"] == "Renamed"
    assert len(updated.json()["questions"]) == 1


@pytest.mark.asyncio
async def test_answer_stats_and_feedback(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    carol = await _user(auth_db, "carol")
    await _publisher(client, alice)
    survey = await _create(client, alice)
    await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/publish", headers=_h(alice)
    )
    questions = survey["questions"]
    option_a = questions[0]["options"][0]["id"]
    option_x = questions[1]["options"][0]["id"]

    answered = await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/answer",
        headers=_h(bob),
        json={
            "answer": {
                questions[0]["id"]: option_a,
                questions[1]["id"]: [option_x],
                questions[2]["id"]: True,
                questions[3]["id"]: 4,
            }
        },
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["answer"][questions[0]["id"]] == option_a

    await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/answer",
        headers=_h(carol),
        json={
            "answer": {
                questions[0]["id"]: questions[0]["options"][1]["id"],
                questions[2]["id"]: False,
                questions[3]["id"]: 2,
            }
        },
    )

    detail = await client.get(f"/api/v1/sphere/surveys/{survey['id']}", headers=_h(bob))
    body = detail.json()
    assert body["user_answer"]["account"]["name"] == "bob"
    stats = body["stats"]
    assert stats[questions[0]["id"]][option_a] == 1
    assert stats[questions[1]["id"]][option_x] == 1
    assert stats[questions[2]["id"]] == {"true": 1, "false": 1}
    assert stats[questions[3]["id"]]["rating"] == 3.0

    feedback = await client.get(
        f"/api/v1/sphere/surveys/{survey['id']}/feedback", headers=_h(alice)
    )
    assert feedback.status_code == 200
    assert feedback.headers["x-total"] == "2"
    names = {item["account"]["name"] for item in feedback.json()}
    assert names == {"bob", "carol"}

    forbidden = await client.get(
        f"/api/v1/sphere/surveys/{survey['id']}/feedback", headers=_h(bob)
    )
    assert forbidden.status_code == 403


@pytest.mark.asyncio
async def test_anonymous_feedback_hides_account(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)
    survey = await _create(client, alice, is_anonymous=True)
    await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/publish", headers=_h(alice)
    )
    await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/answer",
        headers=_h(bob),
        json={
            "answer": {
                survey["questions"][0]["id"]: survey["questions"][0]["options"][0]["id"]
            }
        },
    )

    feedback = await client.get(
        f"/api/v1/sphere/surveys/{survey['id']}/feedback", headers=_h(alice)
    )
    assert feedback.json()[0]["account"] is None

    detail = await client.get(f"/api/v1/sphere/surveys/{survey['id']}", headers=_h(bob))
    assert detail.json()["user_answer"]["account"] is None


@pytest.mark.asyncio
async def test_publish_clone_archive_delete(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    await _publisher(client, alice)
    survey = await _create(client, alice)

    published = await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/publish", headers=_h(alice)
    )
    assert published.json()["status"] == 1
    assert published.json()["published_at"] is not None

    public = await client.get("/api/v1/sphere/surveys")
    assert [item["id"] for item in public.json()] == [survey["id"]]

    cloned = await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/clone", headers=_h(alice)
    )
    assert cloned.status_code == 200
    assert cloned.json()["id"] != survey["id"]
    assert cloned.json()["status"] == 0
    assert cloned.json()["questions"][0]["id"] != survey["questions"][0]["id"]

    archived = await client.post(
        f"/api/v1/sphere/surveys/{survey['id']}/archive", headers=_h(alice)
    )
    assert archived.json()["status"] == 2

    deleted = await client.delete(
        f"/api/v1/sphere/surveys/{survey['id']}", headers=_h(alice)
    )
    assert deleted.status_code == 200
    assert (
        await client.get(f"/api/v1/sphere/surveys/{survey['id']}")
    ).status_code == 404


@pytest.mark.asyncio
async def test_survey_requires_membership(
    db: DB, auth_db: AsyncSession, client: Client, auth_seam_realm: None
) -> None:
    alice = await _user(auth_db, "alice")
    bob = await _user(auth_db, "bob")
    await _publisher(client, alice)

    resp = await client.post(
        "/api/v1/sphere/surveys",
        params={"org": "pub"},
        headers=_h(bob),
        json={"title": "Nope", "questions": _QUESTIONS},
    )
    assert resp.status_code == 403
