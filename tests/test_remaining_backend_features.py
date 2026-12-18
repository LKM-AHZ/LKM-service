"""第二轮占位清理：验证真实数据、边界条件和权限。"""

import datetime
import io
import uuid
from types import SimpleNamespace

import httpx
import pytest
from auth.models_oauth import OAuthClient
from PIL import Image
from sqlalchemy import select

from app.db.base import now_iso
from app.modules.accounts import presence
from app.modules.accounts.models import (
    AccountPresence,
    AccountSocialCreditRecord,
    AccountStatusHistory,
)
from app.modules.accounts.schemas import StatusIn
from app.modules.accounts.service import scan_result, set_status
from app.modules.posts import service as posts
from app.modules.posts.models import (
    DiscoverySignal,
    Post,
    PostCategory,
    PostFeatured,
    PostReaction,
)
from app.modules.publisher.models import (
    PostTag,
    Publisher,
    PublisherMember,
    PublisherSubscription,
)


@pytest.fixture(autouse=True)
async def _identity_bridge(auth_seam_realm):
    pass


async def _pub(db, owner):
    row = Publisher(name=uuid.uuid4().hex, nick="Creator", type=0)
    db.add(row)
    await db.flush()
    db.add(
        PublisherMember(
            publisher_id=row.id, account_id=owner, role=100, joined_at=now_iso()
        )
    )
    await db.flush()
    return row


async def _post(db, pub, owner, **kw):
    row = Post(
        publisher_id=pub.id,
        account_id=owner,
        content="body",
        published_at=now_iso(),
        **kw,
    )
    db.add(row)
    await db.flush()
    return row


async def test_post_metadata_chains_tags_featured_and_thread_counts(db, monkeypatch):
    async def snapshots(*a, **k):
        return {}

    monkeypatch.setattr(posts, "get_user_snapshot_batch", snapshots)
    owner = uuid.uuid4()
    pub = await _pub(db, owner)
    root = await _post(db, pub, owner, tags=["science"], categories=["tech"])
    child = await _post(db, pub, owner, chained_post_id=root.id)
    reply = await _post(
        db, pub, owner, replied_post_id=root.id, threaded_post_id=root.id
    )
    await _post(db, pub, owner, replied_post_id=reply.id, threaded_post_id=root.id)
    db.add_all(
        [
            PostTag(
                slug="science",
                name="科学",
                owner_publisher_id=pub.id,
                is_protected=True,
                is_event=True,
            ),
            PostCategory(slug="tech", name="技术"),
            PostFeatured(post_id=root.id, featured_at=now_iso(), social_credits=12),
        ]
    )
    await db.flush()
    data = (await posts.serialize_posts(db, [root], owner, "https://site/"))[0]
    assert data["chained_count"] == 1
    assert data["chained_posts"][0]["id"] == str(child.id)
    assert data["replies_count"] == 1 and data["threaded_replies_count"] == 2
    assert data["featured_records"][0]["social_credits"] == 12
    assert data["tags"][0]["is_protected"] is True
    assert data["tags"][0]["owner_publisher"]["id"] == str(pub.id)
    assert data["categories"][0]["name"] == "技术"


async def test_reply_popularity_and_thread_overflow(db, monkeypatch):
    async def snapshots(*a, **k):
        return {}

    monkeypatch.setattr(posts, "get_user_snapshot_batch", snapshots)
    owner = uuid.uuid4()
    pub = await _pub(db, owner)
    root = await _post(db, pub, owner)
    popular = await _post(
        db, pub, owner, replied_post_id=root.id, threaded_post_id=root.id
    )
    await _post(db, pub, owner, replied_post_id=root.id, threaded_post_id=root.id)
    db.add(
        PostReaction(post_id=popular.id, account_id=owner, symbol="heart", attitude=1)
    )
    await db.flush()
    rows, _ = await posts.list_replies(
        db, parent_id=root.id, offset=0, take=3, order="popularity"
    )
    assert rows[0].id == popular.id
    for _ in range(49):
        await _post(
            db, pub, owner, replied_post_id=popular.id, threaded_post_id=root.id
        )
    view = await posts.thread_view(db, post=root, base_url="", viewer_id=owner)
    assert view["has_more"] is True and len(view["descendants"]) == 50
    assert any(node["depth"] == 2 for node in view["descendants"])


