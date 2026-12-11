"""Default permission grants are seeded idempotently at auth startup."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from auth.models import RolePermission
from auth.permissions import ALL_PERMISSIONS, DEFAULT_GRANTS
from auth.seed_permissions import seed_permission_grants


async def test_seed_permission_grants_is_idempotent(auth_db: AsyncSession) -> None:
    expected = sum(len(points) for points in DEFAULT_GRANTS.values())

    first = await seed_permission_grants(auth_db)
    second = await seed_permission_grants(auth_db)

    assert first == expected
    assert second == 0
    total = (
        await auth_db.execute(select(func.count()).select_from(RolePermission))
    ).scalar_one()
    assert total == expected


async def test_super_admin_seed_covers_every_permission(
    auth_db: AsyncSession,
) -> None:
    await seed_permission_grants(auth_db)

    granted = set(
        (
            await auth_db.execute(
                select(RolePermission.permission).where(
                    RolePermission.role_name == "admin:super_admin",
                    RolePermission.enabled.is_(True),
                )
            )
        ).scalars()
    )
    assert granted == set(ALL_PERMISSIONS)
