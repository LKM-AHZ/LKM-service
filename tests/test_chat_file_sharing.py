"""Chat upload lifetime, membership boundaries and explicit library retention."""

import io
import json
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.config import settings
from app.contracts import CurrentUser
from app.err import BizError
from app.modules.chat.models import ChatMember, ChatRoom
from app.modules.files import service, tasks
from app.modules.files.models import LibraryFile, UploadSession
from app.modules.files.repository import LibraryFileRepository
from app.modules.files.schemas import FileCreate
from app.modules.files.search_api import index_doc, search_select


class Storage:
    def __init__(self):
        self.data = {}

    async def exists(self, key):
        return key in self.data

    async def save(self, stream, *, bucket_key, **kwargs):
        self.data[bucket_key] = stream.read()
        return {"storage_path": bucket_key}

    async def open(self, key):
        yield self.data[key]

    async def copy(self, source, target):
        self.data[target] = self.data[source]

    async def delete(self, key):
        self.data.pop(key, None)

    def presign_upload(self, key, **kwargs):
        return f"https://storage.invalid/{key}"


@pytest.fixture
async def chat_files(db, monkeypatch):
    owner, peer, stranger = [
        CurrentUser(id=uuid.uuid4(), account_level="normal", role="member")
        for _ in range(3)
    ]
    room = ChatRoom(id="grpFiles", owner_id="alice", public={})
    db.add(room)
    await db.flush()
    db.add_all(
        [
            ChatMember(room_id=room.id, account_id=name, user_id=user.id, role=role)
            for name, user, role in [("alice", owner, "owner"), ("bob", peer, "member")]
        ]
    )
    await db.flush()
    storage = Storage()
    monkeypatch.setattr(service, "_get_storage", lambda: storage)
    monkeypatch.setattr(tasks, "_get_storage", lambda: storage)
    monkeypatch.setattr(service, "_uploader_map", AsyncMock(return_value={}))
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "files_clamav_address", "")
    monkeypatch.setattr(settings, "files_sensitive_terms", "")
    monkeypatch.setattr(settings, "files_archive_dir", "")
    monkeypatch.setattr(settings, "files_backup_dir", "")
    return owner, peer, stranger, room, storage


@pytest.mark.parametrize("direct", [False, True])
async def test_new_upload_is_private_seven_days_and_not_library(
    db, chat_files, monkeypatch, direct
):
    owner, peer, stranger, room, storage = chat_files
    info = FileCreate(
        original_name="chat.txt", mime_type="text/plain", chat_room_id=room.id
    )
    before = datetime.now(UTC)
    if direct:
        monkeypatch.setattr(settings, "storage_backend", "s3")
        init = await service.upload_init(db, info, owner)
        session = await db.get(UploadSession, init.upload_id)
        storage.data[session.storage_key] = b"private attachment"
        meta = json.loads(session.meta)
        uploaded = await service._register_from_upload(db, meta, owner.id, storage)
    else:
        uploaded = await service.create_file(
            db, owner.id, info, io.BytesIO(b"private attachment")
        )
    assert uploaded.status == "approved"
    assert (
        before + timedelta(days=7)
        <= uploaded.expires_at
        <= datetime.now(UTC) + timedelta(days=7)
    )
    assert uploaded.classification == "confidential"
    assert uploaded.document_code is None
    row = await db.get(LibraryFile, uploaded.id)
    await service._require_visible(db, row, peer)
    for viewer in [None, stranger]:
        with pytest.raises(BizError):
            await service._require_visible(db, row, viewer)
    assert (
        await LibraryFileRepository(db).count_page(
            viewer=owner, enforce_visibility=True
        )
        == 0
    )
    assert await index_doc(db, row.id) is None
    assert not list((await db.execute(search_select("private"))).all())
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    for viewer in [owner, peer, stranger, None]:
        with pytest.raises(BizError):
            await service._require_visible(db, row, viewer)


async def test_nonmember_cannot_upload_and_form_metadata_cannot_bypass_room(
    db, chat_files
):
    _, _, stranger, room, storage = chat_files
    info = FileCreate(original_name="x.txt", chat_room_id=room.id)
    with pytest.raises(BizError):
        await service.upload_init(db, info, stranger)
    with pytest.raises(BizError):
        await service.create_file(db, stranger.id, info, io.BytesIO(b"x"))
    assert storage.data == {}


async def test_library_opt_in_is_owner_only_idempotent_and_keeps_chat_readable(
    db, chat_files
):
    owner, peer, _, room, storage = chat_files
    uploaded = await service.create_file(
        db,
        owner.id,
        FileCreate(original_name="keep.txt", chat_room_id=room.id),
        io.BytesIO(b"keep"),
    )
    with pytest.raises(BizError):
        await service.share_chat_file_to_library(db, uploaded.id, peer)
    library = await service.share_chat_file_to_library(db, uploaded.id, owner)
    again = await service.share_chat_file_to_library(db, uploaded.id, owner)
    assert again.id == library.id
    assert library.status == "pending" and library.chat_room_id is None
    assert library.expires_at is None
    assert library.document_code
    row = await db.get(LibraryFile, uploaded.id)
    assert row.expires_at is None and row.library_file_id == library.id
    await service._require_visible(db, row, peer)
    await service.delete_file(db, uploaded.id, owner.id, only_if_expired=True)
    assert row.status == "approved"
    assert len(storage.data) == 1


async def test_cleanup_dedup_does_not_remove_another_live_reference(
    db, chat_files, monkeypatch
):
    owner, _, _, room, storage = chat_files
    uploaded = await service.create_file(
        db,
        owner.id,
        FileCreate(original_name="expire.txt", chat_room_id=room.id),
        io.BytesIO(b"same"),
    )
    permanent = await service.create_file(
        db, owner.id, FileCreate(original_name="permanent.txt"), io.BytesIO(b"same")
    )
    row = await db.get(LibraryFile, uploaded.id)
    row.expires_at = datetime.now(UTC) - timedelta(days=1)
    await db.commit()

    class WorkerSession:
        def __getattr__(self, name):
            return getattr(db, name)

        async def close(self):
            pass

    monkeypatch.setattr(tasks, "new_session", AsyncMock(return_value=WorkerSession()))
    await tasks.cleanup_chat_files()
    await db.refresh(row)
    assert row.status == "deleted" and len(storage.data) == 1
    await service.delete_file(db, permanent.id, owner.id)
    assert storage.data == {}


async def test_left_member_cannot_read_or_promote(db, chat_files):
    owner, peer, _, room, _ = chat_files
    uploaded = await service.create_file(
        db,
        owner.id,
        FileCreate(original_name="x.txt", chat_room_id=room.id),
        io.BytesIO(b"x"),
    )
    member = await db.scalar(select(ChatMember).where(ChatMember.user_id == peer.id))
    member.left_at = datetime.now(UTC)
    await db.flush()
    with pytest.raises(BizError):
        await service._require_visible(db, await db.get(LibraryFile, uploaded.id), peer)


@pytest.mark.parametrize("field", ["version_of", "project_id"])
def test_chat_upload_cannot_be_a_library_version_or_project(field):
    with pytest.raises(ValueError):
        FileCreate(original_name="x", chat_room_id="room", **{field: uuid.uuid4()})
