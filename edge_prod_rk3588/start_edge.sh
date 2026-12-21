#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"
export PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

echo "============================================================"
echo "  智能工具柜边缘机 - RK3588 / 麒麟生产启动"
echo "  工作目录: $(pwd)"
echo "  配置: edge/config/config.ini"
echo "  日志: ./logs"
echo "  Python: $PYTHON_BIN"
echo "  停止: Ctrl+C 或 kill -TERM <pid>"
echo "============================================================"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "启动失败: 找不到 Python: $PYTHON_BIN" >&2
  exit 1
fi

if ! "$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 9):
    raise SystemExit(f"Python 版本过低: {sys.version}")
import numpy
import cv2
print(f"依赖预检通过: Python={sys.version.split()[0]} numpy={numpy.__version__} opencv={cv2.__version__}")
PY
then
  echo "启动失败: Python/Numpy/OpenCV 预检未通过" >&2
  echo "系统包方案: sudo apt install python3-numpy python3-opencv" >&2
  echo "虚拟环境方案: python3 -m venv --system-site-packages .venv" >&2
  exit 1
fi

mkdir -p logs output/capture output/recog
for index in $(seq 1 10); do
  mkdir -p "output/capture/w${index}" "output/recog/w${index}"
done

for dir in logs output/capture output/recog; do
  if [ ! -w "$dir" ]; then
    echo "启动失败: 目录不可写: $dir" >&2
    exit 1
  fi
done

if [ -e /dev/video0 ]; then
  echo "V4L2节点: $(ls /dev/video* 2>/dev/null | tr '\n' ' ')"
  if ! test -r /dev/video0; then
    echo "警告: 当前用户无 /dev/video0 读权限，请将运行用户加入 video 组或以合适权限启动。" >&2
  fi
else
  echo "警告: 未发现 /dev/video0，相机可能未接入或节点未加载。" >&2
fi

exec "$PYTHON_BIN" -m edge.main
