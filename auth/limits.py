"""认证域限流参数集中定义。

各处调用 `check_code_rate_limit` / `check_password_login_rate_limit` 时不再散落
魔法数字，统一引用这些命名常量，避免同名语义漂移（比如把 admin 恢复的 3/600 写错
成常规验证码的 5/3600）。数值来自 ``Settings``（``LKM_RATE_LIMIT_*``），改动一处全站生效。

bucket 语义：
  CODE_*_MAX/WINDOW       —— 验证码发放 / 核验（默认 5 次 / 1 小时）
  REFRESH_*               —— 刷新令牌（按 IP）30 次 / 1 分钟
  GLOBAL_VERIFY_*         —— 跨渠道全局防御（magic-link/2FA 核验）10 次 / 1 小时
  RECOVER_ADMIN_BEGIN_*   —— admin 恢复发起：3 次 / 1 小时
  RECOVER_ADMIN_VERIFY_*  —— admin 恢复核验：3 次 / 10 分钟
  ADMIN_LOGIN_*           —— 后台密码登录：用户名桶 5 次 / 5 分钟、来源 IP 桶 20 次 / 5 分钟
"""

from core.config import settings

# 验证码发放 / 核验（默认桶）
CODE_MAX_PER_WINDOW = settings.rate_limit_code_max
CODE_WINDOW_SECONDS = settings.rate_limit_code_window_s

# 刷新令牌（按 IP）
REFRESH_MAX_PER_WINDOW = settings.rate_limit_refresh_max
REFRESH_WINDOW_SECONDS = settings.rate_limit_refresh_window_s

# 全局高防核验桶：magic-link 核验、2FA 核验 / step-up
GLOBAL_VERIFY_MAX_PER_WINDOW = settings.rate_limit_global_verify_max
GLOBAL_VERIFY_WINDOW_SECONDS = settings.rate_limit_global_verify_window_s

# admin 恢复：发起
RECOVER_ADMIN_BEGIN_MAX = settings.rate_limit_recover_begin_max
RECOVER_ADMIN_BEGIN_WINDOW = settings.rate_limit_recover_begin_window_s

# admin 恢复：核验验证码
RECOVER_ADMIN_VERIFY_MAX = settings.rate_limit_recover_verify_max
RECOVER_ADMIN_VERIFY_WINDOW = settings.rate_limit_recover_verify_window_s

# 后台密码登录：用户名桶（带来源 IP，防定向锁死目标管理员）与来源 IP 桶
ADMIN_LOGIN_USER_MAX = settings.rate_limit_admin_login_user_max
ADMIN_LOGIN_USER_WINDOW = settings.rate_limit_admin_login_user_window_s
ADMIN_LOGIN_IP_MAX = settings.rate_limit_admin_login_ip_max
ADMIN_LOGIN_IP_WINDOW = settings.rate_limit_admin_login_ip_window_s
