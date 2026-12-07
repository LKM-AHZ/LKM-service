"""认证服务 —— 注册、密码登录、升级、刷新令牌。"""

import datetime
import hashlib
import logging
import secrets
import uuid
from typing import Any, Protocol, runtime_checkable

from auth import events, session_meta
from auth.account_state import clear_expired_lock, lock_is_active
from auth.admission import (
    admission_is_active,
    admission_status_of,
    assert_admission_allowed,
)
from auth.channels import CHANNELS, channel_for
from auth.errors import AuthErr
from auth.limits import CODE_MAX_PER_WINDOW, CODE_WINDOW_SECONDS
from auth.models import (
    MagicLink,
    PendingRegistration,
    Profile,
    RefreshToken,
    User,
)
from auth.providers.base import EmailProvider
from auth.repository import (
    AuditLogRepository,
    MagicLinkRepository,
    PendingRegistrationRepository,
    ProfileRepository,
    RefreshTokenRepository,
    TOTPRepository,
    UserRepository,
    is_integrity_error,
    is_operational_error,
)
from auth.schemas import (
    UserLoginPassword,
    UserRegLocal,
)
from auth.security import (
    create_access_token,
    create_temp_token,
    dummy_verify,
    hashpwd,
    verifypwd,
)
from auth.service_verify import (
    check_code_rate_limit,
    consume_email_code,
    consume_phone_code,
)
from core import bloom, jobs
from core.config import settings
from core.db.base import expires_at, now_iso
from core.db.repo import consume_once, get_or_raise, isolated_update
from core.db.repository import DbSession
from core.err import BizError, CommonErr
from core.rbac_roles import session_roles_claim
from core.throttle import check_password_login_rate_limit

logger = logging.getLogger(__name__)

_FAIL_LOCK_THRESHOLD = settings.login_fail_lock_threshold
_FAIL_LOCK_MINUTES = settings.login_fail_lock_minutes


@runtime_checkable
class BackgroundTasksLike(Protocol):
    def add_task(self, func: Any, /, *args: Any, **kwargs: Any) -> None: ...


def _normalize_username(username: str) -> str:
    """规范化用户名：仅去除首尾空白，大小写原样保留（大小写绝对敏感）。"""
    return username.strip()


def _normalize_email(email: str) -> str:
    """规范化邮箱：仅去除首尾空白，大小写原样保留（大小写绝对敏感）。"""
    return email.strip()


def generate_refresh_token() -> str:
    """返回一个加密安全的随机十六进制字符串（64 个字符）。"""
    return secrets.token_hex(32)


def hash_refresh_token(raw: str) -> str:
    """对原始刷新令牌进行 SHA-256 哈希。"""
    return hashlib.sha256(raw.encode()).hexdigest()


def valid_refresh_token(raw: str) -> bool:
    """Bound untrusted refresh input before hashing or querying it."""
    return 0 < len(raw) <= 128


async def store_refresh_token(
    db: DbSession,
    user_id: uuid.UUID,
    raw: str,
    mfa_verified: bool = False,
    mfa_at: datetime.datetime | None = None,
    active_roles: tuple[str, ...] | None = None,
    session_expires_at: datetime.datetime | None = None,
    client_id: str | None = None,
    scopes: list[str] | None = None,
    *,
    context: session_meta.SessionContext | None = None,
    trusted: bool = False,
) -> datetime.datetime:
    """持久化哈希后的刷新令牌并返回其过期时间（timezone-aware datetime）。

    ``context`` 缺省取请求中间件捕获的客户端信息；刷新轮换显式传入继承后的上下文。
    所有字段都可为空——没有信息就留 NULL，不编造设备/IP。
    """
    days = settings.refresh_token_expire_days
    expires_str = session_expires_at or expires_at(days=days)
    ctx = context if context is not None else session_meta.current()
    await RefreshTokenRepository(db).create(
        user_id=user_id,
        token_hash=hash_refresh_token(raw),
        mfa_verified=mfa_verified,
        mfa_at=mfa_at,
        active_roles=list(active_roles) if active_roles is not None else None,
        client_id=client_id,
        scopes=scopes,
        device_id=ctx.device_id if ctx else None,
        device_name=ctx.device_name if ctx else None,
        platform=ctx.platform if ctx else 0,
        ip_address=ctx.ip_address if ctx else None,
        user_agent=ctx.user_agent if ctx else None,
        location=ctx.location if ctx else None,
        label=ctx.label if ctx else None,
        trusted=trusted,
        parent_id=ctx.parent_id if ctx else None,
        last_used_at=now_iso(),
        expires_at=expires_str,
    )
    return expires_str


