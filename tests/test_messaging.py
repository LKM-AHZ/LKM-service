"""M4 消息总线抽象测试：映射表、transport 发布、fail-open、JSON schema（无需真实 broker）。"""

import asyncio
import json
import logging
import sys
import threading
import types
from collections.abc import Iterator
from unittest.mock import AsyncMock, Mock

import pytest
from prometheus_client import REGISTRY

from app import worker_dlq
from app.bus import consumer as bus_consumer
from app.bus import runtime as bus_runtime
from app.bus import schema as bus_schema
from app.bus import topics as bus_topics
from app.config import settings
from tests.fakes import InMemoryTransport


@pytest.fixture(autouse=True)
def _reset_transport() -> Iterator[None]:
    bus_runtime.set_transport(None)
    yield
    bus_runtime.set_transport(None)


def _failed_count() -> float:
    value = REGISTRY.get_sample_value("notify_failed_total")
    return value if value is not None else 0.0


def test_event_schema_omits_legacy_required_field() -> None:
    """防回潮：``EVENT_SCHEMA`` 不得带 ``required``（数组）。

    Pulsar 的 JSON schema 解析器按旧 draft 语义把 ``required`` 当 **boolean**，数组会令
    schema 注册被拒（``Invalid schema definition data for JSON schema``）——清空 pulsar 数据后
    所有「多订阅 topic」的消费者将全部起不来（2026-09-17 真机定位）。
    """
    assert "required" not in bus_schema.EVENT_SCHEMA
    for topic, schema in bus_schema.TOPIC_SCHEMAS.items():
        assert "required" not in schema, topic


def test_event_schema_is_avro_record_form() -> None:
    """防回潮：envelope 必须是 **Avro-record** 形式的 JSON schema。

    broker 侧把 JSON schema 交给 Avro 解析器；标准 JSON Schema 的
    ``{"type": "object", "properties": {...}}`` 只在「本 topic 第一个客户端」注册时侥幸
    通过（该路径不解析），一旦 topic 由 consumer 先建、producer 后注册，兼容性检查即抛
    ``SchemaParseException: Type not supported: object`` → producer 创建超时
    （2026-09-18 真机定位：outbox relay 投不出事件，M6.8 通知链路断）。
    """
    assert bus_schema.EVENT_SCHEMA["type"] == "record"
    assert bus_schema.EVENT_SCHEMA["fields"], "record 形式必须声明 fields"
    for topic, schema in bus_schema.TOPIC_SCHEMAS.items():
        assert schema["type"] == "record", topic
    assert set(bus_topics.ROUTING_KEY_TOPICS.values()) <= set(bus_schema.TOPIC_SCHEMAS)


def test_receive_loop_retries_when_consumer_creation_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """建消费者失败须退避重试而非放弃（原实现一次失败即在该进程内永久失去订阅）。"""
    import pulsar

    monkeypatch.setattr(bus_consumer, "_CONSUMER_RETRY_S", 0.01)
    stop = threading.Event()
    attempts = {"n": 0}

    class _FakeConsumer:
        def receive(self, timeout_millis: int = 0) -> object:
            stop.set()  # 订阅成功后立即让循环自然退出
            raise pulsar.Timeout()

        def close(self) -> None: ...

    def _create(_sub: object) -> _FakeConsumer:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("IncompatibleSchema")
        return _FakeConsumer()

    monkeypatch.setattr(bus_consumer, "_create_consumer_sync", _create)

    bus_consumer._receive_loop(
        bus_topics.SUB_POINTS_STATS,
        lambda *_: None,
        None,
        stop,  # type: ignore[arg-type]
    )

    assert attempts["n"] == 3, "前两次失败应重试，第三次成功"


def test_receive_loop_rebuilds_broken_consumer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(bus_consumer, "_CONSUMER_RETRY_S", 0.001)
    stop = threading.Event()
    consumers: list[object] = []
    closed: list[int] = []

    class _Consumer:
        def __init__(self, index: int) -> None:
            self.index = index

        def receive(self, timeout_millis: int = 0) -> object:
            if self.index == 0:
                raise RuntimeError("connection lost")
            stop.set()
            return object()

        def close(self) -> None:
            closed.append(self.index)

    def _create(_sub: object) -> _Consumer:
        consumer = _Consumer(len(consumers))
        consumers.append(consumer)
        return consumer

    monkeypatch.setattr(bus_consumer, "_create_consumer_sync", _create)
    monkeypatch.setattr(bus_consumer, "_handle_message", lambda *_args: None)

    bus_consumer._receive_loop(
        bus_topics.SUB_POINTS_STATS,
        lambda *_: None,
        None,
        stop,  # type: ignore[arg-type]
    )

    assert len(consumers) == 2
    assert closed == [0, 1]


