#!/usr/bin/env bash
# The root repository owns manifests, paired images, and migration ordering.
set -euo pipefail

if [[ $# -lt 3 || $# -gt 4 ]]; then
  echo 'usage: deploy_k8s.sh ROOT_CHECKOUT OVERLAY RELEASE_BUNDLE [--apply]' >&2
  echo 'Production release is owned by LKM-Website/.github/workflows/release.yml' >&2
  exit 2
fi
root=$1
overlay=$2
bundle=$3
case "$overlay" in
  prod|rabbitmq|rabbitmq-tls) ;;
  *) echo 'Expected a production overlay' >&2; exit 2 ;;
esac
if [[ $# == 4 && "$4" != --apply ]]; then
  echo 'Only --apply may follow RELEASE_BUNDLE' >&2
  exit 2
fi
if [[ ! -f "$root/deploy/k8s/release.py" || ! -f "$bundle" ]]; then
  echo 'Root release entry point and release bundle must exist' >&2
  exit 2
fi
# Defaults to preview. The root CLI verifies source pins and both image digests.
exec python3 "$root/deploy/k8s/release.py" "$overlay" --bundle "$bundle" "${@:4}"