async def issue_session_tokens(
    db: DbSession,
    user: User,
    *,
    trust_device: bool = False,
    mfa_verified: bool = False,
    mfa_at: datetime.datetime | None = None,
    active_roles: tuple[str, ...] | None = None,
    session_expires_at: datetime.datetime | None = None,
    client_id: str | None = None,
    scopes: list[str] | None = None,
    context: session_meta.SessionContext | None = None,
) -> tuple[str, str]:
    """发放访问令牌 + 刷新令牌，返回 (access_token, raw_refresh)。

    mfa_verified=True 时把 step-up 2FA 标记（含信任时刻 mfa_at，默认 now）编入 access token，
    并同步写入刷新记录，供 1 小时信任窗口与刷新轮换继承使用。

    这是**所有会话令牌签发**的唯一汇合点（登录、注册、2FA 完成、step-up、refresh），
    因此锁定与准入门禁也放在这里：任何入口漏检都不会给被锁/待审账号发 token。
    """
    await _check_account_locked(user)
    assert_admission_allowed(user)
    if "profile" not in user.__dict__:
        await db.refresh(user, attribute_names=["profile"])
    profile = user.profile
    role = profile.role if profile else "member"
    if active_roles is not None:
        from auth.repository import UserRoleRepository
        from core.rbac_roles import activated_roles

        try:
            active_roles = activated_roles(
                str(user.account_level),
                role,
                await UserRoleRepository(db).list_roles(user.id),
                active_roles,
            )
        except ValueError as exc:
            raise BizError(AuthErr.TOKEN_INVALID, "Session roles invalid") from exc
    verified_at = mfa_at if mfa_at is not None else datetime.datetime.now(datetime.UTC)
    raw_refresh = generate_refresh_token()
    access_token = create_access_token(
        user_id=user.id,
        account_level=user.account_level,
        role=role,
        trust_device=trust_device,
        token_version=user.token_version,
        mfa_verified=mfa_verified,
        mfa_at=int(verified_at.timestamp()) if mfa_verified else None,
        active_roles=active_roles,
        session_expires_at=int(session_expires_at.timestamp())
        if session_expires_at is not None
        else None,
        refresh_token_hash=hash_refresh_token(raw_refresh),
        oauth_client_id=client_id,
        oauth_scopes=scopes,
    )
    await store_refresh_token(
        db,
        user.id,
        raw_refresh,
        mfa_verified=mfa_verified,
        mfa_at=verified_at if mfa_verified else None,
        active_roles=active_roles,
        session_expires_at=session_expires_at,
        client_id=client_id,
        scopes=scopes,
        context=context,
        trusted=trust_device,
    )
    return access_token, raw_refresh


async def _create_auth_response(
    db: DbSession, user: User, requires_2fa: bool = False
) -> dict[str, Any]:
    """构建作为登录 / 注册响应返回的字典。

    锁定与准入门禁先于 ``requires_2fa`` 分支：被锁/待审/被拒账号连临时 token 也不该拿到。
    注册场景请走 :func:`build_registration_response`（pending 账号返回待审信封而非报错）。
    """
    await _check_account_locked(user)
    assert_admission_allowed(user)
    if requires_2fa:
        temp_token = create_temp_token(user.id)
        return {
            "access_token": None,
            "refresh_token": None,
            "user_id": user.id,
            "account_level": user.account_level,
            "requires_2fa": True,
            "temp_token": temp_token,
        }

    access_token, raw_refresh = await issue_session_tokens(db, user)
    return {
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "user_id": user.id,
        "account_level": user.account_level,
        "requires_2fa": False,
        "temp_token": None,
    }


