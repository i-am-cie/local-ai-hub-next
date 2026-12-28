#!/usr/bin/env sh
# 开发环境初始化：创建 .venv、安装依赖、以可编辑方式安装项目
# 用法:
#   ./scripts/dev.sh              # 仅准备环境
#   ./scripts/dev.sh --serve      # 准备环境后启动 local-ai-hub serve
#   ./scripts/dev.sh --desktop    # 额外安装桌面端依赖（PySide6-Essentials + pyinstaller + imageio-ffmpeg）
#   ./scripts/dev.sh --serve --desktop
set -eu

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$ROOT/.venv"
PYTHON="$VENV/bin/python"

SERVE=0
DESKTOP=0
for arg in "$@"; do
    case "$arg" in
        --serve)    SERVE=1 ;;
        --desktop)  DESKTOP=1 ;;
        *) echo "未知参数: $arg" >&2; exit 2 ;;
    esac
done

if [ ! -x "$PYTHON" ]; then
    echo "创建虚拟环境: $VENV"
    python3 -m venv "$VENV"
fi

"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install -r "$ROOT/requirements.txt" -r "$ROOT/requirements-dev.txt"
if [ "$DESKTOP" -eq 1 ]; then
    "$PYTHON" -m pip install -r "$ROOT/requirements-desktop.txt"
fi
"$PYTHON" -m pip install -e "$ROOT"

if [ "$SERVE" -eq 1 ]; then
    "$PYTHON" -m local_ai_hub serve
else
    echo "开发环境就绪。使用 ./scripts/dev.sh --serve 启动服务；加 --desktop 可同时安装桌面端依赖。"
fi