async def test_discovery_ranks_real_candidates_and_honors_suppression(
    db, auth_db, auth_seam_realm, monkeypatch
):
    from app.modules.content.models import Board
    from app.ports import chat_identity
    from tests.conftest import auth_user_uid

    me = await auth_user_uid(auth_db, username="me")
    other = await auth_user_uid(auth_db, username="other")
    pub = await _pub(db, other.id)
    await _post(db, pub, other.id)
    board = Board(slug="public", title="Public", is_public=True, status="active")
    db.add(board)
    await db.flush()

    async def search(*a, **k):
        return [{"user_id": other.id}]

    monkeypatch.setattr(chat_identity, "search_users", search)
    data = await posts.discovery_profile(db, me.id)
    assert data["suggested_publishers"][0]["reference_id"] == str(pub.id)
    assert data["suggested_accounts"][0]["reference_id"] == str(other.id)
    assert data["suggested_realms"][0]["reference_id"] == str(board.id)
    db.add(
        DiscoverySignal(
            account_id=me.id,
            kind="account",
            reference_id=str(other.id),
            label="",
            score=5,
            interaction_count=1,
            last_signal_type="",
            uninterested=True,
        )
    )
    db.add(PublisherSubscription(account_id=me.id, publisher_id=pub.id, state=1))
    await db.flush()
    data = await posts.discovery_profile(db, me.id)
    assert data["suggested_publishers"] == []
    assert data["suggested_accounts"] == []


async def test_presence_tracks_devices_idle_expiry_and_invisible(db):
    from app.modules.accounts.service import get_status

    owner = uuid.uuid4()
    await set_status(db, owner, StatusIn(label="working"), partial=False)
    await presence.heartbeat(
        presence.HeartbeatIn(device_id="pc", device_name="Desktop"),
        SimpleNamespace(id=owner),
        db,
    )
    data = await get_status(db, owner)
    assert data["is_online"] is True and data["is_idle"] is False
    assert data["online_devices"][0]["device_id"] == "pc"
    await presence.heartbeat(
        presence.HeartbeatIn(device_id="pc", is_idle=True),
        SimpleNamespace(id=owner),
        db,
    )
    assert (await get_status(db, owner))["is_idle"] is True
    await set_status(db, owner, StatusIn(type=3), partial=False)
    assert (await get_status(db, owner))["is_online"] is False
    row = await db.get(AccountPresence, (owner, "pc"))
    row.expires_at = now_iso() - datetime.timedelta(seconds=1)
    await db.flush()
    await set_status(db, owner, StatusIn(), partial=False)
    assert (await get_status(db, owner))["online_devices"] == []


async def test_calendar_joins_checkin_and_status_history(db):
    from app.modules.calendar.service import merged_view, month_entries
    from app.modules.points.service import do_checkin

    owner = uuid.uuid4()
    now = now_iso()
    await do_checkin(db, owner)
    await set_status(db, owner, StatusIn(label="studying"), partial=False)
    entries = await month_entries(
        db,
        viewer_id=owner,
        owner_id=None,
        year=now.year,
        month=now.month,
        include_notable_days=False,
    )
    today = next(e for e in entries if e["date"].date() == now.date())
    assert today["check_in_result"] is not None
    assert today["statuses"][0]["label"] == "studying"
    merged = await merged_view(
        db, viewer_id=owner, owner_id=None, year=now.year, month=now.month
    )
    assert merged["check_in_result"] is not None
    public = await month_entries(
        db,
        viewer_id=uuid.uuid4(),
        owner_id=owner,
        year=now.year,
        month=now.month,
        include_notable_days=False,
    )
    assert all(e["check_in_result"] is None and e["statuses"] == [] for e in public)
    history = (await db.scalars(select(AccountStatusHistory))).all()
    assert len(history) == 1


async def test_uploaded_image_metadata_and_status_artwork(db, tmp_path, monkeypatch):
    from app.modules.files import service
    from app.modules.files.read_api import file_refs
    from app.modules.files.schemas import FileCreate
    from app.storage.local import LocalStorage

    owner = uuid.uuid4()
    monkeypatch.setattr(service, "_get_storage", lambda: LocalStorage(tmp_path))

    async def no_snap(*a, **k):
        return {}

    monkeypatch.setattr(service, "_uploader_map", no_snap)
    image = io.BytesIO()
    Image.new("RGB", (80, 40), "red").save(image, "PNG")
    image.seek(0)
    file = await service.create_file(
        db, owner, FileCreate(original_name="a.png", mime_type="image/png"), image
    )
    data = (await file_refs(db, [file.id]))[str(file.id)]
    assert (data["width"], data["height"]) == (80, 40)
    assert len(data["blurhash"]) == 28
    assert data["has_thumbnail"] is True
    status = await set_status(db, owner, StatusIn(icon_id=file.id), partial=False)
    assert status["icon"]["width"] == 80


async def test_invite_purchase_removed(client):
    response = await client.post("/api/v1/stargate/affiliations/purchase")
    assert response.status_code in (404, 405)