async def build_registration_response(db: DbSession, user: User) -> dict[str, Any]:
    """注册完成响应：apply 模式下 pending 账号不发令牌，返回待审信封。

    只给**新建账号**的注册路径用；已有账号的自动登录仍走 ``_create_auth_response``
    （pending/rejected 会以 ADMISSION_* 明确拒绝）。
    """
    if not admission_is_active(user):
        return {
            "access_token": None,
            "refresh_token": None,
            "user_id": user.id,
            "account_level": str(user.account_level),
            "requires_2fa": False,
            "temp_token": None,
            "admission_status": admission_status_of(user),
        }
    return await _create_auth_response(db, user)


async def _check_account_locked(user: User) -> None:
    """登录门禁：生效中的锁（含永久锁）一律以 INVALID_CREDENTIALS 拒，防账号枚举。

    过期临时锁自动解除（字段就地改，落库由调用方事务负责）；永久锁
    （``locked_until=NULL``）不再被当成“未锁定”。判据统一在 ``auth.account_state``。
    """
    if not user.is_locked:
        return
    if lock_is_active(user):
        # 执行虚拟哈希以保持时序一致
        await dummy_verify()
        raise BizError(AuthErr.INVALID_CREDENTIALS)
    clear_expired_lock(user)


async def _record_failed_attempt(db: DbSession, user: User) -> bool:
    """通过子事务（保存点）递增登录失败计数器，达到阈值时原子锁定。

    自增与锁定判定合并为单条 UPDATE：同一语句内所有列引用都取旧行值，
    由数据库对该行加锁，避免此前「自增后 refresh 再比较」在并发下读到
    自己事务快照、漏锁或延迟触达阈值的竞态。返回是否本次触达锁定阈值。
    """
    await isolated_update(
        db,
        UserRepository(db).failed_login_stmt(
            user.id,
            threshold=_FAIL_LOCK_THRESHOLD,
            lock_minutes=_FAIL_LOCK_MINUTES,
        ),
    )
    await db.refresh(user)

    return user.failed_login_attempts >= _FAIL_LOCK_THRESHOLD


async def ensure_unique_username(db: DbSession, base: str) -> str:
    """在 base 上追加数字后缀直到用户名唯一。"""
    username = base
    suffix = 1
    while await UserRepository(db).username_exists(username):
        username = f"{base}{suffix}"
        suffix += 1
    return username


async def create_user_with_profile(db: DbSession, **fields: Any) -> User:
    """创建用户 + 默认 Profile；唯一性冲突统一转 ALREADY_REGISTERED。

    ``apply_reason`` 只在 apply 模式下写入 ``users.apply_reason``（随注册申请一起展示），
    open 模式不落该字段，避免普通注册留下无意义的“申请理由”。
    """
    apply_reason = str(fields.pop("apply_reason", None) or "").strip()[:500]
    user = User(**fields)
    # apply 模式：所有自注册账号（密码/验证码/OAuth）先落 pending，管理员通过后才可登录。
    if settings.admission_mode == "apply":
        user.admission_status = "pending"
        user.applied_at = now_iso()
        if apply_reason:
            user.apply_reason = apply_reason
    db.add(user)
    try:
        await UserRepository(db).flush()
    except Exception as exc:
        handle_duplicate_user_error(exc)
    db.add(Profile(user_id=user.id, role="member"))
    await ProfileRepository(db).flush()
    await bloom.add(str(user.id))
    return user


async def register_local(db: DbSession, info: UserRegLocal) -> dict[str, Any]:
    """创建一个 ``local`` 账户，若已存在且密码正确则自动登录。"""
    username = _normalize_username(info.username)
    existing = await UserRepository(db).get_by_username_with_profile(username)
    if existing:
        await _login_or_error(db, existing, info.password)
        return await _create_auth_response(db, existing)

    user = await create_user_with_profile(
        db,
        username=username,
        hashed_password=await hashpwd(info.password),
        account_level="local",
        apply_reason=info.apply_reason,
    )

    return await build_registration_response(db, user)


def handle_duplicate_user_error(exc: Exception) -> None:
    """如果是唯一性违规，将 IntegrityError 重新抛出为 ALREADY_REGISTERED。"""
    if is_integrity_error(exc):
        raise BizError(AuthErr.ALREADY_REGISTERED, "Account already exists") from exc
    raise


