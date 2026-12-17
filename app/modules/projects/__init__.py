"""项目广场模块：Project + ProjectApplication + ProjectMember。模块公共 API——跨模块 import 的唯一合法入口。"""

from __future__ import annotations

from typing import Any

_exported_routers: list[Any] | None = None
_exported_graphql: list[Any] | None = None


def __getattr__(name: str) -> Any:
    global _exported_routers, _exported_graphql
    if name == "ROUTERS":
        if _exported_routers is None:
            from app.modules.projects.router import router

            _exported_routers = [router]
        return _exported_routers
    if name == "GRAPHQL":
        if _exported_graphql is None:
            from app.modules.projects.graphql import ProjectsQuery

            _exported_graphql = [ProjectsQuery]
        return _exported_graphql
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


async def developer_project(db: Any, project_id: Any, actor_id: Any) -> dict[str, Any]:
    from sqlalchemy import select

    from app.err import BizError, CommonErr
    from app.modules.projects.models import Project, ProjectMember

    project = await db.get(Project, project_id)
    if project is None or project.status != "active":
        raise BizError(CommonErr.NOT_FOUND, "project not found")
    member = await db.scalar(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == actor_id,
            ProjectMember.status == "active",
            ProjectMember.role.in_(["owner", "manager"]),
        )
    )
    if project.applicant_id != actor_id and member is None:
        raise BizError(CommonErr.FORBIDDEN, "project management required")
    return dict(
        id=str(project.id),
        slug=str(project.id),
        name=project.title,
        description=project.description,
        created_at=project.created_at,
        updated_at=project.updated_at,
        deleted_at=None,
    )
