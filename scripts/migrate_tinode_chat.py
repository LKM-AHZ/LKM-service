"""Read-only Tinode snapshot -> authoritative chat PG, restartable by room.

Source Tinode PostgreSQL v0.25 schema (topics/subscriptions/messages/dellog).
Run with frozen destination writes. DSNs/UID key come from environment, never logs.
This module performs no work on import; --dry-run never connects to destination.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
import struct
import sys
import uuid
from collections.abc import Mapping
from typing import Any, cast

import httpx
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.modules.chat.models import (
    ChatImportProgress,
    ChatMember,
    ChatMessage,
    ChatReadCursor,
    ChatRoom,
)


class MigrationConflict(RuntimeError):
    """Refuse ambiguous mappings or overwriting destination-owned data."""


def map_topic_to_room(topic: str) -> str:
    if not topic.startswith(("grp", "p2p", "chn")) or len(topic) > 64:
        raise MigrationConflict("Unsupported topic identity")
    return topic


def map_user_uid(uid: str) -> str:
    return uid if uid.startswith("usr") and len(uid) not in {11, 22} else "usr" + uid


def encode_db_uid(value: int, key: bytes) -> str:
    """Mirror Tinode EncodeInt64 (XTEA block, little-endian source uint64).

    This converts numeric database user ids, not message ids. Wire messages in
    this repository have historically used topic:seq rather than DB SERIAL ids.
    """
    if len(key) != 16:
        raise MigrationConflict("Tinode UID key must decode to 16 bytes")
    words = struct.unpack(">4I", key)
    left, right = struct.unpack(">2I", struct.pack("<Q", value))
    total, mask = 0, 0xFFFFFFFF
    for _ in range(32):
        left = (left + ((((right << 4) ^ (right >> 5)) + right) ^ (total + words[total & 3]))) & mask
        total = (total + 0x9E3779B9) & mask
        right = (right + ((((left << 4) ^ (left >> 5)) + left) ^ (total + words[(total >> 11) & 3]))) & mask
    return map_user_uid(base64.urlsafe_b64encode(struct.pack(">2I", left, right)).decode().rstrip("="))


def timestamp(value: Any) -> dt.datetime:
    if isinstance(value, str):
        value = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, dt.datetime):
        raise MigrationConflict("Missing source timestamp")
    return value.replace(tzinfo=dt.UTC) if value.tzinfo is None else value.astimezone(dt.UTC)


def normalize_message(row: Mapping[str, Any], *, sender_id: str | None = None) -> dict[str, Any]:
    room = map_topic_to_room(str(row.get("topic", row.get("room_id", ""))))
    seq = int(row.get("seqid", row.get("seq", 0)))
    if seq <= 0:
        raise MigrationConflict("Invalid source sequence")
    payload = row.get("content", row.get("payload"))
    if isinstance(payload, str):
        try:
            decoded = json.loads(payload)
            payload = decoded if isinstance(decoded, dict) else {"txt": payload}
        except ValueError:
            payload = {"txt": payload}
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise MigrationConflict("Unsupported source payload")
    deleted = row.get("deletedat", row.get("deleted_at"))
    if row.get("delid") and not deleted:
        deleted = row.get("updatedat", row.get("createdat"))
    identifier = str(row.get("mid") or f"{room}:{seq}")
    return {
        "id": identifier, "room_id": room,
        "sender_id": sender_id or map_user_uid(str(row.get("from", ""))),
        "seq": seq, "kind": "edit" if str(payload.get("x_type", "")).startswith("messages.") else "message",
        "payload": {} if deleted else payload,
        "hidden_for": list(row.get("hidden_for", [])),
        "legacy_head": None if deleted else row.get("head"),
        # Do not conflate message and edit rows which historically shared this id.
        "client_msg_id": "import:" + hashlib.sha256(identifier.encode()).hexdigest(),
        "created_at": timestamp(row.get("createdat", row.get("created_at"))),
        "edited_at": None, "deleted_at": timestamp(deleted) if deleted else None,
        "recalled_by": row.get("recalled_by"),
    }


def canonical(value: Any) -> bytes:
    def default(item: Any) -> str:
        if isinstance(item, dt.datetime):
            return timestamp(item).isoformat()
        return str(item)
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=default).encode()


def _upsert_exact(db: sa.Connection, table: sa.Table, values: dict[str, Any], keys: list[str]) -> None:
    db.execute(insert(table).values(**values).on_conflict_do_nothing())
    row = db.execute(sa.select(table).where(*(table.c[key] == values[key] for key in keys))).mappings().one_or_none()
    if row is None or any(canonical(row[key]) != canonical(value) for key, value in values.items()):
        raise MigrationConflict(f"Destination conflict in {table.name}")


def migrate(args: argparse.Namespace) -> list[dict[str, Any]]:
    source_url = args.dsn or os.environ.get("LKM_TINODE_SOURCE_DSN", "")
    if not source_url:
        raise MigrationConflict("Provide LKM_TINODE_SOURCE_DSN")
    destination_url = os.environ.get("LKM_CHAT_DESTINATION_DSN", "")
    if not args.dry_run and (not destination_url or not args.frozen):
        raise MigrationConflict("Import requires destination DSN and --frozen")
    key = base64.b64decode(os.environ.get("LKM_TINODE_UID_KEY", ""), validate=True)
    if len(key) != 16:
        raise MigrationConflict("Provide original LKM_TINODE_UID_KEY")
    # Auth-owned mappings exported separately over the internal HTTP read seam.
    # Format {"usr...": "LKM user UUID"}; no cross-repository database access.
    if args.identity_map:
        with open(args.identity_map, encoding="utf-8") as stream:
            account_map = {map_user_uid(k): uuid.UUID(v) for k, v in json.load(stream).items()}
    else:
        token = os.environ.get("LKM_AUTH_HTTP_TOKEN", "")
        if not token or not args.auth_url:
            raise MigrationConflict("Provide --identity-map or internal --auth-url and auth token")
        account_map, after = {}, None
        with httpx.Client(timeout=10) as client:
            while True:
                response = client.get(args.auth_url.rstrip("/") + "/api/v1/auth/internal/chat/account-links/export",
                    params={"after": after} if after else {}, headers={"Authorization": f"Bearer {token}"})
                if response.status_code != 200:
                    raise MigrationConflict("Auth identity export failed")
                page = response.json()
                account_map.update({map_user_uid(k): uuid.UUID(v) for k, v in page["links"].items()})
                after = page.get("next")
                if not after:
                    break
    source = sa.create_engine(source_url, isolation_level="REPEATABLE READ", hide_parameters=True)
    destination = None if args.dry_run else sa.create_engine(destination_url, hide_parameters=True)
    reports = []
    try:
        with source.connect() as src, src.begin():
            src.execute(sa.text("SET TRANSACTION READ ONLY"))
            metadata = sa.MetaData()
            tables = {name: sa.Table(name, metadata, autoload_with=src) for name in ("topics", "subscriptions", "messages", "dellog", "users", "devices", "filemsglinks")}
            if destination:
                with destination.connect() as guard:
                    # The operator explicitly freezes all writers before importing.
                    # A persistent advisory lock excludes concurrent import processes.
                    guard.execute(sa.select(sa.func.pg_advisory_lock(0x4C4B4D43484154)))
                    try:
                        reports = _rooms(src, tables, guard, args, key, account_map)
                    finally:
                        guard.rollback()
                        guard.execute(sa.select(sa.func.pg_advisory_unlock(0x4C4B4D43484154)))
            else:
                reports = _rooms(src, tables, None, args, key, account_map)
    finally:
        source.dispose()
        if destination:
            destination.dispose()
    return reports


def _rooms(
    src: sa.Connection, tables: dict[str, sa.Table], db: sa.Connection | None,
    args: argparse.Namespace, key: bytes, account_map: dict[str, uuid.UUID],
) -> list[dict[str, Any]]:
    topic, subscriptions, messages, dellog = (tables[n] for n in ("topics", "subscriptions", "messages", "dellog"))
    files = tables["filemsglinks"]
    if src.scalar(sa.select(sa.func.count()).select_from(files).where(files.c.msgid.is_not(None))):
        raise MigrationConflict("Legacy Tinode FS attachments require an attachment export before cutover")
    users = set(src.scalars(sa.select(tables["users"].c.id)))
    if any(encode_db_uid(int(uid), key) not in account_map for uid in users):
        raise MigrationConflict("Missing auth mapping for source users; export all mappings first")
    reports = []
    source_name = args.source_id
    seen_rooms: set[str] = set()
    for room in src.execute(sa.select(topic).order_by(topic.c.name)).mappings():
        rid = str(room["name"])
        if rid == "sys" or rid.startswith(("usr", "fnd", "me")):
            continue
        map_topic_to_room(rid)
        seen_rooms.add(rid)
        members = list(src.execute(sa.select(subscriptions).where(subscriptions.c.topic == rid)).mappings())
        owner = encode_db_uid(int(room["owner"]), key) if room["owner"] else ""
        if not owner:
            owner = encode_db_uid(int(members[0]["userid"]), key) if members else "system"
        public = room["public"] if isinstance(room["public"], dict) else {}
        access = room.get("access") or {}
        is_public = bool(public.get("is_public")) or (isinstance(access, dict) and "J" in str(access.get("Auth", "")))
        last_seq = int(room["seqid"])
        created = timestamp(room["createdat"])
        deleted = timestamp(room.get("stateat") or room["updatedat"]) if int(room.get("state") or 0) != 0 else None
        if db:
            db.commit()
            db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended("chat:import:" + rid, 0))))
            previous = db.execute(sa.select(ChatRoom.__table__).where(ChatRoom.id == rid).with_for_update()).mappings().one_or_none()
            imported = db.execute(sa.select(ChatImportProgress.__table__).where(ChatImportProgress.room_id == rid)).mappings().one_or_none()
            if previous and (not imported or imported["source"] != source_name):
                raise MigrationConflict("Destination room is not owned by this import")
            if not previous:
                db.execute(insert(ChatImportProgress).values(source=source_name, room_id=rid, max_seq=0, messages=0,
                    checksum=hashlib.sha256().hexdigest(), updated_at=dt.datetime.now(dt.UTC)))
            if previous and previous["last_seq"] > last_seq:
                raise MigrationConflict("Destination has writes newer than source")
            values = dict(id=rid, type="direct" if rid.startswith("p2p") else "group", owner_id=owner, public=public, is_public=is_public,
                          last_seq=last_seq, created_at=created, deleted_at=deleted)
            db.execute(insert(ChatRoom).values(**values).on_conflict_do_update(index_elements=[ChatRoom.id], set_={k: v for k, v in values.items() if k != "id"}))
            for member in members:
                uid = encode_db_uid(int(member["userid"]), key)
                allowed = set(str(member.get("modewant") or "")) & set(str(member.get("modegiven") or ""))
                # Share/approve bits do not grant authority to delete others' messages.
                role = "owner" if uid == owner else ("admin" if "D" in allowed else "member")
                left = member.get("deletedat")
                if "J" not in allowed or "R" not in allowed:
                    left = left or member["updatedat"]
                member_values = dict(room_id=rid, account_id=uid, user_id=account_map[uid], role=role,
                    joined_at=timestamp(member["createdat"]), left_at=timestamp(left) if left else None)
                db.execute(insert(ChatMember).values(**member_values).on_conflict_do_update(index_elements=[ChatMember.room_id, ChatMember.account_id], set_=member_values))
                cursor_values = dict(room_id=rid, account_id=uid, read_seq=min(last_seq, int(member.get("readseqid") or 0)), updated_at=timestamp(member["updatedat"]))
                db.execute(insert(ChatReadCursor).values(**cursor_values).on_conflict_do_update(index_elements=[ChatReadCursor.room_id, ChatReadCursor.account_id], set_=cursor_values))
            imported_accounts = {encode_db_uid(int(member["userid"]), key) for member in members}
            for extra in db.execute(sa.select(ChatMember.__table__).where(ChatMember.room_id == rid)).mappings():
                if extra["account_id"] not in imported_accounts:
                    db.execute(sa.update(ChatMember).where(ChatMember.room_id == rid,
                        ChatMember.account_id == extra["account_id"]).values(left_at=dt.datetime.now(dt.UTC)))
            db.commit()
        deletions = list(src.execute(sa.select(dellog).where(dellog.c.topic == rid)).mappings())
        digest, count, cursor = hashlib.sha256(), 0, 0
        # Re-scan all rows on every pass: deletes can change an old seq. --since is
        # a topic selection hint only, never permission to omit historical deletes.
        while cursor < last_seq:
            batch = list(src.execute(sa.select(messages).where(messages.c.topic == rid, messages.c.seqid > cursor).order_by(messages.c.seqid).limit(args.batch_size)).mappings())
            by_seq = {int(row["seqid"]): row for row in batch}
            end = int(batch[-1]["seqid"]) if batch else last_seq
            for seq in range(cursor + 1, end + 1):
                raw: Mapping[str, Any] | None = by_seq.get(seq)
                global_deleted = any(int(d["deletedfor"]) == 0 and int(d["low"]) <= seq < max(int(d["hi"]), int(d["low"]) + 1) for d in deletions)
                if raw is None:
                    if not global_deleted:
                        raise MigrationConflict(f"Unexplained source seq gap in {rid}")
                    raw = {"topic": rid, "seqid": seq, "from": 0, "content": {}, "createdat": created, "deletedat": created}
                sender = encode_db_uid(int(cast(int, raw["from"])), key) if raw["from"] else "system"
                if sender != "system" and sender not in account_map:
                    raise MigrationConflict("Source sender has no auth mapping")
                values = normalize_message(raw, sender_id=sender)
                if global_deleted:
                    values["deleted_at"], values["payload"] = timestamp(raw.get("deletedat") or raw.get("updatedat") or created), {}
                    values["legacy_head"] = None
                values["hidden_for"] = sorted({encode_db_uid(int(d["deletedfor"]), key) for d in deletions if int(d["deletedfor"]) != 0 and int(d["low"]) <= seq < max(int(d["hi"]), int(d["low"]) + 1)})
                if db:
                    old = db.execute(sa.select(ChatMessage.__table__).where(ChatMessage.id == values["id"])).mappings().one_or_none()
                    if old and canonical(dict(old)) != canonical(values):
                        # Only monotonic legacy tombstones/visibility changes may
                        # update an already imported row. Live edits conflict.
                        immutable = ("id", "room_id", "sender_id", "seq", "client_msg_id", "created_at")
                        if any(canonical(old[k]) != canonical(values[k]) for k in immutable) or (old["deleted_at"] and not values["deleted_at"]) or (not values["deleted_at"] and old["payload"] != values["payload"]) or not set(old["hidden_for"]).issubset(values["hidden_for"]):
                            raise MigrationConflict("Previously imported message changed")
                        db.execute(sa.update(ChatMessage).where(ChatMessage.id == values["id"]).values(**values))
                    _upsert_exact(db, cast(sa.Table, ChatMessage.__table__), values, ["id"])
                digest.update(canonical(values) + b"\n")
                count += 1
            cursor = end
            if db:
                db.commit()
        report = {"room_id": rid, "messages": count, "max_seq": last_seq, "members": len(members), "source_messages": int(src.scalar(sa.select(sa.func.count()).select_from(messages).where(messages.c.topic == rid)) or 0), "checksum": digest.hexdigest()}
        if db:
            # Verify full target content, not just aggregate counts, under a
            # consistent transaction. Any concurrent/new destination data fails.
            target_digest, target_count = hashlib.sha256(), 0
            for row in db.execute(sa.select(ChatMessage.__table__).where(ChatMessage.room_id == rid).order_by(ChatMessage.seq)).mappings():
                target_digest.update(canonical(dict(row)) + b"\n")
                target_count += 1
            if target_count != count or target_digest.hexdigest() != report["checksum"]:
                raise MigrationConflict("Destination checksum mismatch")
            progress = dict(source=source_name, room_id=rid, max_seq=last_seq, messages=count, checksum=report["checksum"], updated_at=dt.datetime.now(dt.UTC))
            db.execute(insert(ChatImportProgress).values(**progress).on_conflict_do_update(index_elements=[ChatImportProgress.source, ChatImportProgress.room_id], set_=progress))
            db.commit()
        reports.append(report)
    if db:
        # A topic removed between bulk and final snapshots must not remain live.
        old_rooms = set(db.scalars(sa.select(ChatImportProgress.room_id).where(ChatImportProgress.source == source_name)))
        retired = sorted(old_rooms - seen_rooms)
        for rid in retired:
            db.execute(sa.update(ChatRoom).where(ChatRoom.id == rid).values(deleted_at=dt.datetime.now(dt.UTC)))
            db.execute(sa.update(ChatMember).where(ChatMember.room_id == rid).values(left_at=dt.datetime.now(dt.UTC)))
        db.commit()
        reports.append({"retired_rooms": retired})
    # Tinode devices are inventoried, not silently treated as LKM tokens. A new
    # client must register its provider token and installation id after upgrade.
    devices = int(src.scalar(sa.select(sa.func.count()).select_from(tables["devices"])) or 0)
    reports.append({"source_users": len(users), "source_devices": devices, "push_tokens": "re-register-on-upgrade"})
    return reports


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", help="Prefer LKM_TINODE_SOURCE_DSN to avoid shell history exposure")
    parser.add_argument("--identity-map")
    parser.add_argument("--auth-url")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--frozen", action="store_true")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--source-id", required=True, help="Stable, non-secret source label")
    parser.add_argument("--since", help="Reserved selection hint; full reconciliation is always retained")
    args = parser.parse_args()
    if not 1 <= args.batch_size <= 5000 or not 1 <= len(args.source_id) <= 64:
        parser.error("Invalid batch size or source label")
    if args.since:
        try:
            timestamp(args.since)
        except (ValueError, MigrationConflict):
            parser.error("--since requires an ISO timestamp")
        print("Incremental pass retains full reconciliation to catch historical deletions", file=sys.stderr)
    try:
        for report in migrate(args):
            print(json.dumps(report, ensure_ascii=False))
    except Exception as exc:
        # Drivers can include DSNs and payloads; never print their repr or trace.
        print(f"Chat import stopped: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