async def _login_or_error(
    db: DbSession,
    user: User,
    password_to_check: str,
    *,
    email: str | None = None,
    phone: str | None = None,
) -> User:
    """已有账号时核对密码；正确则补全联系方式并升级为 ``normal``，供各注册入口复用。

    密码缺失或不匹配时报 ``ALREADY_REGISTERED``，避免泄露已有账号信息。
    该路径等于一次密码登录，故同样要过锁定门禁并计入失败计数：否则被锁（=封禁）账号
    仍能经注册入口换 token，且可在此无限试密码而不触发 5 次锁定。
    """
    await _check_account_locked(user)
    if not user.hashed_password or not await verifypwd(
        password_to_check, user.hashed_password
    ):
        locked = await _record_failed_attempt(db, user)
        if locked:
            await log_audit(db, user.id, "account_locked", "5 failed login attempts")
            await events.notify_user_banned(user.id)
        raise BizError(
            AuthErr.ALREADY_REGISTERED, "Account exists but password is incorrect"
        )
    if email and not user.email:
        user.email = email
    if phone and not user.phone:
        user.phone = phone
    await upgrade_to_normal(db, user)
    await UserRepository(db).flush()
    return user


async def register_by_verify(
    db: DbSession, field: str, value: str, *, apply_reason: str | None = None
) -> dict[str, Any]:
    """通过邮箱或手机验证创建一个*无密码*的普通用户，若已存在则自动登录。"""
    channel = CHANNELS.get(field)
    if channel is None:
        raise BizError(CommonErr.INVALID_INPUT, "field must be 'email' or 'phone'")

    normalized_value = channel.normalize(value)
    existing = await channel.find_user(db, normalized_value)
    if existing:
        await _check_account_locked(existing)
        await upgrade_to_normal(db, existing)
        await UserRepository(db).flush()
        await log_audit(db, existing.id, "register_code", f"auto-login via {field}")
        return await _create_auth_response(db, existing)

    username = await ensure_unique_username(db, channel.username_from(value))
    user = await create_user_with_profile(
        db,
        username=username,
        hashed_password="",
        account_level="normal",
        apply_reason=apply_reason,
        **{field: normalized_value},
    )

    await log_audit(db, user.id, "register_code", f"registered via {field}")
    return await build_registration_response(db, user)


async def store_pending_normal_registration(
    db: DbSession,
    username: str,
    password: str,
    email: str | None,
    phone: str | None,
    apply_reason: str | None = None,
) -> str:
    txn_id = secrets.token_hex(32)
    expiry = expires_at(minutes=15)

    await PendingRegistrationRepository(db).create(
        txn_id=txn_id,
        username=_normalize_username(username),
        hashed_password=await hashpwd(password),
        email=_normalize_email(email) if email else None,
        phone=phone,
        apply_reason=(apply_reason or "").strip()[:500] or None,
        consumed=False,
        expires_at=expiry,
    )
    return txn_id


