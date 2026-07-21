#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$project_root"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[ok] 已从 .env.example 创建 .env"
fi

./scripts/doctor.sh
mkdir -p data
docker compose up --build -d
echo "EvalForge 已启动: http://127.0.0.1:${APP_PORT:-8080}"