async def test_nfc_profile_uses_real_experience_credit_and_badges(
    db, auth_db, auth_seam_realm, monkeypatch
):
    from app.modules.accounts import service
    from app.modules.accounts.models import AccountNfcTag
    from app.modules.points.service import reward
    from app.ports import chat_identity
    from tests.conftest import auth_user_uid

    user = await auth_user_uid(auth_db, username="nfcowner")

    async def identities(*a, **k):
        return [{"user_id": user.id, "created_at": now_iso(), "updated_at": now_iso()}]

    monkeypatch.setattr(chat_identity, "profiles_by_user_ids", identities)
    await reward(db, user.id, 350, "test", "test", "credit")
    db.add(AccountSocialCreditRecord(account_id=user.id, delta=50, reason="test"))
    tag = AccountNfcTag(uid="owned", owner_id=user.id)
    db.add(tag)
    await db.flush()
    result = await scan_result(db, tag, "")
    account = result["account"]
    assert account["profile"]["experience"] == 350
    assert account["profile"]["level"] == 4
    assert account["profile"]["social_credits"] == 150
    assert account["badges"] == service.badge_rows(user.id, 4)


async def test_oauth_app_resolves_real_project_publisher_and_checks_owner(
    db, auth_db, client, auth_app_client, monkeypatch
):
    from auth import router_develop
    from auth.config import settings as auth_settings
    from pydantic import SecretStr

    from app.config import settings
    from app.main import app
    from app.modules.projects.models import Project
    from tests.conftest import auth_user_uid

    owner = await auth_user_uid(auth_db, username="developer")
    stranger = await auth_user_uid(auth_db, username="stranger")
    pub = await _pub(db, owner.id)
    project = Project(
        title="Actual project",
        summary="Summary",
        description="Description",
        applicant_id=owner.id,
    )
    db.add(project)
    oauth = OAuthClient(
        client_id="realapp",
        name="Application",
        owner_id=owner.id,
        redirect_uris=[],
        scopes=[],
    )
    auth_db.add(oauth)
    await db.flush()
    await auth_db.flush()
    monkeypatch.setattr(auth_settings, "service_http_url", "http://business")
    monkeypatch.setattr(auth_settings, "auth_http_token", SecretStr("internal-test"))
    monkeypatch.setattr(settings, "auth_http_token", SecretStr("internal-test"))
    monkeypatch.setattr(
        router_develop,
        "metadata_client",
        lambda: httpx.AsyncClient(transport=httpx.ASGITransport(app=app)),
    )
    body = dict(
        project_id=str(project.id),
        publisher_id=str(pub.id),
        links={"home": "https://example.test/"},
    )
    denied = await auth_app_client.put(
        "/api/v1/develop/apps/realapp/metadata",
        json=body,
        headers={"Authorization": f"Bearer {stranger.token}"},
    )
    assert denied.status_code == 403
    saved = await auth_app_client.put(
        "/api/v1/develop/apps/realapp/metadata",
        json=body,
        headers={"Authorization": f"Bearer {owner.token}"},
    )
    assert saved.status_code == 200, saved.text
    data = saved.json()
    assert data["project"]["name"] == "Actual project"
    assert data["project"]["developer"]["publisher"]["id"] == str(pub.id)
    assert data["links"]["home"] == "https://example.test/"
    oauth.public_metadata = {}
    await auth_db.flush()
    unlinked = await auth_app_client.get("/api/v1/develop/apps/realapp")
    assert unlinked.json()["project"] is None


async def test_business_migration_backfills_current_status_and_roundtrips(db):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from app.modules.accounts.models import AccountStatus

    owner = uuid.uuid4()
    db.add(AccountStatus(user_id=owner, label="before upgrade"))
    await db.flush()
    path = (
        Path(__file__).parents[1]
        / "alembic/versions/0007_remaining_backend_features.py"
    )
    spec = importlib.util.spec_from_file_location("business_features_migration", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)

    def apply(connection):
        revision.op = Operations(MigrationContext.configure(connection))
        revision.downgrade()
        revision.upgrade()

    connection = await db.connection()
    await connection.run_sync(apply)
    row = await db.scalar(
        select(AccountStatusHistory).where(AccountStatusHistory.user_id == owner)
    )
    assert row.data["label"] == "before upgrade"
    assert row.data["account_id"] == str(owner)


async def test_auth_app_metadata_migration_is_safe_for_old_and_fresh_schemas(auth_db):
    import importlib.util
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect

    import auth

    path = Path(auth.__file__).parents[1] / "alembic/versions/0002_oauth_app_metadata.py"
    spec = importlib.util.spec_from_file_location("auth_features_migration", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)

    def apply(connection):
        revision.op = Operations(MigrationContext.configure(connection))
        revision.downgrade()
        revision.upgrade()
        revision.upgrade()  # 基线已经创建新列的新库也可以应用增量。
        assert "public_metadata" in {
            c["name"] for c in inspect(connection).get_columns("oauth_clients")
        }

    connection = await auth_db.connection()
    await connection.run_sync(apply)


def test_audio_probe_extracts_real_duration():
    import shutil
    import wave
    from app.modules.files.media import probe_metadata

    if shutil.which("ffprobe") is None:
        pytest.skip("ffprobe is installed in the production image")
    raw = io.BytesIO()
    with wave.open(raw, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(bytes(16000))
    data = probe_metadata(raw.getvalue())
    assert data["duration_seconds"] == pytest.approx(1.0)
    assert data["streams"][0]["codec_type"] == "audio"
