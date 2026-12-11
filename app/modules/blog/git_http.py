import asyncio
import base64
import binascii
import contextlib
import logging
import os
import signal
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import get_read_session, new_session
from app.err import BizError, CommonErr
from app.modules.blog import backfill, git_svc
from app.modules.blog.locks import repo_lock
from app.modules.blog.models import BlogSeries
from app.ports.users import verify_password

logger = logging.getLogger(__name__)

_session_factory = new_session  # 缝：测试可替换为注入会话

git_router = APIRouter(prefix="/blog/git", tags=["blog-git"])


def _decode_basic_auth(header: str) -> tuple[str, str] | None:
    """解析 Basic Authorization 头为 (username, password)。

    仅当 header 为合法 Basic 凭据时返回元组；base64 解码失败、非 UTF-8、
    缺少冒号等格式错误返回 None，由调用方回退匿名读。
    """
    if not header.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(header[6:]).decode("utf-8")
        username, password = decoded.split(":", 1)
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    return username, password


def _parse_git_response(stdout: bytes) -> Response:
    """解析 git http-backend 的 CGI 输出为 HTTP Response。"""
    header_end = stdout.find(b"\r\n\r\n")
    if header_end != -1:
        header_section = stdout[:header_end].decode("utf-8", errors="replace")
        response_body = stdout[header_end + 4 :]
    else:
        header_section = ""
        response_body = stdout

    status_code = 200
    content_type = "application/octet-stream"
    response_headers: dict[str, str] = {}

    for line in header_section.split("\r\n"):
        if line.lower().startswith("status:"):
            with contextlib.suppress(ValueError, IndexError):
                status_code = int(line.split(":", 1)[1].strip().split()[0])
        elif ":" in line:
            key, value = line.split(":", 1)
            response_headers[key.strip()] = value.strip()

    content_type = response_headers.pop("Content-Type", content_type)

    return Response(
        content=response_body,
        status_code=status_code,
        media_type=content_type,
        headers=response_headers,
    )


def _is_receive_pack(request: Request) -> bool:
    """仅 POST git-receive-pack 视为写（push）；读/其他不触发回填。"""
    if request.method.lower() != "post":
        return False
    return request.url.path.endswith("/git-receive-pack")


async def _resolve_series(db: AsyncSession, repo_name: str) -> BlogSeries | None:
    """repo_name → blog_series；无记录（孤儿仓库）返回 None。"""
    return (
        (await db.execute(
            select(BlogSeries)
            .where(BlogSeries.repo_name == repo_name)
            .execution_options(populate_existing=True)
        ))
        .scalars()
        .first()
    )


async def _resolve_series_id(db: AsyncSession, repo_name: str) -> uuid.UUID | None:
    """repo_name → blog_series.id；无记录（孤儿仓库）返回 None。"""
    series = await _resolve_series(db, repo_name)
    return series.id if series is not None else None


async def _authenticate_credentials(
    db: AsyncSession, username: str, password: str
) -> tuple[uuid.UUID, str] | None:
    """校验一组 Basic 凭证，通过则返回 ``(user_id, username)``，否则 None。

    拆库/融合两条形态都由 ``core.ports.users.verify_password`` 决定（auth 是 users 表唯一
    owner，业务侧不该知道自己有没有该表）：拆库走 auth 内部验密端点，融合形态由 auth 侧用
    传入的 ``db`` 就地查 User 行。缝不可用/畸形时**按未认证收场（fail-closed）**——
    拿不到真值就绝不放行。
    """
    try:
        verified = await verify_password(db, username, password)
    except BizError as exc:
        logger.warning("git Basic Auth 凭证缝不可用，按未认证收场: %s", exc)
        return None
    if verified is None:
        return None
    return uuid.UUID(str(verified["user_id"])), str(verified["username"])


