"""Library search and MIME filters share visibility and pagination rules."""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import CurrentUser
from app.modules.files.models import LibraryFile
from app.modules.files.repository import LibraryFileRepository
from app.modules.projects.models import Project, ProjectMember


def _file(owner: uuid.UUID, **values) -> LibraryFile:
    return LibraryFile(
        uploader_id=owner,
        original_name="report.pdf",
        stored_name=uuid.uuid4().hex,
        mime_type="application/pdf",
        status="approved",
        classification="public",
        **values,
    )


@pytest.mark.parametrize("viewer_kind", ["anonymous", "member", "owner", "admin"])
async def test_search_keeps_visibility_and_latest_versions(
    db: AsyncSession, viewer_kind: str
) -> None:
    owner, member = uuid.uuid4(), uuid.uuid4()
    project = Project(title="Project", summary="", description="", applicant_id=owner)
    db.add(project)
    await db.flush()
    db.add(
        ProjectMember(
            project_id=project.id,
            user_id=member,
            display_name="Member",
            role_in_project="viewer",
            status="active",
        )
    )
    rows = []
    for status, level, linked in [
        ("approved", "public", False),
        ("approved", "internal", False),
        ("approved", "confidential", False),
        ("approved", "confidential", True),
        ("pending", "public", False),
        ("rejected", "public", False),
    ]:
        row = _file(owner, extracted_text="量子模型")
        row.status, row.classification = status, level
        row.project_id = project.id if linked else None
        rows.append(row)
    old = _file(
        owner, document_code="WL-SYBG-2026-001", version=1, extracted_text="量子模型"
    )
    latest = _file(
        owner, document_code=old.document_code, version=2, extracted_text="量子模型"
    )
    db.add_all([*rows, old, latest])
    await db.flush()
    viewer = (
        None
        if viewer_kind == "anonymous"
        else CurrentUser(
            id=owner if viewer_kind == "owner" else member,
            account_level="admin" if viewer_kind == "admin" else "normal",
            role="member",
        )
    )
    expected = {
        "anonymous": [rows[0], latest],
        "member": [rows[0], rows[1], rows[3], latest],
        "owner": [*rows, latest],
        "admin": [*rows, latest],
    }[viewer_kind]
    repo = LibraryFileRepository(db)
    filters = dict(
        keyword="  量子模型  ",
        mime_prefix="application/pdf",
        viewer=viewer,
        enforce_visibility=True,
    )
    total = await repo.count_page(**filters)
    pages = [await repo.list_page(**filters, offset=i, limit=1) for i in range(total)]
    assert total == len(expected)
    assert {page[0].id for page in pages} == {row.id for row in expected}
    assert await repo.list_page(**filters, offset=total, limit=1) == []


@pytest.mark.parametrize(
    "field", ["original_name", "description", "tags", "document_code", "extracted_text"]
)
async def test_keyword_matches_metadata_and_body_literally(
    db: AsyncSession, field: str
) -> None:
    row = _file(uuid.uuid4())
    setattr(row, field, "prefix 50%_test suffix")
    other = _file(uuid.uuid4(), extracted_text="50Xatest")
    db.add_all([row, other])
    await db.flush()
    repo = LibraryFileRepository(db)
    filters = dict(keyword="50%_test", enforce_visibility=True)
    assert await repo.count_page(**filters) == 1
    assert [r.id for r in await repo.list_page(**filters)] == [row.id]


async def test_combined_filters_are_applied_before_pagination(db: AsyncSession) -> None:
    owner = uuid.uuid4()
    rows = [
        _file(owner, category_id="math", extracted_text="algebra") for _ in range(4)
    ]
    rows[0].mime_type = "image/png"
    rows[1].category_id = "physics"
    rows[2].download_count = 10
    rows[3].download_count = 20
    db.add_all(rows)
    await db.flush()
    repo = LibraryFileRepository(db)
    filters = dict(
        keyword="algebra",
        mime_prefix="application/",
        category_id="math",
        status="approved",
        enforce_visibility=True,
    )
    assert await repo.count_page(**filters) == 2
    first = await repo.list_page(**filters, sort="downloads", limit=1)
    second = await repo.list_page(**filters, sort="downloads", offset=1, limit=1)
    assert [first[0].id, second[0].id] == [rows[3].id, rows[2].id]
    assert (
        await repo.count_page(mime_prefix="application/%", enforce_visibility=True) == 0
    )


@pytest.mark.parametrize("msgspec_enabled", [False, True])
async def test_list_endpoint_forwards_combined_filters(
    db: AsyncSession, client, monkeypatch: pytest.MonkeyPatch, msgspec_enabled: bool
) -> None:
    from unittest.mock import AsyncMock

    from app.config import settings
    from app.modules.files import service

    monkeypatch.setattr(settings, "read_msgspec_enabled", msgspec_enabled)
    monkeypatch.setattr(service, "_uploader_map", AsyncMock(return_value={}))
    owner = uuid.uuid4()
    hit = _file(owner, category_id="math", extracted_text="量子模型")
    excluded = _file(owner, category_id="physics", extracted_text="量子模型")
    pending = _file(owner, category_id="math", extracted_text="量子模型")
    pending.status = "pending"
    db.add_all([hit, excluded, pending])
    await db.flush()
    response = await client.get(
        "/api/v1/files",
        params={
            "keyword": "量子模型",
            "mime_prefix": "application/pdf",
            "category_id": "math",
            "limit": 1,
        },
    )
    assert response.status_code == 200, response.text
    page = response.json()["data"]
    assert page["total"] == 1
    assert [item["id"] for item in page["items"]] == [str(hit.id)]


@pytest.mark.parametrize(
    ("filename", "mime_type"),
    [("x" * 256, "text/plain"), ("report.txt", "x" * 101)],
)
async def test_version_upload_invalid_metadata_returns_validation_error(
    db: AsyncSession,
    auth_db: AsyncSession,
    auth_seam_realm: None,
    client,
    filename: str,
    mime_type: str,
) -> None:
    from auth.models import RolePermission

    from app.err import CommonErr
    from tests.conftest import auth_user_uid

    user = await auth_user_uid(auth_db, username="version_metadata")
    auth_db.add(RolePermission(role_name="normal:member", permission="files.upload"))
    await auth_db.flush()
    response = await client.post(
        f"/api/v1/files/{uuid.uuid4()}/versions",
        headers={"Authorization": f"Bearer {user.token}"},
        files={"file": (filename, b"data", mime_type)},
    )
    assert response.status_code == 422, response.text
    assert response.json()["code"] == CommonErr.INVALID_INPUT
