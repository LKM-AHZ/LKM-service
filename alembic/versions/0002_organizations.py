"""取消发布者：org 域改为 organizations，内容归属改为个人账号或组织。

Revision ID: 0002_organizations
Revises: 0001_initial

- ``publishers`` 中 ``type=0``（个人发布者）归并到其所有者账号：帖子/合集/贴纸/问卷
  的署名改记 owner ``account_id``；``type=1``（组织）复制到 ``organizations`` 系表。
- 内容表新增 ``organization_id`` 可空列；``posts`` 新增联合创作 ``coauthor_ids``。
- 删除 ``publishers`` 系表与列；模板标签归属改 ``post_tags.owner_organization_id``。
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

import app.db.base

# revision identifiers, used by Alembic.
revision: str = "0002_organizations"
down_revision: str | Sequence[str] | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("nick", sa.String(length=64), nullable=False),
        sa.Column("bio", sa.Text(), nullable=False),
        sa.Column("picture_id", sa.Uuid(), nullable=True),
        sa.Column("background_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.Column(
            "deleted_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_organizations_name"),
    )
    op.create_table(
        "organization_domains",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column(
            "verified_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "last_checked_at",
            app.db.base.UTCDateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id", "domain", name="uq_organization_domains"
        ),
    )
    op.create_table(
        "organization_features",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("flag", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.PrimaryKeyConstraint("organization_id", "flag"),
    )
    op.create_table(
        "organization_members",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Integer(), nullable=False),
        sa.Column(
            "joined_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column("invited_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "account_id",
            name="uq_organization_members_account",
        ),
    )
    op.create_index(
        "ix_organization_members_account",
        "organization_members",
        ["account_id"],
        unique=False,
    )
    op.create_table(
        "organization_subscriptions",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.Integer(), nullable=False),
        sa.Column("notify", sa.Boolean(), nullable=False),
        sa.Column(
            "last_read_at",
            app.db.base.UTCDateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "reviewed_at",
            app.db.base.UTCDateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("reviewed_by_account_id", sa.Uuid(), nullable=True),
        sa.Column("reject_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "ended_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "account_id",
            name="uq_organization_subscriptions_account",
        ),
    )
    op.create_index(
        "ix_organization_subscriptions_account",
        "organization_subscriptions",
        ["account_id"],
        unique=False,
    )

    # 组织（type=1）原样迁移到 organizations 系表；保留原 UUID 以便内容引用。
    op.execute(
        """
        INSERT INTO organizations
            (id, name, nick, bio, picture_id, background_id,
             created_at, updated_at, deleted_at)
        SELECT id, name, nick, bio, picture_id, background_id,
               created_at, updated_at, deleted_at
        FROM publishers WHERE type = 1
        """
    )
    op.execute(
        """
        INSERT INTO organization_members
            (id, organization_id, account_id, role, joined_at, invited_by,
             created_at, updated_at)
        SELECT id, publisher_id, account_id, role, joined_at, invited_by,
               created_at, updated_at
        FROM publisher_members
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    op.execute(
        """
        INSERT INTO organization_subscriptions
            (id, organization_id, account_id, state, notify, last_read_at,
             reviewed_at, reviewed_by_account_id, reject_reason, ended_at,
             created_at, updated_at)
        SELECT id, publisher_id, account_id, state, notify, last_read_at,
               reviewed_at, reviewed_by_account_id, reject_reason, ended_at,
               created_at, updated_at
        FROM publisher_subscriptions
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    op.execute(
        """
        INSERT INTO organization_features (organization_id, flag)
        SELECT publisher_id, flag FROM publisher_features
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    op.execute(
        """
        INSERT INTO organization_domains
            (id, organization_id, domain, status, verified_at,
             last_checked_at, failed_attempts, last_error,
             created_at, updated_at)
        SELECT id, publisher_id, domain, status, verified_at,
               last_checked_at, failed_attempts, last_error,
               created_at, updated_at
        FROM publisher_domains
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    # 个人发布者（type=0）→ 所有者账号映射。
    op.execute(
        """
        CREATE TEMP TABLE _pub_owner AS
        SELECT p.id AS publisher_id,
               (SELECT m.account_id FROM publisher_members m
                 WHERE m.publisher_id = p.id AND m.role = 100
                   AND m.joined_at IS NOT NULL
                 ORDER BY m.created_at LIMIT 1) AS account_id
        FROM publishers p WHERE p.type = 0
        """
    )

    # posts：organization_id 可空 + coauthor_ids
    op.add_column("posts", sa.Column("organization_id", sa.Uuid(), nullable=True))
    op.add_column(
        "posts",
        sa.Column(
            "coauthor_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
    )
    op.create_foreign_key(
        "posts_organization_id_fkey",
        "posts",
        "organizations",
        ["organization_id"],
        ["id"],
    )
    op.execute(
        """
        UPDATE posts SET organization_id = publisher_id
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    op.execute(
        """
        UPDATE posts
        SET account_id = COALESCE(
            (SELECT account_id FROM _pub_owner
              WHERE publisher_id = posts.publisher_id), account_id)
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 0)
        """
    )
    op.drop_constraint(
        "posts_publisher_id_fkey", "posts", type_="foreignkey"
    )
    op.drop_index("ix_posts_publisher_created", table_name="posts")
    op.drop_column("posts", "publisher_id")
    op.create_index(
        "ix_posts_organization_created",
        "posts",
        ["organization_id", "created_at"],
        unique=False,
    )

    # post_collections：账号/组织双归属
    op.add_column(
        "post_collections", sa.Column("account_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "post_collections",
        sa.Column("organization_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "post_collections_organization_id_fkey",
        "post_collections",
        "organizations",
        ["organization_id"],
        ["id"],
    )
    op.execute(
        """
        UPDATE post_collections SET organization_id = publisher_id
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    op.execute(
        """
        UPDATE post_collections
        SET account_id = (
            SELECT account_id FROM _pub_owner
             WHERE publisher_id = post_collections.publisher_id)
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 0)
        """
    )
    op.execute(
        """
        DELETE FROM post_collection_items WHERE collection_id IN (
            SELECT id FROM post_collections
             WHERE account_id IS NULL AND organization_id IS NULL)
        """
    )
    op.execute(
        """
        DELETE FROM post_collections
        WHERE account_id IS NULL AND organization_id IS NULL
        """
    )
    op.drop_constraint(
        "post_collections_publisher_id_fkey",
        "post_collections",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_post_collections_slug", "post_collections", type_="unique"
    )
    op.drop_column("post_collections", "publisher_id")
    op.create_index(
        "uq_post_collections_account_slug",
        "post_collections",
        ["account_id", "slug"],
        unique=True,
        postgresql_where=sa.text("account_id IS NOT NULL"),
    )
    op.create_index(
        "uq_post_collections_organization_slug",
        "post_collections",
        ["organization_id", "slug"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NOT NULL"),
    )

    # sticker_packs
    op.add_column(
        "sticker_packs", sa.Column("account_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "sticker_packs", sa.Column("organization_id", sa.Uuid(), nullable=True)
    )
    op.create_foreign_key(
        "sticker_packs_organization_id_fkey",
        "sticker_packs",
        "organizations",
        ["organization_id"],
        ["id"],
    )
    op.execute(
        """
        UPDATE sticker_packs SET organization_id = publisher_id
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    op.execute(
        """
        UPDATE sticker_packs
        SET account_id = (
            SELECT account_id FROM _pub_owner
             WHERE publisher_id = sticker_packs.publisher_id)
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 0)
        """
    )
    # 无主贴纸包清理（个人发布者无 owner 时）。
    op.execute(
        """
        DELETE FROM sticker_owns WHERE pack_id IN (
            SELECT id FROM sticker_packs
             WHERE account_id IS NULL AND organization_id IS NULL)
        """
    )
    op.execute(
        """
        DELETE FROM stickers WHERE pack_id IN (
            SELECT id FROM sticker_packs
             WHERE account_id IS NULL AND organization_id IS NULL)
        """
    )
    op.execute(
        """
        DELETE FROM sticker_packs
        WHERE account_id IS NULL AND organization_id IS NULL
        """
    )
    op.drop_constraint(
        "sticker_packs_publisher_id_fkey", "sticker_packs", type_="foreignkey"
    )
    op.drop_index("ix_sticker_packs_publisher", table_name="sticker_packs")
    op.drop_column("sticker_packs", "publisher_id")
    op.create_index(
        "ix_sticker_packs_organization",
        "sticker_packs",
        ["organization_id"],
        unique=False,
    )
    op.create_index(
        "ix_sticker_packs_account",
        "sticker_packs",
        ["account_id"],
        unique=False,
    )

    # surveys
    op.add_column(
        "surveys", sa.Column("organization_id", sa.Uuid(), nullable=True)
    )
    op.create_foreign_key(
        "surveys_organization_id_fkey",
        "surveys",
        "organizations",
        ["organization_id"],
        ["id"],
    )
    op.execute(
        """
        UPDATE surveys SET organization_id = publisher_id
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 1)
        """
    )
    op.execute(
        """
        UPDATE surveys
        SET account_id = COALESCE(
            (SELECT account_id FROM _pub_owner
              WHERE publisher_id = surveys.publisher_id), account_id)
        WHERE publisher_id IN (SELECT id FROM publishers WHERE type = 0)
        """
    )
    op.drop_constraint(
        "surveys_publisher_id_fkey", "surveys", type_="foreignkey"
    )
    op.drop_index("ix_surveys_publisher_created", table_name="surveys")
    op.drop_column("surveys", "publisher_id")
    op.create_index(
        "ix_surveys_organization_created",
        "surveys",
        ["organization_id", "created_at"],
        unique=False,
    )

    # post_tags：归属改组织；个人发布者标签变为无主
    op.drop_constraint(
        "post_tags_owner_publisher_id_fkey", "post_tags", type_="foreignkey"
    )
    op.execute(
        """
        UPDATE post_tags SET owner_publisher_id = NULL
        WHERE owner_publisher_id IN (SELECT id FROM publishers WHERE type = 0)
        """
    )
    op.alter_column(
        "post_tags",
        "owner_publisher_id",
        new_column_name="owner_organization_id",
    )
    op.create_foreign_key(
        "post_tags_owner_organization_id_fkey",
        "post_tags",
        "organizations",
        ["owner_organization_id"],
        ["id"],
    )

    op.execute("DROP TABLE _pub_owner")
    op.drop_table("publisher_domains")
    op.drop_table("publisher_features")
    op.drop_table("publisher_members")
    op.drop_table("publisher_subscriptions")
    op.drop_table("publishers")


def downgrade() -> None:
    op.create_table(
        "publishers",
        sa.Column("type", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("nick", sa.String(length=64), nullable=False),
        sa.Column("bio", sa.Text(), nullable=False),
        sa.Column("picture_id", sa.Uuid(), nullable=True),
        sa.Column("background_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.Column(
            "deleted_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_publishers_name"),
    )
    op.create_table(
        "publisher_domains",
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column(
            "verified_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "last_checked_at",
            app.db.base.UTCDateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "publisher_id", "domain", name="uq_publisher_domains"
        ),
    )
    op.create_table(
        "publisher_features",
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("flag", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.PrimaryKeyConstraint("publisher_id", "flag"),
    )
    op.create_table(
        "publisher_members",
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Integer(), nullable=False),
        sa.Column(
            "joined_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column("invited_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "publisher_id", "account_id", name="uq_publisher_members_account"
        ),
    )
    op.create_index(
        "ix_publisher_members_account",
        "publisher_members",
        ["account_id"],
        unique=False,
    )
    op.create_table(
        "publisher_subscriptions",
        sa.Column("publisher_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.Integer(), nullable=False),
        sa.Column("notify", sa.Boolean(), nullable=False),
        sa.Column(
            "last_read_at",
            app.db.base.UTCDateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "reviewed_at",
            app.db.base.UTCDateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("reviewed_by_account_id", sa.Uuid(), nullable=True),
        sa.Column("reject_reason", sa.String(length=500), nullable=True),
        sa.Column(
            "ended_at", app.db.base.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "created_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False
        ),
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("public.uuid_generate_v7()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["publisher_id"], ["publishers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "publisher_id",
            "account_id",
            name="uq_publisher_subscriptions_account",
        ),
    )
    op.create_index(
        "ix_publisher_subscriptions_account",
        "publisher_subscriptions",
        ["account_id"],
        unique=False,
    )

    op.execute(
        """
        INSERT INTO publishers
            (id, type, name, nick, bio, picture_id, background_id,
             created_at, updated_at, deleted_at)
        SELECT id, 1, name, nick, bio, picture_id, background_id,
               created_at, updated_at, deleted_at
        FROM organizations
        """
    )
    op.execute(
        """
        INSERT INTO publisher_members
            (id, publisher_id, account_id, role, joined_at, invited_by,
             created_at, updated_at)
        SELECT id, organization_id, account_id, role, joined_at, invited_by,
               created_at, updated_at
        FROM organization_members
        """
    )
    op.execute(
        """
        INSERT INTO publisher_subscriptions
            (id, publisher_id, account_id, state, notify, last_read_at,
             reviewed_at, reviewed_by_account_id, reject_reason, ended_at,
             created_at, updated_at)
        SELECT id, organization_id, account_id, state, notify, last_read_at,
               reviewed_at, reviewed_by_account_id, reject_reason, ended_at,
               created_at, updated_at
        FROM organization_subscriptions
        """
    )
    op.execute(
        """
        INSERT INTO publisher_features (publisher_id, flag)
        SELECT organization_id, flag FROM organization_features
        """
    )
    op.execute(
        """
        INSERT INTO publisher_domains
            (id, publisher_id, domain, status, verified_at,
             last_checked_at, failed_attempts, last_error,
             created_at, updated_at)
        SELECT id, organization_id, domain, status, verified_at,
               last_checked_at, failed_attempts, last_error,
               created_at, updated_at
        FROM organization_domains
        """
    )

    op.add_column(
        "posts", sa.Column("publisher_id", sa.Uuid(), nullable=True)
    )
    op.execute("UPDATE posts SET publisher_id = organization_id")
    op.create_foreign_key(
        "posts_publisher_id_fkey", "posts", "publishers", ["publisher_id"], ["id"]
    )
    op.create_index(
        "ix_posts_publisher_created",
        "posts",
        ["publisher_id", "created_at"],
        unique=False,
    )
    op.drop_index("ix_posts_organization_created", table_name="posts")
    op.drop_constraint(
        "posts_organization_id_fkey", "posts", type_="foreignkey"
    )
    op.drop_column("posts", "coauthor_ids")
    op.drop_column("posts", "organization_id")

    op.add_column(
        "post_collections",
        sa.Column("publisher_id", sa.Uuid(), nullable=True),
    )
    op.execute(
        "UPDATE post_collections "
        "SET publisher_id = COALESCE(organization_id, account_id)"
    )
    op.create_foreign_key(
        "post_collections_publisher_id_fkey",
        "post_collections",
        "publishers",
        ["publisher_id"],
        ["id"],
    )
    op.create_unique_constraint(
        "uq_post_collections_slug", "post_collections", ["publisher_id", "slug"]
    )
    op.drop_index(
        "uq_post_collections_account_slug", table_name="post_collections"
    )
    op.drop_index(
        "uq_post_collections_organization_slug", table_name="post_collections"
    )
    op.drop_constraint(
        "post_collections_organization_id_fkey",
        "post_collections",
        type_="foreignkey",
    )
    op.drop_column("post_collections", "organization_id")
    op.drop_column("post_collections", "account_id")

    op.add_column(
        "sticker_packs",
        sa.Column("publisher_id", sa.Uuid(), nullable=True),
    )
    op.execute(
        "UPDATE sticker_packs "
        "SET publisher_id = COALESCE(organization_id, account_id)"
    )
    op.create_foreign_key(
        "sticker_packs_publisher_id_fkey",
        "sticker_packs",
        "publishers",
        ["publisher_id"],
        ["id"],
    )
    op.create_index(
        "ix_sticker_packs_publisher",
        "sticker_packs",
        ["publisher_id"],
        unique=False,
    )
    op.drop_index(
        "ix_sticker_packs_organization", table_name="sticker_packs"
    )
    op.drop_index("ix_sticker_packs_account", table_name="sticker_packs")
    op.drop_constraint(
        "sticker_packs_organization_id_fkey",
        "sticker_packs",
        type_="foreignkey",
    )
    op.drop_column("sticker_packs", "organization_id")
    op.drop_column("sticker_packs", "account_id")

    op.add_column(
        "surveys", sa.Column("publisher_id", sa.Uuid(), nullable=True)
    )
    op.execute(
        "UPDATE surveys SET publisher_id = COALESCE(organization_id, account_id)"
    )
    op.create_foreign_key(
        "surveys_publisher_id_fkey",
        "surveys",
        "publishers",
        ["publisher_id"],
        ["id"],
    )
    op.create_index(
        "ix_surveys_publisher_created",
        "surveys",
        ["publisher_id", "created_at"],
        unique=False,
    )
    op.drop_index(
        "ix_surveys_organization_created", table_name="surveys"
    )
    op.drop_constraint(
        "surveys_organization_id_fkey", "surveys", type_="foreignkey"
    )
    op.drop_column("surveys", "organization_id")

    op.drop_constraint(
        "post_tags_owner_organization_id_fkey", "post_tags", type_="foreignkey"
    )
    op.alter_column(
        "post_tags",
        "owner_organization_id",
        new_column_name="owner_publisher_id",
    )
    op.execute(
        """
        UPDATE post_tags SET owner_publisher_id = NULL
        WHERE owner_publisher_id IS NOT NULL
          AND owner_publisher_id NOT IN (SELECT id FROM publishers)
        """
    )
    op.create_foreign_key(
        "post_tags_owner_publisher_id_fkey",
        "post_tags",
        "publishers",
        ["owner_publisher_id"],
        ["id"],
    )

    op.drop_table("organization_domains")
    op.drop_table("organization_features")
    op.drop_table("organization_members")
    op.drop_table("organization_subscriptions")
    op.drop_table("organizations")
