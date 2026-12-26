"""The legacy service entry delegates to the paired root release without mutations."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/deploy_k8s.sh"


@pytest.mark.parametrize("apply", [False, True])
def test_bridge_delegates_to_root_preview_or_explicit_apply(tmp_path, apply):
    root = tmp_path / "root checkout"
    entry = root / "deploy/k8s/release.py"
    entry.parent.mkdir(parents=True)
    entry.write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
    bundle = tmp_path / "bundle.json"
    bundle.write_text("{}")
    args = ["bash", str(SCRIPT), str(root), "rabbitmq", str(bundle)]
    if apply:
        args.append("--apply")
    result = subprocess.run(args, capture_output=True, text=True)
    assert result.returncode == 0
    assert json.loads(result.stdout) == [
        "rabbitmq",
        "--bundle",
        str(bundle),
        *(["--apply"] if apply else []),
    ]


def test_old_single_image_invocation_cannot_mutate_cluster(tmp_path):
    fake = tmp_path / "kubectl"
    marker = tmp_path / "mutated"
    fake.write_text('#!/bin/sh\ntouch "$MUTATION_MARKER"\n')
    fake.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "registry/service:" + "a" * 40,
            "lkm",
        ],
        env={
            **os.environ,
            "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
            "MUTATION_MARKER": str(marker),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert not marker.exists()