async def _push_identity(
    db: AsyncSession, request: Request
) -> tuple[uuid.UUID, str]:
    """先验密，匿名请求和外部 AUTH 调用不占用仓库锁。"""
    auth = request.headers.get("Authorization", "")
    creds = _decode_basic_auth(auth)
    if creds is None:
        # 缺失或格式非法的 Basic 凭据都算未认证。挑战头是**协议必需**：少了它 git 不会
        # 提示输入凭据（BizError.headers 会原样下发，见 core.err）。
        raise BizError(
            CommonErr.UNAUTHORIZED,
            "Authentication required",
            headers={"WWW-Authenticate": 'Basic realm="lkm-git"'},
        )
    username, password = creds
    identity = await _authenticate_credentials(db, username, password)
    if identity is None:
        raise BizError(CommonErr.UNAUTHORIZED, "Invalid credentials")
    return identity


async def _require_owner_for_push(
    db: AsyncSession,
    repo_name: str,
    request: Request,
    *,
    identity: tuple[uuid.UUID, str] | None = None,
) -> str:
    """按拿到仓库锁之后的属主授权，拒绝孤儿仓库或已换属主的同名仓库。"""
    user_id, authed_username = identity or await _push_identity(db, request)
    series = await _resolve_series(db, repo_name)
    if series is None or series.owner_id != user_id:
        raise BizError(CommonErr.FORBIDDEN, "Not repository owner")
    return authed_username


async def maybe_backfill_after_push(repo_name: str, old_sha: str | None) -> None:
    """http-backend 成功后调用；push 内容回填 blog_content，失败只记日志不阻塞。

    自建独立写会话并 commit（get_read_session 不 commit 会丢弃 flush）；隔离此写路径，
    http-backend 代理本身保持只读。孤儿仓库(无 blog_series)跳过。
    """
    db = await _session_factory()
    try:
        series_id = await _resolve_series_id(db, repo_name)
        if series_id is None:
            logger.warning(
                "blog push 命中孤儿仓库(无 blog_series), 跳过回填: %s", repo_name
            )
            return
        await backfill.backfill_series_from_git(
            db,
            repo_name,
            series_id,
            old_sha,
            push_at=datetime.now(UTC),
        )
        await db.commit()
    except Exception:
        await db.rollback()
        logger.exception("blog push 回填失败(不阻塞): repo=%s", repo_name)
    finally:
        await db.close()


async def _stream_to_stdin(proc: asyncio.subprocess.Process, request: Request) -> None:
    """把请求体流式写入 git http-backend 的 stdin，写完关闭 stdin。"""
    assert proc.stdin is not None
    try:
        async for chunk in request.stream():
            proc.stdin.write(chunk)
            await proc.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        # 进程可能已提前退出（如 push 被拒），写失败可忽略
        pass
    finally:
        with contextlib.suppress(Exception):
            proc.stdin.close()


async def _read_pipe(stream: asyncio.StreamReader | None) -> bytes:
    """抽干一个管道到 EOF（stdout/stderr 恒为 PIPE，None 仅作防御）。"""
    if stream is None:
        return b""
    return await stream.read()


async def _stop_backend(proc: asyncio.subprocess.Process) -> None:
    """销毁整个进程组，避免 http-backend 退出后 receive-pack 继续修改 refs。"""
    with contextlib.suppress(ProcessLookupError):
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    await proc.wait()


#: git smart HTTP 的请求体是协议原文（fetch 的 upload-pack / push 的 receive-pack）。
_GIT_REQUEST_BODY: dict[str, Any] = {
    "required": False,
    "content": {
        content_type: {
            "schema": {"type": "string", "format": "binary"},
        }
        for content_type in (
            "application/x-git-receive-pack-request",
            "application/x-git-upload-pack-request",
            "application/octet-stream",
        )
    },
}