async def test_publish_routes_to_mapped_topic() -> None:
    transport = InMemoryTransport()
    bus_runtime.set_transport(transport)
    ok = await bus_runtime.publish(
        bus_topics.RKEY_NOTIFY, {"fn": "notify_upload", "args": ["u1"]}
    )
    assert ok is True
    topic, data, props = transport.published[0]
    assert topic == bus_topics.TOPIC_NOTIFY
    assert props["routing_key"] == bus_topics.RKEY_NOTIFY
    assert props["fn"] == "notify_upload"
    assert json.loads(data) == {"fn": "notify_upload", "args": ["u1"]}


async def test_publish_transport_failure_is_fail_open() -> None:
    transport = InMemoryTransport(fail=True)
    bus_runtime.set_transport(transport)
    before = _failed_count()
    ok = await bus_runtime.publish(
        bus_topics.RKEY_POINTS,
        {
            "fn": "apply_point_event",
            "args": ["01890000-0000-7000-8000-000000000001", "post", "p1"],
        },
    )
    assert ok is False
    assert _failed_count() == before + 1


async def test_publish_unconfigured_returns_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "pulsar_url", "")
    before = _failed_count()
    ok = await bus_runtime.publish(
        bus_topics.RKEY_NOTIFY, {"fn": "notify_upload", "args": ["up-1"]}
    )
    assert ok is False
    # 未配置 fail-open 不计数（对齐迁移前「ch None 不计」语义）
    assert _failed_count() == before


async def test_publish_unknown_routing_key_returns_false() -> None:
    transport = InMemoryTransport()
    bus_runtime.set_transport(transport)
    assert await bus_runtime.publish("event.nope", {"fn": "x"}) is False
    assert transport.published == []


async def test_publish_uses_pulsar_producer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """未注入 transport 且已配置时，走 Pulsar producer 且 send 带 routing_key 属性。"""
    monkeypatch.setattr(settings, "pulsar_url", "pulsar://h:6650")
    sent: list[tuple] = []

    class _FakeProducer:
        # 真 producer 在 send 内部调 ``schema.encode`` 编码（见 messaging.publish 注释），
        # 故这里收到的是 **dict**；线上字节格式由 test_event_schema_roundtrip 守护。
        def send(self, content: dict[str, object], properties: dict[str, str]) -> None:
            sent.append(("send", content, properties))

    async def _fake_get_producer(topic: str) -> _FakeProducer:
        sent.append(("topic", topic))
        return _FakeProducer()

    async def _inline_to_thread(fn, *args, **kwargs):
        sent.append(("thread", fn.__name__))
        return fn(*args, **kwargs)

    monkeypatch.setattr(bus_runtime, "_get_producer", _fake_get_producer)
    # Keep this transport unit test independent of executor shutdown while
    # still asserting that publish crosses the to_thread boundary.
    monkeypatch.setattr(asyncio, "to_thread", _inline_to_thread)
    payload = {"fn": "send_code", "args": ["email", "a@b.c", "1234"]}
    ok = await bus_runtime.publish(bus_topics.RKEY_SEND_CODE, payload)
    assert ok is True
    assert sent[0] == ("topic", bus_topics.TOPIC_EMAIL)
    assert sent[1] == ("thread", "send")
    _, content, properties = sent[2]
    assert properties["routing_key"] == bus_topics.RKEY_SEND_CODE
    assert properties["fn"] == "send_code"
    assert content == payload


def test_event_schema_roundtrip() -> None:
    schema = bus_schema.make_event_schema(bus_topics.TOPIC_POINTS)
    payload = {"fn": "apply_point_event", "args": [7, "post", "p1"], "event_id": "e1"}
    assert schema.decode(schema.encode(payload)) == payload


def test_subscription_index_unique_and_points_fanout() -> None:
    assert len(bus_topics.SUBSCRIPTIONS) == len(
        {s.name for s in bus_topics.SUBSCRIPTIONS.values()}
    )
    points_topics = {
        bus_topics.SUB_POINTS_REWARD.topic,
        bus_topics.SUB_POINTS_STATS.topic,
        bus_topics.SUB_POINTS_TASKS.topic,
    }
    assert len(points_topics) == 1


