"""worker 订阅配置测试：订阅拓扑、points 三订阅扇出、handler 注册。"""

from app import task_registry, worker
from app.bus import topics as bus_topics


def test_subscription_constants() -> None:
    assert worker.SEND_SUBSCRIPTION == "send"
    assert worker.NOTIFY_SUBSCRIPTION == "notify"
    assert worker.POINTS_REWARD_SUBSCRIPTION == "points-reward"
    assert worker.POINTS_STATS_SUBSCRIPTION == "points-stats"
    assert worker.POINTS_TASKS_SUBSCRIPTION == "points-tasks"
    assert worker.USER_INVALIDATE_SUBSCRIPTION == "user-invalidate"
    assert worker.JOBS_SUBSCRIPTION == "jobs"
    assert worker.DLQ == bus_topics.TOPIC_DLQ


def test_points_three_subscriptions_share_one_topic() -> None:
    subs = [
        bus_topics.SUB_POINTS_REWARD,
        bus_topics.SUB_POINTS_STATS,
        bus_topics.SUB_POINTS_TASKS,
    ]
    assert len({s.topic for s in subs}) == 1
    assert {s.name for s in subs} == {"points-reward", "points-stats", "points-tasks"}


def test_routing_key_topic_map_covers_all_events() -> None:
    expected = {
        bus_topics.RKEY_SEND_CODE,
        bus_topics.RKEY_SEND_MAGIC,
        bus_topics.RKEY_NOTIFY,
        bus_topics.RKEY_POINTS,
        bus_topics.RKEY_USER_UPDATED,
        bus_topics.RKEY_USER_BANNED,
        bus_topics.RKEY_USER_SESSION_REVOKE,
        bus_topics.RKEY_CLEANUP,
        bus_topics.RKEY_RECONCILE,
        bus_topics.RKEY_ANALYTICS,
        bus_topics.RKEY_OPS_DAILY,
        bus_topics.RKEY_BLOOM_SEED,  # §5.6 user id 白名单位图预热
        bus_topics.RKEY_CONTENT_PUBLISHED,
        bus_topics.RKEY_CONTENT_UPDATED,
        bus_topics.RKEY_CONTENT_DELETED,
        bus_topics.RKEY_FILE_CHANGED,
        bus_topics.RKEY_AUDIT_LOGIN_FAIL,
        bus_topics.RKEY_AUDIT_PERMISSION_CHANGE,
        bus_topics.RKEY_REVIEW_DIGEST,
        bus_topics.RKEY_CHAT_REALTIME,
        bus_topics.RKEY_CHAT_PUSH,
    }
    assert set(bus_topics.ROUTING_KEY_TOPICS) == expected


def test_subscription_definitions() -> None:
    """订阅定义（唯一源 messaging.SUBSCRIPTIONS）：名 → 关注 routing_key。"""
    topo = {s.name: list(s.routing_keys) for s in bus_topics.SUBSCRIPTIONS.values()}
    assert topo["send"] == [bus_topics.RKEY_SEND_CODE, bus_topics.RKEY_SEND_MAGIC]
    assert bus_topics.RKEY_NOTIFY in topo["notify"]
    assert bus_topics.RKEY_CLEANUP in topo["jobs"]
    assert bus_topics.RKEY_RECONCILE in topo["jobs"]
    assert set(topo) >= {"points-reward", "points-stats", "points-tasks"}
    # user.* 三事件归 user-invalidate 订阅
    ui = set(topo["user-invalidate"])
    assert {
        bus_topics.RKEY_USER_UPDATED,
        bus_topics.RKEY_USER_BANNED,
        bus_topics.RKEY_USER_SESSION_REVOKE,
    } <= ui
    # content.* 三事件归 content-index 订阅（外部检索索引增量同步，B1）
    assert {
        bus_topics.RKEY_CONTENT_PUBLISHED,
        bus_topics.RKEY_CONTENT_UPDATED,
        bus_topics.RKEY_CONTENT_DELETED,
    } <= set(topo["content-index"])
    # §5.2 audit.* 家族：每种审计语义一个 topic + 一个订阅
    assert topo["audit"] == [bus_topics.RKEY_AUDIT_LOGIN_FAIL]
    assert topo["audit-permission"] == [bus_topics.RKEY_AUDIT_PERMISSION_CHANGE]


def test_registry_handlers_registered() -> None:
    # 业务 handler 在 service 注册表；auth 域 handler 在 LKM-auth 自己的注册表
    # （跨仓只走网络，service worker 不 import auth）。
    import auth.tasks  # noqa: F401  （导入即触发 auth 侧注册）
    from auth import task_registry as auth_registry

    task_registry.import_task_modules()
    assert auth_registry.handlers_for("send")["send_code"]
    assert auth_registry.handlers_for("send")["send_magic_link"]
    assert task_registry.handlers_for("notify")["notify_upload"]
    assert task_registry.handlers_for("jobs")["cleanup_expired_uploads"]
    assert auth_registry.handlers_for("user-invalidate")["invalidate_user_snap"]