async def consume_pending_normal_registration(
    db: DbSession,
    txn_id: str,
    email_code: str | None = None,
    phone_code: str | None = None,
) -> dict[str, Any]:
    pending = await get_or_raise(
        db,
        PendingRegistration,
        AuthErr.TOKEN_INVALID,
        PendingRegistration.txn_id == txn_id,
        detail="Invalid registration transaction",
    )
    if pending.consumed:
        raise BizError(AuthErr.TOKEN_INVALID, "Registration already completed")
    if pending.expires_at <= now_iso():
        raise BizError(AuthErr.TOKEN_EXPIRED, "Registration expired")

    sp = await db.begin_nested()
    try:
        if pending.email:
            assert email_code is not None
            await consume_email_code(db, str(pending.email), email_code, "register")
        if pending.phone:
            assert phone_code is not None
            await consume_phone_code(db, str(pending.phone), phone_code, "register")
        await sp.commit()
    except Exception as exc:
        if is_integrity_error(exc) or is_operational_error(exc):
            await sp.rollback()
        raise

    await PendingRegistrationRepository(db).update(pending, consumed=True)

    # 检查重复 —— 如果已存在且密码正确则自动登录
    existing = await UserRepository(db).find_by_identity(
        username=str(pending.username),
        email=str(pending.email) if pending.email else None,
        phone=str(pending.phone) if pending.phone else None,
    )
    if existing:
        hashed: str = existing.hashed_password
        pending_hashed: str = pending.hashed_password
        if not hashed or not await verifypwd(pending_hashed, hashed):
            raise BizError(
                AuthErr.ALREADY_REGISTERED, "Account exists but password is incorrect"
            )
        # 将联系方式绑定到已有账户
        if pending.email and not existing.email:
            existing.email = pending.email
        if pending.phone and not existing.phone:
            existing.phone = pending.phone
        await upgrade_to_normal(db, existing)
        await UserRepository(db).flush()
        await log_audit(
            db, existing.id, "register_normal", "auto-login via registration"
        )
        return await _create_auth_response(db, existing)

    user = await create_user_with_profile(
        db,
        username=str(pending.username),
        email=str(pending.email) if pending.email else None,
        phone=str(pending.phone) if pending.phone else None,
        hashed_password=str(pending.hashed_password),
        account_level="normal",
        apply_reason=pending.apply_reason,
    )

    await log_audit(db, user.id, "register_normal", "password registration complete")
    return await build_registration_response(db, user)


async def _check_admin_totp_required(
    db: DbSession, user: User
) -> dict[str, Any] | None:
    """如果用户是管理员但尚未设置 TOTP，返回 setup 响应；否则返回 None。"""
    if str(user.account_level) != "admin":
        return None
    totp = await TOTPRepository(db).get_by_user(user.id)
    if totp and totp.enabled:
        return None
    setup_token = create_temp_token(user.id, purpose="setup")
    return {
        "access_token": None,
        "refresh_token": None,
        "user_id": user.id,
        "account_level": str(user.account_level),
        "requires_2fa": True,
        "setup_required": True,
        "temp_token": setup_token,
    }


async def finalize_auth_response(db: DbSession, user: User) -> dict[str, Any]:
    """检查账号锁定、准入状态、管理员 TOTP 和 2FA 要求，返回认证响应。

    所有发令牌入口（密码 / 验证码 / 注册自动登录 / OAuth / passkey / magic link）都汇到
    这里，故锁定与准入门禁放在最前：新增入口即使忘了自查，也不会给被锁/待审账号签发
    token（passkey 曾漏掉锁定检查）。登录路径已先行检查过，这里对 active 用户是幂等的。
    """
    await _check_account_locked(user)
    assert_admission_allowed(user)
    admin_setup = await _check_admin_totp_required(db, user)
    if admin_setup is not None:
        return admin_setup

    # 产品策略：普通登录免 2FA，仅敏感操作补验（不等同 GitHub 的重新登录策略）。
    # 仅"首次强制设置"由上面
    # _check_admin_totp_required 处理；已启用 TOTP 的普通登录直接发会话令牌，
    # 危险操作时再由 admin 后台 step-up 校验（见 require_admin_2fa）。
    return await _create_auth_response(db, user, requires_2fa=False)


async def login_password(
    db: DbSession, info: UserLoginPassword, ip_address: str = ""
) -> dict[str, Any]:
    """通过用户名、邮箱或手机号 + 密码进行认证。"""
    if ip_address:
        await check_password_login_rate_limit(ip_address)

    account = info.account.strip()
    user = await UserRepository(db).find_by_identity(
        username=account, email=account, phone=account
    )

    if not user:
        # 防御用户枚举：执行一个相同成本的虚拟哈希，
        await dummy_verify()
        raise BizError(AuthErr.INVALID_CREDENTIALS)

    was_locked_at_login = bool(user.is_locked)

    await _check_account_locked(user)

    try:
        ok = await verifypwd(info.password, str(user.hashed_password))
    except Exception:
        logger.exception(
            "verifypwd raised exception for user_id=%s (possible corrupted hash)",
            user.id,
        )
        ok = False
    if not ok:
        locked = await _record_failed_attempt(db, user)
        if locked:
            await log_audit(db, user.id, "account_locked", "5 failed login attempts")
            await events.notify_user_banned(user.id)
        await events.notify_audit_login_fail(user.id, "password_mismatch", ip_address)
        raise BizError(AuthErr.INVALID_CREDENTIALS)

    # 准入在验密成功后判：pending/rejected 给出明确原因，且不在验密前泄露账号状态。
    assert_admission_allowed(user)

    await isolated_update(db, UserRepository(db).reset_login_failures_stmt(user.id))
    await db.refresh(user)

    if was_locked_at_login:
        await events.notify_user_updated(user.id)

    await log_audit(db, user.id, "login_password", "success")

    return await finalize_auth_response(db, user)