def _client_kwargs_with_timeout(
    monkeypatch: pytest.MonkeyPatch, timeout: float
) -> dict:
    """用假 pulsar 模块截获 Client 构造参数（不连真 broker）。"""
    captured: dict = {}

    class _FakeClient:
        def __init__(self, url: str, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setitem(
        sys.modules, "pulsar", types.SimpleNamespace(Client=_FakeClient)
    )
    monkeypatch.setattr(bus_runtime, "_client", None)
    monkeypatch.setattr(settings, "pulsar_operation_timeout_s", timeout)
    bus_runtime._client_locked()
    return captured


def test_client_operation_timeout_is_int(monkeypatch: pytest.MonkeyPatch) -> None:
    """回归：`operation_timeout_seconds` 必须是 int。

    Settings 里该字段是 float（默认 30.0），曾原样传给 Pulsar Python 客户端 →
    `ValueError: Argument operation_timeout_seconds is expected to be of type 'int' and
    not 'float'` → 所有 worker/producer 都建不出 client。compose 与 k8s 同一镜像均中招，
    只是当时 outbox 为空、影响潜伏（2026-09-17 在 k8s 真机验收中定位）。
    """
    kwargs = _client_kwargs_with_timeout(monkeypatch, 30.0)
    value = kwargs["operation_timeout_seconds"]
    assert isinstance(value, int) and not isinstance(value, bool)
    assert value == 30


def test_client_operation_timeout_clamped_to_at_least_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """亚秒配置取整后会变 0，而该参数为 0 等于「无/瞬时超时」——故下限钳到 1。"""
    kwargs = _client_kwargs_with_timeout(monkeypatch, 0.4)
    assert kwargs["operation_timeout_seconds"] == 1


def test_shutdown_discards_producer_created_in_flight(monkeypatch) -> None:
    started = threading.Event()
    finish = threading.Event()
    producer = Mock()
    client = Mock()

    def create_producer(*_args, **_kwargs):
        started.set()
        assert finish.wait(3)
        return producer

    client.create_producer.side_effect = create_producer
    monkeypatch.setattr(bus_runtime, "_client", client)
    monkeypatch.setattr(bus_runtime, "_producers", {})
    monkeypatch.setattr(bus_runtime, "_closed", False)
    monkeypatch.setattr(bus_runtime, "make_event_schema", lambda _: object())

    async def _inline_to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", _inline_to_thread)
    errors: list[Exception] = []

    def create_in_thread() -> None:
        try:
            bus_runtime._create_producer_cached(bus_topics.TOPIC_NOTIFY)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=create_in_thread)
    thread.start()
    try:
        assert started.wait(3)
        asyncio.run(bus_runtime.shutdown())
    finally:
        finish.set()
        thread.join(3)

    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], RuntimeError)
    assert bus_runtime._producers == {}
    producer.close.assert_called_once_with()
    client.close.assert_called_once_with()
    with pytest.raises(RuntimeError, match="shut down"):
        bus_runtime._get_client_sync()


def test_shutdown_discards_consumer_created_in_flight(monkeypatch) -> None:
    consumer = Mock()
    client = Mock()

    def subscribe(*_args, **_kwargs):
        bus_runtime._closed = True
        return consumer

    client.subscribe.side_effect = subscribe
    monkeypatch.setattr(bus_runtime, "_client", client)
    monkeypatch.setattr(bus_runtime, "_closed", False)
    monkeypatch.setattr(bus_runtime, "make_event_schema", lambda _: object())

    with pytest.raises(RuntimeError, match="closed while creating consumer"):
        bus_consumer._create_consumer_sync(bus_topics.SUB_DLQ)
    consumer.close.assert_called_once_with()


