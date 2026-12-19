#!/bin/sh
# LKM 服务统一入口：
set -e

if [ "$#" -eq 0 ]; then
    echo "docker-entrypoint: no command supplied" >&2
    exit 1
fi

exec python -m app.secrets_bootstrap "$@"
