#!/usr/bin/env sh
# 开发环境初始化：创建 .venv、安装依赖、以可编辑方式安装项目
# 用法:
#   ./scripts/dev.sh            # 仅准备环境
#   ./scripts/dev.sh --serve    # 准备环境后启动 local-ai-hub serve
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$ROOT/.venv"
PYTHON="$VENV/bin/python"

if [ ! -x "$PYTHON" ]; then
    echo "创建虚拟环境: $VENV"
    python3 -m venv "$VENV"
fi

"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install -r "$ROOT/requirements.txt" -r "$ROOT/requirements-dev.txt"
"$PYTHON" -m pip install -e "$ROOT"

if [ "${1:-}" = "--serve" ]; then
    "$PYTHON" -m local_ai_hub serve
else
    echo "开发环境就绪。使用 ./scripts/dev.sh --serve 启动服务。"
fi