async def verify_credentials(
    db: DbSession, account: str, password: str, ip_address: str = ""
) -> User:
    """校验「账号 + 密码」但不签发任何会话语义，供内部调用方代为登录。

    使用方是 LKM-bot 面板：它把登录表单的账号密码转给 AUTH 校验，成功后由**自己**建面板
    会话。因此本函数不发访问/刷新令牌，也不改 ``last_login_at`` 之外的会话状态。

    失败记账与 ``login_password`` 完全共用（``_record_failed_attempt`` 计数、锁定、
    审计与封禁事件），否则这条内部缝会变成绕过锁定策略的撞库通道。

    Args:
        db: 认证库会话。
        account: 用户名、邮箱或手机号。
        password: 明文密码（由调用方经内网传输）。
        ip_address: 真实客户端 IP，用于登录失败审计。

    Returns:
        校验通过的用户 ORM 对象（含 ``account_level``）。

    Raises:
        BizError: 凭据错误、账号锁定或准入未通过。
    """
    normalized = account.strip()
    user = await UserRepository(db).find_by_identity(
        username=normalized, email=normalized, phone=normalized
    )
    if not user:
        # 与 login_password 同款：等成本虚拟哈希，避免用响应时间枚举账号是否存在
        await dummy_verify()
        raise BizError(AuthErr.INVALID_CREDENTIALS)

    await _check_account_locked(user)

    try:
        ok = await verifypwd(password, str(user.hashed_password))
    except Exception:
        logger.exception(
            "verifypwd raised exception for user_id=%s (possible corrupted hash)",
            user.id,
        )
        ok = False
    if not ok:
        locked = await _record_failed_attempt(db, user)
        if locked:
            await log_audit(db, user.id, "account_locked", "5 failed login attempts")
            await events.notify_user_banned(user.id)
        await events.notify_audit_login_fail(user.id, "password_mismatch", ip_address)
        raise BizError(AuthErr.INVALID_CREDENTIALS)

    # 准入在验密成功后判：pending/rejected 给出明确原因，且不在验密前泄露账号状态
    assert_admission_allowed(user)

    await isolated_update(db, UserRepository(db).reset_login_failures_stmt(user.id))
    await db.refresh(user)
    await log_audit(db, user.id, "login_password_delegated", "success")
    return user


async def login_code(db: DbSession, contact: str, code: str) -> dict[str, Any]:
    """使用有时效性的验证码进行认证。"""
    channel = channel_for(contact)
    await channel.consume_code(db, contact, code, "login")
    user = await channel.find_user(db, channel.normalize(contact))
    if user is None:
        raise BizError(AuthErr.USER_NOT_FOUND)

    if user.account_level == "local":
        raise BizError(AuthErr.ACCOUNT_LEVEL_INSUFFICIENT)

    # 与 login_password 同款：先采样**入库持久态**的 is_locked，再让 _check_account_locked
    # 把过期锁自动解除（它会把 ORM 值改成 False）。采样晚了就漏掉 True→False 翻转，
    # user:snap.banned 会保持陈旧的「已封禁」。
    was_locked = bool(user.is_locked)
    if user.is_locked:
        await _check_account_locked(user)

    if was_locked:
        # 走到这里说明上面的过期锁已被自动解除（仍锁定会直接抛），发失效让快照跟上
        await events.notify_user_updated(user.id)

    # 验证码已消费（凭证通过）后再判准入，理由同 login_password。
    assert_admission_allowed(user)

    # 没有 TOTP 的管理员 —— 与密码登录相同的设置流程
    return await finalize_auth_response(db, user)


