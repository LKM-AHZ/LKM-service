import datetime

import pytest

from scripts.migrate_tinode_chat import (
    MigrationConflict, canonical, map_topic_to_room, normalize_message,
)


def test_legacy_ids_and_ciphertext_are_opaque():
    row = normalize_message({"topic": "p2pOpaque", "seqid": 17,
        "from": "usrAlice", "createdat": datetime.datetime(2026, 1, 1),
        "content": {"txt": "ciphertext", "x_meta": {"e2ee_ciphertext": "AA+/=="}}})
    assert row["id"] == "p2pOpaque:17"
    assert row["sender_id"] == "usrAlice"
    assert row["payload"]["x_meta"]["e2ee_ciphertext"] == "AA+/=="
    assert row["created_at"].tzinfo == datetime.UTC
    assert canonical(row) == canonical({k: row[k] for k in reversed(row)})


def test_tombstone_never_copies_deleted_payload():
    row = normalize_message({"topic": "grpOpaque", "seqid": 2,
        "from": "usrAlice", "createdat": "2026-01-01T00:00:00Z",
        "updatedat": "2026-01-02T00:00:00Z", "delid": 1,
        "content": {"txt": "must not reappear"}})
    assert row["deleted_at"] is not None
    assert row["payload"] == {}
    with pytest.raises(MigrationConflict):
        map_topic_to_room("unknown")


async def test_snapshot_import_is_repeatable_and_rejects_destination_conflicts(db, tmp_path, monkeypatch):
    """Use an isolated Tinode schema in the test's disposable PostgreSQL DB."""
    import argparse
    import asyncio
    import base64
    import json
    import uuid

    import sqlalchemy as sa

    from app.modules.chat.message_service import message_json
    from app.modules.chat.models import ChatMessage, ChatReadCursor
    from scripts.migrate_tinode_chat import encode_db_uid, migrate

    schema = "tinode_" + uuid.uuid4().hex
    url = db.bind.url.set(drivername="postgresql+psycopg2")
    source_url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    engine = sa.create_engine(url)
    key = bytes(range(16))
    alice, bob = encode_db_uid(1, key), encode_db_uid(2, key)
    mapping = tmp_path / "identities.json"
    mapping.write_text(json.dumps({alice: str(uuid.uuid4()), bob: str(uuid.uuid4())}))
    monkeypatch.setenv("LKM_TINODE_UID_KEY", base64.b64encode(key).decode())
    monkeypatch.setenv("LKM_CHAT_DESTINATION_DSN", url.render_as_string(hide_password=False))
    stamp = datetime.datetime(2026, 1, 1)
    meta = sa.MetaData(schema=schema)
    users = sa.Table("users", meta, sa.Column("id", sa.BigInteger, primary_key=True))
    topics = sa.Table("topics", meta,
        sa.Column("name", sa.String, primary_key=True), sa.Column("owner", sa.BigInteger),
        sa.Column("seqid", sa.Integer), sa.Column("createdat", sa.DateTime),
        sa.Column("updatedat", sa.DateTime), sa.Column("state", sa.Integer),
        sa.Column("stateat", sa.DateTime), sa.Column("public", sa.JSON), sa.Column("access", sa.JSON))
    subscriptions = sa.Table("subscriptions", meta,
        sa.Column("topic", sa.String, primary_key=True), sa.Column("userid", sa.BigInteger, primary_key=True),
        sa.Column("createdat", sa.DateTime), sa.Column("updatedat", sa.DateTime), sa.Column("deletedat", sa.DateTime),
        sa.Column("modewant", sa.String), sa.Column("modegiven", sa.String), sa.Column("readseqid", sa.Integer))
    messages = sa.Table("messages", meta,
        sa.Column("topic", sa.String, primary_key=True), sa.Column("seqid", sa.Integer, primary_key=True),
        sa.Column("from", sa.BigInteger), sa.Column("content", sa.JSON), sa.Column("head", sa.JSON),
        sa.Column("createdat", sa.DateTime), sa.Column("updatedat", sa.DateTime),
        sa.Column("deletedat", sa.DateTime), sa.Column("delid", sa.Integer))
    dellog = sa.Table("dellog", meta, sa.Column("topic", sa.String),
        sa.Column("deletedfor", sa.BigInteger), sa.Column("low", sa.Integer), sa.Column("hi", sa.Integer))
    sa.Table("devices", meta, sa.Column("id", sa.Integer))
    sa.Table("filemsglinks", meta, sa.Column("msgid", sa.Integer))
    await db.commit()
    try:
        with engine.begin() as connection:
            connection.execute(sa.schema.CreateSchema(schema))
            meta.create_all(connection)
            connection.execute(users.insert(), [{"id": 1}, {"id": 2}])
            connection.execute(topics.insert(), {"name": "grpLegacy", "owner": 1, "seqid": 2,
                "createdat": stamp, "updatedat": stamp, "state": 0, "public": {}, "access": {}})
            connection.execute(subscriptions.insert(), [{"topic": "grpLegacy", "userid": uid,
                "createdat": stamp, "updatedat": stamp, "modewant": "JRWPAS", "modegiven": "JRWPAS",
                "readseqid": read} for uid, read in ((1, 2), (2, 1))])
            connection.execute(messages.insert(), [{"topic": "grpLegacy", "seqid": seq, "from": 1,
                "content": {"txt": "cipher", "x_meta": {"e2ee_ciphertext": "AA=="}}, "head": {"mime": "application/json"},
                "createdat": stamp, "updatedat": stamp, "deletedat": stamp if seq == 2 else None,
                "delid": 1 if seq == 2 else 0} for seq in (1, 2)])
            connection.execute(dellog.insert(), [{"topic": "grpLegacy", "deletedfor": 0, "low": 2, "hi": 3},
                {"topic": "grpLegacy", "deletedfor": 2, "low": 1, "hi": 2}])
        args = argparse.Namespace(dsn=source_url.render_as_string(hide_password=False), identity_map=str(mapping),
            auth_url=None, dry_run=True, frozen=False, source_id="test-snapshot", batch_size=1, since=None)
        inventory = await asyncio.to_thread(migrate, args)
        assert inventory[0]["messages"] == inventory[0]["max_seq"] == 2
        assert await db.scalar(sa.select(sa.func.count()).select_from(ChatMessage)) == 0
        args.dry_run, args.frozen = False, True
        first = await asyncio.to_thread(migrate, args)
        second = await asyncio.to_thread(migrate, args)
        assert first == second
        row = await db.get(ChatMessage, "grpLegacy:1")
        assert row.payload["x_meta"]["e2ee_ciphertext"] == "AA=="
        assert row.legacy_head == {"mime": "application/json"}
        assert message_json(row, bob)["payload"] == {}
        assert (await db.get(ChatReadCursor, ("grpLegacy", bob))).read_seq == 1
        row.payload = {"txt": "destination divergence"}
        await db.commit()
        with pytest.raises(MigrationConflict):
            await asyncio.to_thread(migrate, args)
        with engine.connect() as connection:
            assert connection.scalar(sa.select(sa.func.count()).select_from(messages)) == 2
    finally:
        await db.rollback()
        with engine.begin() as connection:
            connection.execute(sa.schema.DropSchema(schema, cascade=True))
        engine.dispose()
