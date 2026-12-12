# Sourced by the macOS .command launchers.
export PATH="${PATH:-}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

for candidate in "${RTD_SERVICE_PYTHON:-}" "$RTD_ROOT/.venv/bin/python" "${RTD_ALGORITHM_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 python3 python; do
  if [ -n "$candidate" ] && "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    exec "$candidate" -B "$RTD_ROOT/backend/macos_launcher.py" "$RTD_ACTION"
  fi
done

printf '%s\n' '找不到 Python 3.9 或更高版本。请安装 Python，或设置 RTD_SERVICE_PYTHON。' >&2
exit 1
