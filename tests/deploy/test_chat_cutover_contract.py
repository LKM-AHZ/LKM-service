"""Deployment preflight gates (no kubectl or actual cutover)."""

from pathlib import Path

import pytest


def test_chat_cutover_requires_stopped_legacy_writer_and_evidence(monkeypatch):
    # Existing deployment tests import release.py through the repository helper.
    import sys
    root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(root / "deploy" / "k8s"))
    import release

    docs = [
        {"kind": "Deployment", "metadata": {"name": "centrifugo"}, "spec": {"replicas": 2}},
        {"kind": "ConfigMap", "metadata": {"name": "lkm-config"}, "data": {
            "LKM_CHAT_TRANSPORT": "centrifugo", "LKM_CHAT_WRITES_ENABLED": "true"}},
        {"kind": "ConfigMap", "metadata": {"name": "lkm-gateway-config"}, "data": {
            "LKM_CHAT_GATEWAY_PHASE": "cutover"}},
        {"kind": "StatefulSet", "metadata": {"name": "tinode"}, "spec": {"replicas": 0}},
    ]
    monkeypatch.setattr(release, "read_secret", lambda _: {
        "LKM_CENTRIFUGO_TOKEN_SECRET": "c" * 32,
        "LKM_CENTRIFUGO_SUBSCRIPTION_SECRET": "s" * 32,
        "LKM_CENTRIFUGO_API_KEY": "a" * 32,
        "LKM_APNS_KEY_ID": "key", "LKM_APNS_TEAM_ID": "team", "LKM_APNS_BUNDLE_ID": "bundle",
    })
    resources = {("secret", "lkm-chat-push"): {"data": {"fcm.json": "x", "apns.p8": "x"}},
        ("statefulset", "tinode"): {"spec": {"replicas": 1}, "status": {"replicas": 1}}}
    monkeypatch.setattr(release, "read_resource", lambda kind, name: resources.get((kind, name)))
    with pytest.raises(RuntimeError, match="Stop Tinode"):
        release.ensure_chat(docs)
    resources[("statefulset", "tinode")] = {"spec": {"replicas": 0}, "status": {"replicas": 0}}
    with pytest.raises(RuntimeError, match="checksum"):
        release.ensure_chat(docs)
    resources[("configmap", "lkm-chat-cutover-record")] = {"data": {
        "import_report_sha256": "a" * 64, "client_release": "staging-build",
        "rehearsal_reference": "staging-run", "source_snapshot": "snapshot-id",
        "completed_at": "2026-12-12T00:00:00Z",
    }}
    release.ensure_chat(docs)