@git_router.post(
    "/{repo_name}.git/{rest:path}",
    operation_id="git_http_backend_post",
    openapi_extra={"requestBody": _GIT_REQUEST_BODY},
)
@git_router.get(
    "/{repo_name}.git/{rest:path}",
    operation_id="git_http_backend_get",
)
async def git_http_backend(
    repo_name: str,
    rest: str,
    request: Request,
    db: AsyncSession = Depends(get_read_session),
) -> Response:
    git_svc.validate_repo_name(repo_name)
    if ".." in rest.split("/") or "\\" in rest:
        raise BizError(CommonErr.INVALID_INPUT, "Invalid repository path")
    root = str(await asyncio.to_thread(os.path.abspath, settings.blog_repo_dir))
    repo_path = os.path.join(root, f"{repo_name}.git")

    if not await asyncio.to_thread(os.path.isdir, repo_path) or await asyncio.to_thread(
        os.path.islink, repo_path
    ):
        raise BizError(CommonErr.NOT_FOUND, "Repository not found")

    is_push = _is_receive_pack(request)

    env = os.environ.copy()
    env["GIT_PROJECT_ROOT"] = root
    env["GIT_HTTP_EXPORT_ALL"] = "1"
    env["PATH_INFO"] = f"/{repo_name}.git/{rest}"
    env["REQUEST_METHOD"] = request.method
    env["CONTENT_TYPE"] = request.headers.get("Content-Type", "")
    env["CONTENT_LENGTH"] = request.headers.get("Content-Length", "0")
    qs = str(request.url.query) if request.url.query else ""
    env["QUERY_STRING"] = qs

    # Basic Auth 校验（读权限门槛；会话由 FastAPI 依赖注入统一管理）
    if not is_push:
        auth = request.headers.get("Authorization", "")
        creds = _decode_basic_auth(auth)
        if creds is not None:
            username, password = creds
            identity = await _authenticate_credentials(db, username, password)
            if identity is not None:
                # 用缝回传的权威用户名（拆库形态下业务库已无该行可取）
                env["REMOTE_USER"] = identity[1]
        elif auth.startswith("Basic "):
            # 仅格式错误（非 base64/缺冒号/非 UTF-8）回退匿名读；DB/内部错误不在此捕获，正常传播
            logger.warning("git Basic Auth 格式无效，回退为匿名（读公开）")

    async def _run_backend(old_sha: str | None) -> Response:
        try:
            proc = await asyncio.create_subprocess_exec(
                "git",
                "http-backend",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                start_new_session=os.name == "posix",
            )
        except FileNotFoundError:
            raise BizError(CommonErr.INTERNAL_ERROR, "git executable not found") from None

        out_task = asyncio.create_task(_read_pipe(proc.stdout))
        err_task = asyncio.create_task(_read_pipe(proc.stderr))
        try:
            async with asyncio.timeout(120):
                await _stream_to_stdin(proc, request)
                stdout = await out_task
                stderr = await err_task
                await proc.wait()
        except TimeoutError:
            await _stop_backend(proc)
            raise BizError(CommonErr.TIMEOUT, "Git operation timed out") from None
        except BaseException:
            await _stop_backend(proc)
            raise
        finally:
            for _task in (out_task, err_task):
                if not _task.done():
                    _task.cancel()
            await asyncio.gather(out_task, err_task, return_exceptions=True)

        resp = _parse_git_response(stdout)
        if resp.status_code >= 400 and stderr.strip():
            logger.warning(
                "git http-backend 失败 repo=%s status=%s stderr=%s",
                repo_name,
                resp.status_code,
                stderr.decode("utf-8", errors="replace").strip()[:2000],
            )
        if is_push and resp.status_code < 400:
            # 只看状态码不够：receive-pack 即使拒更（非快进/钩子拒）也回 200 + sideband
            # report-status，会对「其实没更新的仓库」跑回填，写出与仓库不一致的 blog_content。
            # 先确认 HEAD 真的变了再回填（首推时 old_sha 为 None，同样满足）。
            new_sha = await asyncio.to_thread(git_svc.revparse_or_none, repo_name)
            if new_sha and new_sha != old_sha:
                await maybe_backfill_after_push(repo_name, old_sha)
            else:
                logger.info(
                    "push 未推进 refs（被拒/空提交），跳过回填 repo=%s", repo_name
                )
        return resp

    if is_push:
        if rest != "git-receive-pack":
            raise BizError(CommonErr.INVALID_INPUT, "Invalid push path")
        identity = await _push_identity(db, request)
        async with repo_lock(repo_name):
            env["REMOTE_USER"] = await _require_owner_for_push(
                db, repo_name, request, identity=identity
            )
            old_sha = await asyncio.to_thread(git_svc.revparse_or_none, repo_name)
            return await _run_backend(old_sha)
    return await _run_backend(None)
