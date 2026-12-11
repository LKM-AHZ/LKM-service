"""Redis master Endpoints 控制器的纯函数。"""

import importlib.util
from pathlib import Path

_PATH = (
    Path(__file__).resolve().parents[2]
    / "deploy/k8s/redis-master-controller/controller.py"
)
_spec = importlib.util.spec_from_file_location("redis_master_controller", _PATH)
mod = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(mod)


def test_parse_master_addr_accepts_tuple_and_bytes():
    assert mod.parse_master_addr(("10.0.0.1", "6379")) == ("10.0.0.1", 6379)
    assert mod.parse_master_addr([b"10.0.0.2", b"6380"]) == ("10.0.0.2", 6380)
    assert mod.parse_master_addr("10.0.0.3:6379") == ("10.0.0.3", 6379)
    assert mod.parse_master_addr(None) is None
    assert mod.parse_master_addr("bad") is None


def test_build_endpoints_points_to_master():
    body = mod.build_endpoints("10.0.0.9", 6379, name="redis")
    assert body["kind"] == "Endpoints"
    assert body["metadata"]["name"] == "redis"
    subset = body["subsets"][0]
    assert subset["addresses"] == [{"ip": "10.0.0.9"}]
    assert subset["ports"][0]["port"] == 6379