async def request_magic_link(
    db: DbSession,
    email: str,
    email_provider: EmailProvider,
    purpose: str = "login",
    frontend_url: str = "",
    background_tasks: BackgroundTasksLike | None = None,
) -> None:
    """仅在用户存在时为*邮箱*生成一个魔法链接。

    速率限制为每（邮箱, 用途）对每小时 5 次请求。
    原始令牌为 64 个十六进制字符；仅存储其 SHA-256 哈希值。

    对于不存在的用户，响应和时序无法区分
    —— 不会创建或发送链接，但仍会消耗速率限制配额。
    """
    rate_limit_key = f"magiclink:{_normalize_email(email)}:{purpose}"
    await check_code_rate_limit(
        rate_limit_key,
        max_count=CODE_MAX_PER_WINDOW,
        window=CODE_WINDOW_SECONDS,
    )

    user = await UserRepository(db).get_by_email(email)
    if not user or user.account_level == "local":
        # 无操作：不创建也不发送，但速率限制在上方已被消耗
        return

    raw_token = secrets.token_hex(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()

    expiry = expires_at(minutes=15)

    await MagicLinkRepository(db).create(
        email=email,
        token_hash=token_hash,
        purpose=purpose,
        expires_at=expiry,
    )

    base_url = frontend_url or settings.api_prefix
    link = f"{base_url}/auth/login/magic-link/verify?token={raw_token}"

    await jobs.send_magic_link(email, link)


async def verify_magic_link(
    db: DbSession,
    token: str,
    purpose: str = "login",
) -> dict[str, Any]:
    """
    验证魔法链接令牌并返回认证响应。
    可能抛出的异常：
        BizError(TOKEN_INVALID)  – 令牌未找到、用途不匹配或已被使用
        BizError(TOKEN_EXPIRED)  – 令牌已过期
        BizError(USER_NOT_FOUND) – 不存在与该链接邮箱关联的用户
        BizError(ACCOUNT_LEVEL_INSUFFICIENT) – 用户为 ``local`` 级别
        BizError(TOTP_SETUP_REQUIRED) – 管理员用户未启用 TOTP
    """
    token_hash = hashlib.sha256(token.encode()).hexdigest()

    now = now_iso()

    if not await consume_once(
        db,
        MagicLink,
        {"used": True},
        *MagicLinkRepository(db).consume_conditions(token_hash, purpose, now),
    ):
        # 令牌可能已过期或不存在 —— 检查具体是哪一种情况
        link_record = await MagicLinkRepository(db).get_by_hash(token_hash)
        if not link_record:
            raise BizError(AuthErr.TOKEN_INVALID)
        if link_record.purpose != purpose:
            raise BizError(AuthErr.TOKEN_INVALID)
        if link_record.used:
            raise BizError(AuthErr.TOKEN_INVALID)
        # 必然是已过期
        raise BizError(AuthErr.TOKEN_EXPIRED)

    # 原子更新后重新获取
    link_record = await get_or_raise(
        db,
        MagicLink,
        AuthErr.TOKEN_INVALID,
        MagicLink.token_hash == token_hash,
    )

    user = await UserRepository(db).get_by_email_or_raise(
        link_record.email, AuthErr.USER_NOT_FOUND
    )

    if user.account_level == "local":
        raise BizError(AuthErr.ACCOUNT_LEVEL_INSUFFICIENT)

    # reset 用途只做令牌校验：密码恢复流程随后自行重置口令并解除失败锁，不应在这里
    # 发会话令牌（被失败次数锁定的账号必须能走恢复；真正的登录发令牌由
    # ``_create_auth_response`` 的锁定门禁拦截）。
    if purpose == "reset":
        return {"user_id": user.id, "account_level": user.account_level}

    # 与 login_password 相同：登录不再每次强制 2FA，直接发会话令牌。
    return await finalize_auth_response(db, user)


async def upgrade_to_normal(db: DbSession, user: User) -> None:
    """将 ``local`` 用户升级为 ``normal``。对于已是 normal 或 admin 的用户无操作。"""
    if user.account_level == "local":
        user.account_level = "normal"
        await UserRepository(db).flush()
        await log_audit(db, user.id, "level_change", "local -> normal")
        # 快照 account_level 依赖 User.account_level：升级属身份升迁 → 失效 user:snap。
        await events.notify_user_updated(user.id)


async def refresh_access_token(db: DbSession, raw_refresh: str) -> dict[str, Any]:
    if not valid_refresh_token(raw_refresh):
        raise BizError(AuthErr.TOKEN_INVALID)
    tok_hash = hash_refresh_token(raw_refresh)
    now = now_iso()

    # 原子撤销：仅在令牌存在、尚未被撤销且属于 web 端点时才撤销。
    # kind == "web" 过滤：堵住 admin-kind token 被 web 端点轮换的跨会话互用。
    if not await consume_once(
        db,
        RefreshToken,
        {"revoked_at": now},
        *RefreshTokenRepository(db).consume_conditions(tok_hash),
    ):
        # 令牌已被使用、不存在或已被撤销
        raise BizError(AuthErr.TOKEN_INVALID)

    # 现在获取记录以得到 user_id 和 mfa_verified
    stored = await get_or_raise(
        db,
        RefreshToken,
        AuthErr.TOKEN_INVALID,
        RefreshToken.token_hash == tok_hash,
    )

    # 过期检查
    if stored.expires_at <= now:
        raise BizError(AuthErr.TOKEN_EXPIRED)

    # 发放新令牌
    user = await UserRepository(db).get_with_profile_or_raise(
        stored.user_id, AuthErr.USER_NOT_FOUND
    )
    if lock_is_active(user):
        raise BizError(AuthErr.ACCOUNT_LOCKED)
    # 准入已非 active（如审核后被置 rejected）：旧 refresh 会话一律拒，
    # 与 decide_admission 的 token_version+revoke 形成双保险。
    if not admission_is_active(user):
        raise BizError(AuthErr.ACCOUNT_LOCKED)

    try:
        selected_roles = session_roles_claim(stored.active_roles)
    except ValueError as exc:
        raise BizError(AuthErr.TOKEN_INVALID, "Session roles invalid") from exc
    # 刷新请求本身通常不带 X-Device-Id：设备身份/标签/父会话从旧行继承，IP/UA 用本次
    # 请求的（用户可能换了网络）；没有值就保留 NULL。
    inherited = session_meta.SessionContext(
        device_id=getattr(stored, "device_id", None),
        device_name=getattr(stored, "device_name", None),
        platform=int(getattr(stored, "platform", 0) or 0),
        ip_address=getattr(stored, "ip_address", None),
        user_agent=getattr(stored, "user_agent", None),
        location=getattr(stored, "location", None),
        label=getattr(stored, "label", None),
        parent_id=getattr(stored, "parent_id", None),
    )
    current_ctx = session_meta.current()
    context = current_ctx.merged_with(inherited) if current_ctx else inherited
    access_token, raw_new = await issue_session_tokens(
        db,
        user,
        mfa_verified=bool(stored.mfa_verified and stored.mfa_at),
        mfa_at=stored.mfa_at,
        active_roles=selected_roles,
        session_expires_at=stored.expires_at,
        client_id=stored.client_id,
        scopes=list(stored.scopes) if stored.scopes else None,
        # 刷新轮换继承「信任此设备」：否则一次刷新就把设备从可信列表中洗掉。
        trust_device=bool(getattr(stored, "trusted", False)),
        context=context,
    )
    return {"access_token": access_token, "refresh_token": raw_new}


async def revoke_all_refresh_tokens(db: DbSession, user_id: uuid.UUID) -> None:
    """撤销指定用户所有未撤销的刷新令牌，并使其所有访问令牌失效。"""
    await RefreshTokenRepository(db).revoke_all_for_user(user_id, now_iso())
    # 递增 token_version 以使所有现有访问令牌失效
    await UserRepository(db).bump_token_version(user_id)
    await UserRepository(db).flush()


async def log_audit(
    db: DbSession,
    user_id: uuid.UUID | None,
    action: str,
    detail: str | None = None,
    ip_address: str | None = None,
) -> None:
    """创建一条审计日志记录。"""
    await AuditLogRepository(db).create(
        user_id=user_id,
        action=action,
        detail=detail,
        ip_address=ip_address,
    )
