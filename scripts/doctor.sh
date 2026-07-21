#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd "$(dirname "$0")/.." && pwd)"
if [ "$PWD" != "$project_root" ]; then
  echo "[error] 请先 cd 到项目根目录再运行；Docker 子容器需要共享同一绝对数据路径。"
  echo "        cd $project_root"
  exit 1
fi

fail=0
for command in docker git; do
  if command -v "$command" >/dev/null 2>&1; then
    echo "[ok] $command: $(command -v "$command")"
  else
    echo "[missing] $command"
    fail=1
  fi
done

if command -v docker >/dev/null 2>&1; then
  if docker info >/dev/null 2>&1; then
    echo "[ok] Docker daemon 可用"
  else
    echo "[error] Docker 已安装，但 daemon 不可用"
    fail=1
  fi
fi

if [ "$fail" -ne 0 ]; then
  echo "环境检查未通过。请先安装并启动 Docker Desktop / Docker Engine。"
  exit 1
fi

echo "环境检查通过。运行: cp .env.example .env && docker compose up --build -d"
