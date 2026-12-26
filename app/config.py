import os
import urllib.parse
from typing import ClassVar, Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.secrets import reveal

_PERMISSIVE_ENVS: set[str] = {"dev", "local", "test"}

_DEV_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:4321",
    "http://localhost:5173",
)

#: 站点身份里一旦出现这些片段，说明部署还停在「示例 / 本地」阶段。
#: 与密钥占位（change-me 之类）分开判断：域名占位不会让进程起不来，只会让
#: WebAuthn / OAuth / 预签名 URL 在**真实用户面前静默失败**，故必须同样拦在生产之外。
_SITE_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "localhost",
    "127.0.0.1",
    "example",
    "change-me",
    "changeme",
    "your-",
    "placeholder",
)


def _site_host(value: str) -> str:
    """取 URL / 裸主机名的小写 host；解析失败返回空串（交给调用方判占位）。"""
    raw = (value or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "//" + raw
    try:
        return (urllib.parse.urlsplit(raw).hostname or "").lower()
    except ValueError:
        return ""


def _is_placeholder_site(value: str) -> bool:
    """站点身份值是否仍是占位（空 / 本地回环 / .example 示例域 / change-me 之类）。"""
    raw = (value or "").strip().lower()
    if not raw:
        return True
    host = _site_host(raw)
    probe = host or raw
    return any(marker in probe for marker in _SITE_PLACEHOLDER_MARKERS)


class Settings(BaseSettings):
    # 支持项目根目录的 .env 加载（本地开发）；生产无 .env 时走环境变量/默认值
    model_config: ClassVar[SettingsConfigDict] = SettingsConfigDict(
        env_prefix="LKM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "dev"

    app_name: str = "LKM-API"
    app_version: str = "0.0.2"
    api_prefix: str = "/api/v1"

    # Weather: shared credentials stay on the server. Zero domestic budget disables
    # upstream calls until the operator confirms their actual account allowance.
    weather_enabled: bool = True
    weather_open_meteo_mode: Literal["disabled", "noncommercial", "licensed"] = (
        "noncommercial"
    )
    weather_open_meteo_url: str = "https://api.open-meteo.com/v1/forecast"
    weather_open_meteo_key: SecretStr = SecretStr("")
    weather_open_meteo_monthly_limit: int = Field(250_000, ge=0)
    weather_open_meteo_daily_limit: int = Field(9_000, ge=0)
    weather_qweather_host: str = ""
    weather_qweather_key: SecretStr = SecretStr("")
    weather_qweather_private_key: SecretStr = SecretStr("")
    weather_qweather_key_id: str = ""
    weather_qweather_project_id: str = ""
    weather_qweather_developer_id: str = ""
    weather_qweather_monthly_limit: int = Field(0, ge=0)
    weather_qweather_daily_limit: int = Field(0, ge=0)
    weather_qweather_rps: int = Field(1, ge=1, le=100)
    weather_allow_paid: bool = False
    weather_paid_monthly_requests: int = Field(0, ge=0)
    weather_paid_max_cents: int = Field(0, ge=0)
    weather_paid_request_cost_cents: int = Field(0, ge=0)
    weather_request_timeout_s: float = Field(8.0, ge=1, le=30)
    weather_anonymous_per_minute: int = Field(30, ge=1, le=300)

    @model_validator(mode="after")
    def _weather_endpoint_policy(self) -> "Settings":
        if self.weather_open_meteo_mode == "licensed":
            host = urllib.parse.urlsplit(self.weather_open_meteo_url).hostname
            if host == "api.open-meteo.com":
                raise ValueError(
                    "licensed weather requires a licensed customer or self-hosted endpoint"
                )
        return self

    # HTTP 服务进程（backend / auth）的 Host 头白名单，逗号分隔；"*" = 不校验。
    allowed_hosts: str = ""
    # CORS 显式来源白名单，逗号分隔（如 http://localhost:4321,http://localhost:5173）。
    cors_origins: str = ""

    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "lkm"
    db_user: str = "postgres"
    db_password: SecretStr = SecretStr("")

    # 连接池（PostgreSQL/asyncpg 生效）
    db_pool_size: int = 10
    db_pool_max_overflow: int = 20
    # 取连接前 ping 探活，剔除坏连接
    db_pool_pre_ping: bool = True
    # 连接达到回收时间后重建。
    db_pool_recycle_s: int = 1800
    db_pool_timeout_s: float = 30.0
    # 服务端语句超时（毫秒）：PG 侧兜底，慢查询不会无限期占住一条池连接。0 = 关闭。
    # 建连时随 `server_settings` 下发，只作用于 asyncpg 应用连接；Alembic 的 psycopg2
    # 同步连接不受影响（大表 DDL / 索引构建不会被误杀）。
    db_statement_timeout_ms: int = 30_000
    # 事务空闲超时（毫秒）：事务开着却长时间不发语句（典型是握着连接等下游 HTTP）时
    # 由 PG 主动断开，把池位还给别人。0 = 关闭。
    db_idle_tx_timeout_ms: int = 60_000
    # worker / 后台批处理的**独立**池：
    db_worker_pool_size: int = 5
    db_worker_pool_max_overflow: int = 10

    # JWT 签名：auth 持私钥签发，backend/网关持公钥验签。
    jwt_private_key: SecretStr | None = None
    jwt_public_key: SecretStr | None = None
    # 亦可给 PEM 文件路径（k8s Secret 卷 / compose 只读挂载）；内联值优先于文件。
    jwt_private_key_file: str = ""
    jwt_public_key_file: str = ""
    # 运行期从 AUTH ``/.well-known/jwks.json`` 拉取验签公钥的**刷新间隔**（秒）。
    jwks_refresh_s: int = 300
    # 缓存防穿透的布隆过滤器：
    bloom_filter_enabled: bool = True
    bloom_filter_capacity: int = 100_000
    bloom_filter_error_rate: float = 0.001
    # 白名单「已预热」标记的存活秒数
    bloom_filter_seed_ttl_s: int = 7 * 24 * 3600
    # 帖详情读缓存 TTL。
    content_detail_cache_ttl_s: int = 60
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7

    # RBAC2 静态/动态职责分离策略：JSON 数组字符串（默认空 = 不限制）。
    # 解析与校验在 ``core.rbac_roles``（非法配置在 import 期抛 ValueError → 服务拒绝启动）。
    # 字段名 + ``env_prefix=LKM_`` 即 env 名，与 README 记载的部署契约一字不差。
    rbac_ssd_constraints: str = "[]"
    rbac_dsd_constraints: str = "[]"

    # 外部插件禁用名单（逗号分隔的入口点名，``LKM_PLUGIN_DENYLIST``）。
    # 在入口点 ``load()`` 之前剔除，因此被禁插件代码不会执行；内置模块不可禁用。
    # 其他插件若仍 require 被禁者的能力，装配期报「requires 无法满足」而非静默降级。
    plugin_denylist: str = ""

    # 后台 cookie 会话：access cookie 存活分钟（refresh 天数复用 refresh_token_expire_days）
    admin_access_cookie_minutes: int = 15
    # 危险操作 step-up 2FA 的信任窗口（秒）。
    mfa_trust_seconds: int = 3600
    # 前台 Web 共享会话 cookie（HttpOnly）。留空 = 仅当前主机；跨子域共享时设
    # ``.example.com``（Web 客户端与 auth 不同源但同可注册域时由浏览器携带）。
    web_session_cookie_domain: str = ""
    web_session_cookie_days: int = 30
    # 一次性运维脚本与压测入口也统一走 Settings；敏感值不进入 repr。
    admin_password: SecretStr = SecretStr("")
    admin_2fa_dump: str = ""
    bench_user: str = "bench_user"
    bench_password: SecretStr = SecretStr("")
    bench_auth_login_url: str = "http://auth:8001/api/v1/auth/login/password"

    # 登录限流安全参数
    login_ip_max_per_min: int = 20
    login_global_max_per_min: int = 200
    login_window_seconds: int = 60

    # HTTP 进程监听地址（容器内网端口；compose/k8s 的映射与探针应与此一致）。
    # backend 两项由 Dockerfile 的 uvicorn 命令直接读取，不经过 Settings。
    backend_host: str = "0.0.0.0"
    backend_port: int = 8000
    auth_host: str = "0.0.0.0"
    auth_port: int = 8001
    # AUTH 启动时等待数据库的就绪重试退避（秒）
    auth_init_db_retry_min_s: float = 1.0
    auth_init_db_retry_max_s: float = 30.0

    # 密码登录失败锁定：累计失败达到阈值后锁定 N 分钟
    login_fail_lock_threshold: int = 5
    login_fail_lock_minutes: int = 15

    # 验证码 / 一次性授权码 / 挑战的有效期与尝试上限
    verification_code_ttl_minutes: int = 10
    verification_code_max_attempts: int = 3
    oauth_code_ttl_minutes: int = 5
    oauth_sudo_ttl_minutes: int = 5
    login_challenge_ttl_minutes: int = 5
    login_challenge_max_attempts: int = 5
    sudo_challenge_max_attempts: int = 5
    passkey_challenge_ttl_minutes: int = 5
    webauthn_timeout_ms: int = 60000
    totp_max_failed_attempts: int = 3
    recovery_max_failed_attempts: int = 3
    online_window_minutes: int = 10

    # 认证域限流阈值（次数 / 窗口秒），见 auth/limits.py
    rate_limit_code_max: int = 5
    rate_limit_code_window_s: int = 3600
    rate_limit_refresh_max: int = 30
    rate_limit_refresh_window_s: int = 60
    rate_limit_global_verify_max: int = 10
    rate_limit_global_verify_window_s: int = 3600
    rate_limit_recover_begin_max: int = 3
    rate_limit_recover_begin_window_s: int = 3600
    rate_limit_recover_verify_max: int = 3
    rate_limit_recover_verify_window_s: int = 600
    rate_limit_admin_login_user_max: int = 5
    rate_limit_admin_login_user_window_s: int = 300
    rate_limit_admin_login_ip_max: int = 20
    rate_limit_admin_login_ip_window_s: int = 300
    rate_limit_challenge_create_max: int = 30
    rate_limit_challenge_create_window_s: int = 600

    # 上传与请求体上限
    avatar_max_bytes: int = 2 * 1024 * 1024
    qa_image_max_bytes: int = 20 * 1024 * 1024
    qa_webp_max_bytes: int = 5 * 1024 * 1024
    qa_image_max_pixels: int = 16_000_000
    featured_post_reward: int = Field(default=20, ge=0, le=10000)
    onboarding_data_max_bytes: int = 16 * 1024
    admission_list_max: int = 200

    # TOTP / 敏感数据加密密钥 — 独立密钥，勿与验证码 pepper 复用
    totp_encryption_key: SecretStr = SecretStr(
        "change-me-totp-encryption-key-at-least-32-bytes"
    )

    verification_code_pepper: SecretStr = SecretStr(
        "change-me-verification-code-pepper-at-least-32-bytes"
    )

    # OAuth (GitHub)
    github_client_id: str = ""
    github_client_secret: SecretStr = SecretStr("")
    github_redirect_uri: str = "http://localhost:8000/api/v1/auth/oauth/github/callback"
    frontend_callback: str = "http://localhost:5173/login/success"
    # GitHub Enterprise / 代理可通过这两项改端点；默认是 github.com 官方地址。
    github_oauth_base_url: str = "https://github.com/login/oauth"
    github_api_base_url: str = "https://api.github.com"

    # Passkey (WebAuthn)
    rp_id: str = "localhost"
    rp_name: str = "LKM Service"
    origin: str = "http://localhost:5173"

    files_store_dir: str = "files_store"
    max_upload_bytes: int = 100 * 1024 * 1024  # 单文件上传上限 100MB
    files_clamav_address: str = ""  # host:port；配置后扫描不可用则拒绝上传
    files_sensitive_terms: str = ""  # 逗号分隔；匹配文件名、描述与可提取正文
    files_preview_max_bytes: int = 50 * 1024 * 1024
    files_backup_dir: str = ""  # 独立挂载卷上的本地备份目录
    files_archive_after_days: int = 365
    files_archive_dir: str = ""  # 独立挂载卷上的低频归档目录

    # 统一配额上限（GET /quotas/me）。None = 不限制（默认，不改变既有行为）。
    quota_files_count: int | None = None
    quota_projects_count: int | None = None
    quota_columns_count: int | None = None

    redis_url: SecretStr = SecretStr(
        ""  # 空串 = 未启用 Redis
    )
    # Sentinel 发现：hosts 非空时优先于 redis_url 连接主节点。
    redis_sentinel_hosts: str = ""  # "host:port,host:port"
    redis_sentinel_master: str = ""
    redis_sentinel_password: SecretStr = SecretStr("")
    redis_sentinel_hosts_secondary: str = ""
    redis_sentinel_master_secondary: str = ""
    redis_sentinel_password_secondary: SecretStr = SecretStr("")

    # 第二后端 URL（如 Dragonfly）
    redis_url_secondary: SecretStr = SecretStr("")
    redis_secondary_prefixes: str = ""

    user_snap_l1_enabled: bool = True
    user_snap_l1_ttl_s: float = 10.0
    user_snap_l1_maxsize: int = 10000
    user_snap_singleflight_enabled: bool = True
    # 仅持锁实例回填 L2。
    cache_lock_enabled: bool = True
    cache_lock_ttl_s: float = 5.0
    cache_lock_wait_ms: int = 200

    # timeline/feed 列表校验后使用 msgspec 序列化。
    read_msgspec_enabled: bool = True

    graphql_max_depth: int = 10
    # 查询成本上限：按 schema 真实的字段/列表规模计分
    graphql_max_cost: int = 1000
    # 查询级时间预算（秒）：预算耗尽后拒绝后续 resolver
    graphql_timeout_s: float = 5.0
    # HTTP 兜底超时（秒）
    graphql_hard_timeout_s: float = 10.0
    # GraphQL 端点基址
    graphql_path: str = "/graphql"

    message_bus: Literal["pulsar", "rabbitmq"] = "pulsar"
    rabbitmq_url: SecretStr = SecretStr("")
    pulsar_url: str = ""
    # Pulsar Admin REST 基址，供 lag 上报拉取订阅 stats。
    pulsar_admin_url: str = ""
    # Admin REST 鉴权令牌（standalone 本地可空；生产设置）。
    pulsar_admin_token: SecretStr = SecretStr("")
    # 租户名：topic 形如 persistent://{tenant}/{namespace}/{name}
    pulsar_tenant: str = "lkm"
    # 消费失败重投上限：超过后进死信 topic persistent://{tenant}/system/dlq
    pulsar_dlq_max_redeliver: int = 1
    # lag 上报周期（秒）；API 进程统计各订阅 msgBacklog 到 Prometheus gauge
    pulsar_lag_interval_s: float = 30.0
    # readiness 探 broker 健康的 Admin REST 超时（秒）
    pulsar_probe_timeout_s: float = 2.0
    pulsar_probe_cache_s: float = 5.0
    # Pulsar 客户端操作超时（秒）
    pulsar_operation_timeout_s: float = 30.0
    # Accepted deliveries may finish on TERM before broker/pool teardown.
    # Pod terminationGracePeriodSeconds must also include cleanup time.
    worker_shutdown_timeout_s: float = Field(default=120.0, gt=0)

    # outbox relay（app/core/outbox_relay.py run_outbox_loop）
    outbox_relay_interval_s: float = 2.0  # relay 轮询周期
    outbox_leader_ttl_s: float = 60.0
    outbox_lock_ttl_s: float = 300.0
    outbox_archive_retention_s: float = 604800.0
    outbox_archive_batch: int = 500
    outbox_archive_interval_s: float = 3600.0
    # 单事件投递重试次数与指数退避上限（秒）。
    outbox_max_tries: int = 5
    outbox_backoff_cap_s: int = 3600

    # ---- 内容域领域事件（content.*，外部检索引擎增量同步的单一数据源）----
    content_events_enabled: bool = True

    # ---- 检索 ----
    # 检索引擎三选一，默认使用 pg。
    semantic_embedding_url: str = ""
    semantic_embedding_model: str = ""
    semantic_embedding_api_key: SecretStr = SecretStr("")
    semantic_similarity_threshold: float = Field(default=0.25, ge=-1, le=1)
    notable_calendar_path: str = ""
    feed_hot_window_days: int = Field(default=30, ge=1, le=3650)
    search_engine: Literal["pg", "meilisearch", "opensearch"] = "pg"
    # 事件驱动索引同步开关：
    search_sync_enabled: bool = True
    search_sync_batch_size: int = 200
    # Meilisearch（P2）
    search_meili_url: str = ""
    search_meili_api_key: SecretStr = SecretStr("")
    search_meili_index: str = "content"
    # OpenSearch（P3）
    search_opensearch_url: str = ""
    search_opensearch_user: str = ""
    search_opensearch_password: SecretStr = SecretStr("")
    search_opensearch_index: str = "content"

    # ---- 翻译 ----
    # LibreTranslate 兼容端点；留空=不翻译，``/sphere/translate`` 原样返回原文。
    # 配置后调用 POST {q, source:"auto", target, format:"text"}，读回 translatedText。
    translate_endpoint: str = ""
    translate_api_key: SecretStr = SecretStr("")

    # ---- 互动计数 ----
    # true（默认）：点赞/收藏/评论与明细同事务原子改计数列，读数为真值。
    # false：回退 Redis 增量 + 每分钟 flush
    counters_write_through: bool = True

    # ---- interaction 域 ----
    # 浏览记录保留期（天）：cron 每天删除超期行。
    interaction_view_log_retention_days: int = 90

    # ---- feed/timeline 物化 ----
    # fanout 写放大封顶：一条内容的受众超过此数即整条跳过写扩散，只把作者记入 Redis 大 V 集合，由读路径实时补拉。
    feed_fanout_max_followers: int = 2000
    # 新关注一位作者时回填其最近 N 条内容进该关注者的物化 feed（0 = 不回填）。
    feed_backfill_limit: int = 50
    # ---- 时间线全量回填 ----
    # 回填按此批量处理；起始时间留空时从最早记录开始。
    feed_backfill_batch_size: int = 500
    feed_backfill_since: str = ""

    # ---- notification 域 ----
    # 同类通知聚合窗口（秒）：同一 (收件人, 类型, 触发者, 目标) 的未读通知在此窗口内合并为一条（payload.count 累加）
    notification_aggregate_window_s: float = 3600.0
    # HarmonyOS NEXT Push Kit v3 uses service-account PS256 JWT (not FCM/OAuth).
    huawei_push_enabled: bool = False
    huawei_push_project_id: str = Field(default="", pattern=r"^[0-9]*$")
    huawei_push_key_id: str = ""
    huawei_push_sub_account: str = ""
    huawei_push_private_key: SecretStr = SecretStr("")
    huawei_push_category: str = "SUBSCRIPTION"
    huawei_push_test_message: bool = False
    huawei_push_token_url: str = "https://oauth-login.cloud.huawei.com/oauth2/v3/token"
    huawei_push_api_base_url: str = "https://push-api.cloud.huawei.com/v3"
    huawei_push_token_ttl_s: int = 3600

    # ---- Prefect 编排 ----
    prefect_enabled: bool = False
    # Prefect API 基址（如 http://prefect-server:4200/api）；prefect_enabled 时必填
    prefect_api_url: str = ""
    # 目标名 "<flow 名>/<deployment 名>"，如 user-dim-reconcile/reconcile
    prefect_deployment: str = ""
    # API 鉴权 token；自托管无鉴权可空
    prefect_api_token: SecretStr = SecretStr("")
    prefect_analytics_deployment: str = ""
    # 运营日报 flow 的目标名
    prefect_ops_daily_deployment: str = ""
    prefect_work_pool: str = "lkm"
    prefect_source: str = "/app"
    prefect_flow_deployment_name: str = "reconcile"
    # 用户维表全量对账的最大拍数
    user_dim_reconcile_max_rounds: int = 200

    # ---- 业务参数（产品口径，可按部署调整）----
    # 账户信用基线。
    credit_baseline: float = 100.0
    # 组织槽位与受保护标签配额。
    organization_slot_total: int = 3
    organization_protected_tag_total: int = 3
    # 问答悬赏总额上限（积分）。
    qa_max_bounty_points: int = 1000

    # ---- bot 面板 SSO 协议----
    bot_sso_audience: str = "lkm:bot"
    bot_sso_type: str = "bot_sso"
    bot_sso_issuer: str = "lkm-auth"
    bot_sso_account_level: str = "admin"
    bot_sso_ttl_seconds: int = 60

    # ---- ClickHouse 分析管道 ----
    # 默认关：不建连接、导出 no-op、admin 查询端点返回 503。
    clickhouse_enabled: bool = False
    # HTTP 接口基址（如 http://clickhouse:8123；https 走 8443 且 secure）
    clickhouse_url: str = ""
    clickhouse_database: str = "lkm"
    clickhouse_user: str = "default"
    clickhouse_password: SecretStr = SecretStr("")
    # 增量导出的单批窗口（行）：水位之后每次取这么多行，循环至不足一批（命令数恒定）
    clickhouse_export_window: int = 1000
    # admin 查询接口单页上限（用户传入 limit 会被裁剪到此值，防一次拖全表）
    clickhouse_query_limit_max: int = 200

    files_notify_token: SecretStr = SecretStr("")

    # AUTH 读面 HTTP seam：单体单用户快照 miss 回填可跨进程改走 AUTH 读端点。
    auth_http_url: str = ""
    auth_http_token: SecretStr = SecretStr("")
    auth_http_timeout_s: float = 3.0
    auth_http_retries: int = 2
    auth_http_circuit_failures: int = 5
    auth_http_circuit_reset_s: float = 30.0

    # 注册准入模式（P2）：
    # - open  ：注册即可用（默认，不改变现有体验）
    # - apply ：注册进 pending，管理员通过（admission_status=active）后才可登录
    # 敏感时期可切 apply，无需改代码。未知取值启动即校验失败。
    admission_mode: Literal["open", "apply"] = "open"

    # 每日待办摘要的可选 bot 推送（LKM-bot 的 OpenAPI：POST /api/v1/im/messages，
    # 需要 im scope 的 api key）。三项全部配置才启用；失败只告警，不影响站内信。
    bot_push_url: str = ""
    bot_push_api_key: SecretStr = SecretStr("")
    bot_push_umo: str = ""

    # 后台原生「机器人」页面读取 bot 面板数据用（BFF）：LKM-bot OpenAPI v1 的根地址
    # （如 http://lkmbot:6185/api/v1）与一把服务侧 API Key。Key 需要读取所用端点的 scope
    # （overview 需要 system/bot/provider/plugin）。未配置时原生页面降级为「未接入」，
    # 不影响 `/admin/bot/sso-ticket` 与 iframe 兜底。
    bot_api_base_url: str = ""
    bot_admin_api_key: SecretStr = SecretStr("")
    bot_admin_timeout_s: float = 8.0

    # bot → backend 的服务身份（与上面 ``bot_admin_api_key`` 方向相反：那把是「后端以服务身份
    # 调 bot 面板」，这把是「bot 以服务身份调后端内部文件面」）。两把密钥独立、不共用：复用会让
    # 一次泄漏同时打穿「读面板」与「写存储」两侧。
    # 未配置 → ``/api/v1/internal/*`` 全部 fail-closed 401，该面不会退化成公网可写存储桶。
    bot_internal_token: SecretStr = SecretStr("")
    # LiveKit 通话：``/chat/realtime/*`` 需要签发房间 token 并调用 RoomService。
    # 未配置 → 通话接口 fail-closed 503，不静默假装成功。
    centrifugo_url: str = "http://centrifugo:8000"
    centrifugo_api_key: SecretStr = SecretStr("")
    centrifugo_token_secret: SecretStr = SecretStr("")
    centrifugo_subscription_secret: SecretStr = SecretStr("")
    centrifugo_webhook_secret: SecretStr = SecretStr("")
    chat_presence_ttl_s: int = 60
    fcm_service_account_file: str = ""
    apns_private_key_file: str = ""
    apns_key_id: str = ""
    apns_team_id: str = ""
    apns_bundle_id: str = ""
    apns_sandbox: bool = False
    livekit_url: str = ""
    # 下发给客户端的 WebSocket 地址（ws:// 或 wss://）。容器内地址通常无法被客户端
    # 解析，故与 livekit_url 分开；留空则回落到 livekit_url。
    livekit_public_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: SecretStr = SecretStr("")
    # bot 产出媒体的入库约束：单对象上限与保留期（小时，0 = 不自动过期）。
    # 保留期到点后由清理任务删除；对象本身仍受 ``storage`` 后端（Local/S3）生命周期约束。
    bot_media_max_bytes: int = 32 * 1024 * 1024
    bot_media_ttl_hours: int = 168
    # 公开媒体 URL（``/api/v1/media/<id>?exp=&sig=``）的有效秒数：IM 平台收到消息后数秒内拉取，
    # 900s 足够且限制链接泄漏窗口。
    bot_media_url_ttl_s: int = 900

    # 外链信任策略（桌面远程图片校验 ``/stargate/domain-blocks/check``）：
    # 逗号分隔主机名，匹配自身及其子域。命中 blocklist 一律拒绝；命中 trusted 免确认。
    domain_blocklist: str = ""
    domain_trusted: str = ""
    # 链接预览抓取（``/scrap/link``）：只认 http(s)、拒绝内网地址、最多 3 次重定向。
    link_preview_timeout_s: float = 4.0
    link_preview_max_bytes: int = 512 * 1024

    # 仅 dev/local/test：允许 ``/auth/internal/dev-code`` 为 register 用途铸造验证码并回明文。
    # 供金路径脚本走真实验证码注册；生产（非宽松环境）启动即拒绝。默认关闭。
    dev_code_sink: bool = False

    # AUTH 独立库
    auth_db_host: str = "localhost"
    auth_db_port: int = 5432
    auth_db_name: str = "lkm_auth"
    auth_db_user: str = "postgres"
    auth_db_password: SecretStr = SecretStr("")
    auth_db_pool_size: int = 10
    auth_db_pool_max_overflow: int = 20
    auth_db_pool_pre_ping: bool = True

    # False 使用 create_all；True 执行 Alembic 迁移。
    use_alembic: bool = False
    # 多副本部署置 false：进程只校验 schema 版本，迁移由独立 Job 执行。
    migrate_on_start: bool = True

    sentry_dsn: SecretStr = SecretStr("")
    # Sentry 性能采样率（0~1）；仅 DSN 非空时才生效。
    sentry_traces_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)

    # metrics 默认启用，可通过 LKM_METRICS_ENABLED=false 关闭。
    metrics_enabled: bool = True
    # /metrics 暴露根路径（不经 api_prefix，供 Prometheus 探抓）
    metrics_endpoint: str = "/metrics"
    # Dedicated internal scrape listener; zero keeps the existing HTTP endpoint only.
    metrics_port: int = Field(default=0, ge=0, le=65535)
    # 跨进程指标中继周期（秒）：非 API 进程多久把本进程指标快照写进一次 Redis
    metrics_relay_interval_s: float = 15.0

    # ---- 链路追踪 ----
    # 默认关：dev/test 不埋点、不依赖 collector；生产置 true 且给 OTLP endpoint 才生效。
    otel_enabled: bool = False
    # service.name 覆盖；空则用 app_name（+ auth 进程后缀 -auth）
    otel_service_name: str = ""
    # OTLP/HTTP traces 端点，如 http://otel-collector:4318/v1/traces（指向外部 SigNoz 亦然）
    otel_exporter_otlp_endpoint: str = ""
    # 额外导出头（逗号分隔 k=v，如 SigNoz ingestion key）；空则不带
    otel_exporter_otlp_headers: str = ""
    otel_exporter_timeout_s: float = 2.0
    # 采样率（0~1）；低流量可置 1.0
    otel_sample_ratio: float = 0.1

    # ---- 存储后端 ----
    storage_backend: str = "local"  # local | s3
    s3_endpoint_url: str = ""  # 留空=云 S3 默认 endpoint；填了=MinIO 本地(容器内连接用)
    s3_public_endpoint_url: str = (
        ""  # 直传/下载预签名 URL 对浏览器暴露的公网地址(填该服务的公网 host)
    )
    s3_region: str = ""
    s3_bucket: str = "lkm"
    s3_access_key: SecretStr = SecretStr("")
    s3_secret_key: SecretStr = SecretStr("")
    s3_prefix: str = "files"  # 桶内 key 前缀
    # 寻址风格：S3/MinIO 常用 path-style，OSS/COS 多用 virtual-host。
    s3_addressing_style: Literal["path", "virtual", "auto"] = "path"
    s3_public_addressing_style: Literal["path", "virtual", "auto"] = "path"

    @model_validator(mode="after")
    def _huawei_push_configuration(self) -> "Settings":
        if self.huawei_push_enabled:
            if not all(
                (
                    self.huawei_push_project_id,
                    self.huawei_push_key_id,
                    self.huawei_push_sub_account,
                    reveal(self.huawei_push_private_key),
                    self.huawei_push_category,
                )
            ):
                raise ValueError(
                    "Huawei Push requires project/key/sub-account/private key/category"
                )
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import rsa

            key = serialization.load_pem_private_key(
                reveal(self.huawei_push_private_key).encode(), password=None
            )
            if not isinstance(key, rsa.RSAPrivateKey):
                raise ValueError("Huawei Push requires an RSA private key")
        return self

    @model_validator(mode="after")
    def _no_insecure_secrets_outside_dev(self) -> "Settings":
        """
        生产（非宽松环境）必须提供真实密钥，禁止用 change-me 占位或空串启动。
        宽松环境（dev/local/test/未设）放行，保证本地开发与测试套件不受影响。
        """
        env = (self.env or "").strip().lower()
        if env in _PERMISSIVE_ENVS:
            return self
        placeholders = [
            "change-me",
            "changeme",
            "your-",
            "placeholder",
        ]
        insecure: list[str] = []

        def _bad(v: str) -> bool:
            return not v or any(p in v.lower() for p in placeholders)

        for name, value in (
            ("totp_encryption_key", self.totp_encryption_key),
            ("verification_code_pepper", self.verification_code_pepper),
        ):
            v = reveal(value)
            if _bad(v):
                insecure.append(name)
            elif len(v) < 32:
                insecure.append(f"{name}(too short)")
        pepper = reveal(self.verification_code_pepper)
        if pepper and pepper == reveal(self.totp_encryption_key):
            insecure.append("verification_code_pepper==totp_encryption_key")

        if self.storage_backend == "s3":
            for name, value in (
                ("s3_access_key", self.s3_access_key),
                ("s3_secret_key", self.s3_secret_key),
            ):
                if _bad(reveal(value)):
                    insecure.append(name)
        # 双形态退役：auth 独立进程是唯一认证真值，生产必须配齐内部缝地址与令牌。
        if not self.auth_http_url or _bad(reveal(self.auth_http_token)):
            insecure.append(
                "auth_http_url/auth_http_token(required: auth is a separate service)"
            )
        # bot 服务令牌是可写存储面的唯一门禁：留空=关闭（合法），但只要启用就必须足够强，
        # 弱令牌等于把 ``/internal/files`` 变成公开上传口。
        bot_token = reveal(self.bot_internal_token)
        if bot_token and (len(bot_token) < 32 or _bad(bot_token)):
            insecure.append("bot_internal_token(too short or placeholder)")
        # LiveKit 签名密钥：启用通话即必须达到 HS256 推荐强度。
        livekit_secret = reveal(self.livekit_api_secret)
        if livekit_secret and (len(livekit_secret) < 32 or _bad(livekit_secret)):
            insecure.append("livekit_api_secret(too short or placeholder)")
        if self.livekit_url and not (self.livekit_api_key and livekit_secret):
            insecure.append(
                "livekit_api_key/livekit_api_secret(required with livekit_url)"
            )
        if self.prefect_enabled and (
            not self.prefect_api_url or not self.prefect_deployment
        ):
            insecure.append(
                "prefect_api_url/prefect_deployment(required while prefect_enabled=true)"
            )
        if self.clickhouse_enabled and not self.clickhouse_url:
            insecure.append("clickhouse_url(required while clickhouse_enabled=true)")
        # RSA 密钥由 readiness 和签发路径分别检查。

        if insecure:
            raise ValueError(
                "Insecure secrets in production (set LKM_ENV to a non-dev value but secrets "
                f"missing/placeholder): {', '.join(insecure)}"
            )
        return self

    @model_validator(mode="after")
    def _dev_code_sink_only_permissive(self) -> "Settings":
        """验证码铸造入口只允许在宽松环境开启，避免生产出现“可自助取码”的旁路。"""
        env = (self.env or "").strip().lower()
        if self.dev_code_sink and env not in _PERMISSIVE_ENVS:
            raise ValueError(
                "LKM_DEV_CODE_SINK is only allowed in dev/local/test environments"
            )
        return self

    @property
    def is_production(self) -> bool:
        """
        生产（非宽松环境）才允许 HttpOnly cookie 走 Secure。
        宽松环境（dev/local/test/未设）为 False，cookie 走 http 便于本地联调；
        生产（如 LKM_ENV=production）为 True，要求 https 传输 cookie。
        """
        return (self.env or "").strip().lower() not in _PERMISSIVE_ENVS

    @property
    def allowed_hosts_list(self) -> list[str]:
        """TrustedHost 白名单列表；留空视为 ``["*"]``（不校验，dev 与生产装配期断言兜底）。"""
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()] or ["*"]

    @property
    def cors_origins_list(self) -> list[str]:
        """CORS 来源白名单列表；留空 → dev 本地前端兜底（生产由装配期断言拦截）。"""
        parsed = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        return parsed or list(_DEV_CORS_ORIGINS)

    def assert_web_security_configured(self) -> None:
        """
        HTTP 服务进程装配期校验：生产必须显式给 Host 白名单。
        刻意**不**放进 ``_no_insecure_secrets_outside_dev``
        校验器：该器按进程执行，而 worker 进程 env 集不同（不承载 HTTP），强校验会误杀。
        """
        if not self.is_production:
            return
        if not self.allowed_hosts.strip():
            raise ValueError(
                "公网安全面未配置（生产必填）：LKM_ALLOWED_HOSTS；"
                "示例 LKM_ALLOWED_HOSTS=<你的域名>,www.<你的域名>,backend,auth,127.0.0.1"
            )
        self._assert_site_identity_configured()

    def _assert_site_identity_configured(self) -> None:
        """生产禁止站点身份停留在示例 / 本地段，并要求几项之间自洽。"""
        placeholders = [
            name
            for name, value in (
                ("LKM_RP_ID", self.rp_id),
                ("LKM_ORIGIN", self.origin),
                ("LKM_GITHUB_REDIRECT_URI", self.github_redirect_uri),
                ("LKM_FRONTEND_CALLBACK", self.frontend_callback),
            )
            if _is_placeholder_site(value)
        ]
        # 存储对外地址与 LiveKit 公网地址可留空（未启用对应能力），只在给了值时查。
        for name, value in (
            ("LKM_S3_PUBLIC_ENDPOINT_URL", self.s3_public_endpoint_url),
            ("LKM_LIVEKIT_PUBLIC_URL", self.livekit_public_url),
        ):
            if value.strip() and _is_placeholder_site(value):
                placeholders.append(name)
        if placeholders:
            raise ValueError(
                "站点身份仍是占位（生产必填真实域名）："
                f"{', '.join(placeholders)}。"
                "占位不会阻止启动，但会让 Passkey / OAuth / 回跳 / 预签名 URL 在用户侧静默失败。"
            )

        origin_host = _site_host(self.origin)
        rp_id = self.rp_id.strip().lower()
        if (
            origin_host
            and rp_id
            and not (origin_host == rp_id or origin_host.endswith("." + rp_id))
        ):
            raise ValueError(
                "LKM_RP_ID 必须是 LKM_ORIGIN 主机名的可注册域后缀，否则 WebAuthn 会拒绝"
                f"所有 Passkey 注册/登录：RP_ID={rp_id!r} origin_host={origin_host!r}"
            )
        for name, value in (
            ("LKM_GITHUB_REDIRECT_URI", self.github_redirect_uri),
            ("LKM_FRONTEND_CALLBACK", self.frontend_callback),
        ):
            host = _site_host(value)
            if origin_host and host and host != origin_host:
                raise ValueError(
                    f"{name} 的 host 与 LKM_ORIGIN 不一致（换域名漏改）："
                    f"{name}_host={host!r} origin_host={origin_host!r}"
                )
        s3_host = _site_host(self.s3_public_endpoint_url)
        if origin_host and s3_host and s3_host != origin_host:
            raise ValueError(
                "LKM_S3_PUBLIC_ENDPOINT_URL 的 host 必须等于浏览器访问的 host"
                f"（即 LKM_ORIGIN），否则预签名 URL 报 403 SignatureDoesNotMatch："
                f"s3_host={s3_host!r} origin_host={origin_host!r}"
            )
        # 公网身份必须是 https/wss：明文会让 Secure cookie 与 WebAuthn 整体失效。
        for name, value, schemes in (
            ("LKM_ORIGIN", self.origin, ("https",)),
            ("LKM_GITHUB_REDIRECT_URI", self.github_redirect_uri, ("https",)),
            ("LKM_FRONTEND_CALLBACK", self.frontend_callback, ("https",)),
            ("LKM_S3_PUBLIC_ENDPOINT_URL", self.s3_public_endpoint_url, ("https",)),
            ("LKM_LIVEKIT_PUBLIC_URL", self.livekit_public_url, ("wss",)),
        ):
            raw = value.strip()
            if not raw:
                continue
            scheme = raw.split("://", 1)[0].lower() if "://" in raw else ""
            if scheme not in schemes:
                raise ValueError(
                    f"{name} 在生产必须是 {'/'.join(schemes)}：当前 {raw!r}"
                )

    @property
    def message_bus_enabled(self) -> bool:
        """
        消息总线是否启用（所选 broker URL 非空）。
        发布 fail-open、outbox 入队 gate、relay 空转判定统一引用此属性。
        """
        return (
            bool(reveal(self.rabbitmq_url))
            if self.message_bus == "rabbitmq"
            else bool(self.pulsar_url)
        )

    @property
    def database_url(self) -> str:
        # 密码使用 URL 百分号编码。
        password = urllib.parse.quote(reveal(self.db_password), safe="")
        return (
            f"postgresql+asyncpg://{self.db_user}:{password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def auth_database_url(self) -> str:
        """AUTH 独立库的 PostgreSQL(asyncpg) 连接 URL。"""
        password = urllib.parse.quote(reveal(self.auth_db_password), safe="")
        return (
            f"postgresql+asyncpg://{self.auth_db_user}:{password}"
            f"@{self.auth_db_host}:{self.auth_db_port}/{self.auth_db_name}"
        )


settings = Settings()


def is_test_env() -> bool:
    """
    是否处于测试运行：``LKM_ENV=test`` 或 pytest 注入的 ``PYTEST_RUNNING``。
    集中一处，避免各模块各自 ``os.environ.get(...)`` 拼同一判据。
    """
    return settings.env == "test" or bool(os.environ.get("PYTEST_RUNNING"))


def env_value(name: str, default: str | None = None) -> str | None:
    """读取**动态命名**的环境变量（插件配置等无法预先枚举进 Settings 的键）。
    静态配置仍必须加 ``Settings`` 字段；插件键的合法性由 ``registry.plugin_config``
    对照 manifest 的 ``config`` 声明校验。
    """
    return os.environ.get(name, default)
