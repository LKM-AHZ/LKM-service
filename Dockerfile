# syntax=docker/dockerfile:1
# ---- 构建阶段:用 uv 安装依赖 ----
FROM python:3.13-slim-bookworm AS builder
COPY --from=ghcr.io/astral-sh/uv:0.12.12 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
# 运行时 + ops（seed/迁移容器同样用本镜像），不含 pytest/ruff 等开发工具。
RUN uv sync --frozen --no-install-project --no-dev --group ops

# ---- 运行阶段 ----
FROM python:3.13-slim-bookworm
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
       poppler-utils libreoffice-writer libreoffice-impress \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app"

# **跨仓库只走网络，不走 import**：本镜像不含 auth 源码。app/（已含原 core 底座）
# 由 COPY . . 带入，auth 域的 9 个端口由 app/ports_http 经 HTTP 缝调
# auth 服务的 /auth/internal/*。故不再有 lkm_auth 构建上下文。
COPY . .

RUN mkdir -p /data

ENV LKM_BLOG_REPO_DIR=/data/blog_repos \
    LKM_FILES_STORE_DIR=/data/files_store

# 非 root 运行：进程只需要写 /data（blog 仓库、落盘文件）与 /tmp（上传/转换的临时目录），
# 代码与环境属于 root 且只读。此前以 root 跑意味着「上传一个文档 → LibreOffice 解析 →
# 拿到进程全部凭据（DB/S3/JWT）」的爆炸半径是整个节点。
RUN groupadd --gid 10001 lkm \
    && useradd --uid 10001 --gid lkm --create-home --shell /usr/sbin/nologin lkm \
    && chown -R lkm:lkm /data \
    && chmod +x /app/deploy/docker-entrypoint.sh
ENV HOME=/home/lkm
USER lkm

ENTRYPOINT ["/app/deploy/docker-entrypoint.sh"]

EXPOSE 8000
# 多 worker：默认单 worker（语义不变），设 LKM_WEB_WORKERS=N 水平跑满 CPU。
# 监听地址可用 LKM_BACKEND_HOST / LKM_BACKEND_PORT 覆盖；compose/k8s 的探针与映射需同步。
# 启停：uvicorn 收 SIGTERM 通知各 worker，FastAPI lifespan yield 后清理。
CMD ["sh", "-c", "exec uvicorn main:app --host ${LKM_BACKEND_HOST:-0.0.0.0} --port ${LKM_BACKEND_PORT:-8000} --workers ${LKM_WEB_WORKERS:-1} --timeout-graceful-shutdown ${LKM_WEB_SHUTDOWN_TIMEOUT:-30}"]
