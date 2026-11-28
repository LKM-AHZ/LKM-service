"""LiveKit 通话部署契约：compose / k8s / gen-secret 三处必须同构。

通话的媒体面在 LiveKit，不在后端进程里。它横跨三份资产：compose 的可选服务、
k8s 的可选清单、以及把密钥拼成 `LIVEKIT_KEYS` 的 gen-secret.sh。任何一处漏改，
表现都是「通话按钮没反应」或「SFU 起来但鉴权失败」，而 `docker compose config`
与 kustomize build 都不会报错——所以逐项钉死。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE = _ROOT / "docker-compose.yml"
_LIVEKIT_YAML = _ROOT / "deploy" / "livekit" / "livekit.yaml"
_K8S_BASE = _ROOT / "deploy" / "k8s" / "base"
_K8S_MANIFEST = _K8S_BASE / "infra" / "livekit.yaml"
_KUSTOMIZATION = _K8S_BASE / "kustomization.yaml"
_GEN_SECRET = _ROOT / "deploy" / "k8s" / "gen-secret.sh"


def _compose() -> dict[str, Any]:
    return yaml.safe_load(_COMPOSE.read_text(encoding="utf-8"))


def _k8s_docs() -> list[dict[str, Any]]:
    return [
        doc
        for doc in yaml.safe_load_all(_K8S_MANIFEST.read_text(encoding="utf-8"))
        if doc
    ]


def test_compose_livekit_is_an_optional_profile_service() -> None:
    service = _compose()["services"]["livekit"]
    assert service["profiles"] == ["call"], (
        "livekit 必须是 --profile call 的可选服务：默认全栈不装媒体服务器，"
        "否则未配密钥的环境会因 SFU 起不来而被拖住"
    )
    assert service["image"]
    # 挂载配置文件（缺它 SFU 用默认 0.0.0.0 随机端口，客户端连不上）。
    assert any(
        mount.split(":")[0] == "./deploy/livekit/livekit.yaml"
        for mount in service["volumes"]
    )


def test_compose_publishes_webrtc_ports() -> None:
    ports = {str(port) for port in _compose()["services"]["livekit"]["ports"]}
    assert "7880:7880/tcp" in ports, "缺信令端口 7880"
    assert "7881:7881/tcp" in ports, "缺 WebRTC/TCP 回退端口 7881"
    assert "7882:7882/udp" in ports, "缺单端口 WebRTC UDP 7882"


def test_compose_backend_gets_cluster_url_and_public_url() -> None:
    env = _compose()["services"]["backend"]["environment"]
    assert env["LKM_LIVEKIT_URL"] == "${LKM_LIVEKIT_URL:-http://livekit:7880}"
    assert "LKM_LIVEKIT_PUBLIC_URL" in env
    assert "LKM_LIVEKIT_API_KEY" in env
    assert "LKM_LIVEKIT_API_SECRET" in env


def test_livekit_yaml_matches_published_ports() -> None:
    config = yaml.safe_load(_LIVEKIT_YAML.read_text(encoding="utf-8"))
    assert config["port"] == 7880
    assert config["rtc"]["tcp_port"] == 7881
    assert config["rtc"]["udp_port"] == 7882


def test_k8s_manifest_is_optional_and_wires_the_configmap() -> None:
    docs = _k8s_docs()
    deployment = next(
        doc for doc in docs if doc.get("kind") == "Deployment"
    )
    assert deployment["spec"]["replicas"] == 0, (
        "k8s 里 LiveKit 是可选组件：默认 0 副本，启用时由人工改为 1"
    )
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    secret_env = {
        env["name"]: env["valueFrom"]["secretKeyRef"]["key"]
        for env in container["env"]
        if "valueFrom" in env
    }
    assert secret_env.get("LIVEKIT_KEYS") == "LIVEKIT_KEYS"

    volumes = deployment["spec"]["template"]["spec"]["volumes"]
    assert any(
        volume["configMap"]["name"] == "livekit-config" for volume in volumes
    )

    service = next(doc for doc in docs if doc.get("kind") == "Service")
    ports = {
        (port["port"], port.get("protocol", "TCP"))
        for port in service["spec"]["ports"]
    }
    assert (7880, "TCP") in ports
    assert (7881, "TCP") in ports
    assert (7882, "UDP") in ports


def test_kustomization_includes_manifest_and_shared_config() -> None:
    kustomization = yaml.safe_load(_KUSTOMIZATION.read_text(encoding="utf-8"))
    assert "infra/livekit.yaml" in kustomization["resources"]
    generators = {
        entry["name"]: entry for entry in kustomization["configMapGenerator"]
    }
    assert "../../livekit/livekit.yaml" in generators["livekit-config"]["files"], (
        "k8s 必须挂仓库里同一份 livekit.yaml，不另留副本"
    )
    assert (_K8S_BASE / "../../livekit/livekit.yaml").resolve().is_file()


def test_gen_secret_emits_sfu_and_backend_keys() -> None:
    text = _GEN_SECRET.read_text(encoding="utf-8")
    assert "LKM_LIVEKIT_API_KEY" in text
    assert "LKM_LIVEKIT_API_SECRET" in text
    assert 'LIVEKIT_KEYS: "$(yaml_dq "$LIVEKIT_API_KEY"): ' in text, (
        "SFU 要的是官方 `<key>: <secret>` 单值（冒号后有空格），"
        "分开两个键不会生效"
    )