def test_receive_timeout_is_not_logged_as_exception(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """回归：长轮询到期（`pulsar.Timeout`）是正常路径，不得打 ERROR 整栈。

    修好 `operation_timeout_seconds` 类型 bug 后 worker 才真正走到消费循环，随即暴露：
    `receive(timeout_millis=1000)` 的到期异常落进 `except Exception` 分支，每个 worker
    每秒一条 traceback（实测 30 秒 15 条）→ 刷爆日志并灌进 ClickHouse `app_logs`。
    """
    import pulsar

    stop = threading.Event()
    calls = {"n": 0}

    class _FakeConsumer:
        def receive(self, timeout_millis: int = 0) -> object:
            calls["n"] += 1
            if calls["n"] > 3:
                stop.set()  # 让循环自然退出
            raise pulsar.Timeout()

        def close(self) -> None: ...

    monkeypatch.setattr(
        bus_consumer, "_create_consumer_sync", lambda _sub: _FakeConsumer()
    )

    with caplog.at_level(logging.ERROR, logger="lkm.messaging"):
        bus_consumer._receive_loop(
            bus_topics.SUB_POINTS_STATS,
            lambda *_: None,
            None,
            stop,  # type: ignore[arg-type]
        )

    assert calls["n"] == 4
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def test_namespace_isolation_is_enforced_at_assembly() -> None:
    """蓝图 §5.0-6：auth/biz 命名空间隔离由消息层强制（2026-09-29 审计收口）。

    三处强制点各验一次：未知命名空间被拒、逻辑键只落已知命名空间、订阅不跨命名空间。
    """
    # ① 命名空间白名单：拼错的命名空间在 _topic 就被拒（不静默建新命名空间）
    with pytest.raises(ValueError, match="unknown pulsar namespace"):
        bus_topics._topic("bizz", "x")

    # ② 每个逻辑键都落在一个已知命名空间，且 namespace_of 能正确切段
    for routing_key, topic in bus_topics.ROUTING_KEY_TOPICS.items():
        assert bus_topics.namespace_of(topic) in bus_topics.NAMESPACES, routing_key

    # ③ 无订阅跨命名空间：订阅声明的 routing_key 必须与订阅 topic 同命名空间
    for sub in bus_topics.SUBSCRIPTIONS.values():
        sub_ns = bus_topics.namespace_of(sub.topic)
        for routing_key in sub.routing_keys:
            topic = bus_topics.ROUTING_KEY_TOPICS[routing_key]
            assert bus_topics.namespace_of(topic) == sub_ns, (sub.name, routing_key)


def test_namespace_isolation_validation_rejects_cross_namespace() -> None:
    """把一条订阅改成跨命名空间，`_validate_namespace_isolation` 必须报错（证明校验有牙）。"""
    bogus = bus_topics.Subscription(
        "bogus", bus_topics.TOPIC_CONTENT, (bus_topics.RKEY_AUDIT_LOGIN_FAIL,)
    )
    bus_topics.SUBSCRIPTIONS[bogus.name] = bogus
    try:
        with pytest.raises(ValueError, match="跨命名空间"):
            bus_topics._validate_namespace_isolation()
    finally:
        del bus_topics.SUBSCRIPTIONS[bogus.name]


def test_subscription_validation_rejects_wrong_topic_in_same_namespace() -> None:
    bogus = bus_topics.Subscription(
        "bogus", bus_topics.TOPIC_USER_EVENTS, (bus_topics.RKEY_AUDIT_LOGIN_FAIL,)
    )
    bus_topics.SUBSCRIPTIONS[bogus.name] = bogus
    try:
        with pytest.raises(ValueError, match="topic 不匹配"):
            bus_topics._validate_namespace_isolation()
    finally:
        del bus_topics.SUBSCRIPTIONS[bogus.name]


def test_invalid_envelope_is_negative_acked_for_dead_letter() -> None:
    consumer = Mock()
    msg = Mock()
    msg.data.return_value = b"not-json"

    bus_consumer._handle_message(
        consumer, msg, AsyncMock(), None, bus_topics.SUB_NOTIFY.name
    )

    consumer.negative_acknowledge.assert_called_once_with(msg)
    consumer.acknowledge.assert_not_called()


def test_dlq_persists_invalid_envelope_as_base64(monkeypatch) -> None:
    consumer = Mock()
    msg = Mock()
    msg.data.return_value = b"not-json"
    msg.properties.return_value = {"routing_key": bus_topics.RKEY_NOTIFY}
    msg.redelivery_count.return_value = 3
    msg.message_id.side_effect = ValueError("missing message id")
    persist = AsyncMock()
    monkeypatch.setattr(worker_dlq, "_persist", persist)

    def run_handler(coro, _loop):
        asyncio.run(coro)
        future = Mock()
        future.result.return_value = None
        return future

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", run_handler)

    bus_consumer._handle_message(
        consumer,
        msg,
        worker_dlq._on_dlq,
        None,
        bus_topics.SUB_DLQ.name,
    )

    consumer.acknowledge.assert_called_once_with(msg)
    consumer.negative_acknowledge.assert_not_called()
    saved = persist.await_args.args[0]
    assert saved.reason == "invalid envelope"
    assert saved.payload_json == {
        "payload": {bus_runtime.RAW_MESSAGE_KEY: "bm90LWpzb24="}
    }


def test_namespace_of_rejects_malformed_topic() -> None:
    with pytest.raises(ValueError, match="malformed pulsar topic"):
        bus_topics.namespace_of("lkm/biz/points.apply")
