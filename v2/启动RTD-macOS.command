#!/bin/zsh
# RTD macOS 一键启动器：双击后启动本地服务并打开浏览器。
set -u

ROOT="$(cd "$(dirname "$0")" && pwd)"
STORAGE="$ROOT/storage"
PID_FILE="$STORAGE/rtd-macos.pid"
PORT_FILE="$STORAGE/rtd-macos.port"
PORT="${RTD_PORT:-8765}"

mkdir -p "$STORAGE/logs"

SERVICE_PY="${RTD_SERVICE_PYTHON:-}"
if [[ -z "$SERVICE_PY" || ! -x "$SERVICE_PY" ]]; then
  SERVICE_PY="$(command -v python3 || true)"
fi
if [[ -z "$SERVICE_PY" || ! -x "$SERVICE_PY" ]]; then
  for cand in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if [[ -x "$cand" ]]; then SERVICE_PY="$cand"; break; fi
  done
fi
if [[ -z "$SERVICE_PY" || ! -x "$SERVICE_PY" ]]; then
  echo "找不到 Python 3。请安装 Python 3.9+，或设置 RTD_SERVICE_PYTHON。"
  read -k 1 "?按任意键退出…"
  exit 1
fi

if ! "$SERVICE_PY" -c "import openpyxl" >/dev/null 2>&1; then
  echo "正在自动安装依赖 openpyxl..."
  "$SERVICE_PY" -m pip install -r "$ROOT/requirements.txt" || {
    echo "依赖安装失败，请手动执行：$SERVICE_PY -m pip install -r \"$ROOT/requirements.txt\""
    read -k 1 "?按任意键退出…"
    exit 1
  }
fi

if [[ -f "$PORT_FILE" ]]; then
  RECORDED_PORT="$(cat "$PORT_FILE")"
  if [[ "$RECORDED_PORT" == <-> ]] && curl -fsS --max-time 1 "http://127.0.0.1:$RECORDED_PORT/api/health" >/dev/null 2>&1; then
    open "http://127.0.0.1:$RECORDED_PORT"
    exit 0
  fi
fi

if curl -fsS --max-time 1 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
  open "http://127.0.0.1:$PORT"
  exit 0
fi

while lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; do
  PORT=$((PORT + 1))
done

nohup "$SERVICE_PY" "$ROOT/backend/server.py" --port "$PORT" --storage "$STORAGE" \
  >> "$STORAGE/logs/launcher-macos.log" 2>&1 &
SERVER_PID=$!
echo "$SERVER_PID" > "$PID_FILE"
echo "$PORT" > "$PORT_FILE"

for attempt in {1..30}; do
  if curl -fsS --max-time 1 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
    open "http://127.0.0.1:$PORT"
    echo "RTD 已启动：http://127.0.0.1:$PORT"
    echo "关闭服务请双击：停止RTD-macOS.command"
    exit 0
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "RTD 启动失败，请查看：$STORAGE/logs/launcher-macos.log"
    read -k 1 "?按任意键退出…"
    exit 1
  fi
  sleep 1
done

echo "RTD 启动超时，请查看：$STORAGE/logs/launcher-macos.log"
exit 1