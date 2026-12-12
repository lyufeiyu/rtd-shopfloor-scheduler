"""Start and stop this checkout's RTD service on macOS."""

import argparse
import errno
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / 'backend' / 'server.py'
STORAGE = ROOT / 'storage'
PID_FILE = STORAGE / 'rtd-macos.pid'
PORT_FILE = STORAGE / 'rtd-macos.port'  # read records created by older launchers
LOG = STORAGE / 'logs' / 'launcher-macos.log'
HTTP = build_opener(ProxyHandler({}))
STARTUP_SECONDS = 30
DEPENDENCIES = 'pandas, numpy, openpyxl, matplotlib'
PYTHON_CANDIDATES = (
    ROOT / '.venv' / 'bin' / 'python', sys.executable, 'python3',
    '/opt/homebrew/bin/python3', '/usr/local/bin/python3', 'python',
)


def find_python(setting, candidates, modules):
    configured = os.environ.get(setting)
    check = f'import sys, {modules}; raise SystemExit(sys.version_info < (3, 9))'
    diagnostics = []
    for candidate in dict.fromkeys([configured] if configured else candidates):
        executable = shutil.which(candidate)
        if not executable:
            continue
        try:
            probe = subprocess.run([executable, '-B', '-c', check], capture_output=True, timeout=12)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if probe.returncode == 0:
            return executable
        diagnostics.append(probe.stderr)
    if diagnostics:
        with LOG.open('ab') as log:
            for message in diagnostics:
                log.write(message)
    choice = f'{setting}={configured} 无法使用。' if configured else '找不到带有所需依赖的 Python 3.9+。'
    raise RuntimeError(
        f'{choice}\n'
        '请在项目目录执行 python3 -m venv .venv，'
        '再执行 .venv/bin/python -m pip install -r requirements.txt。'
    )


def prepare_python():
    """仅在未指定解释器且现有环境不可用时，准备项目独立环境。"""
    python = find_python('RTD_SERVICE_PYTHON', PYTHON_CANDIDATES, 'sqlite3, venv')
    environment = ROOT / '.venv'
    executable = environment / 'bin' / 'python'
    if environment.exists():
        raise RuntimeError(
            '现有 .venv 缺少依赖或不可用，启动器不会覆盖它。\n'
            '请执行 .venv/bin/python -m pip install -r requirements.txt；'
            '若仍失败，请重命名 .venv 后重试。'
        )
    print('正在创建项目 .venv 并安装依赖（首次需要联网）……', flush=True)
    with LOG.open('ab') as log:
        for command in (
            [python, '-m', 'venv', str(environment)],
            [str(executable), '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt')],
        ):
            result = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            if result.returncode:
                raise RuntimeError(
                    '项目环境准备失败，请查看启动日志。\n'
                    '可重试 .venv/bin/python -m pip install -r requirements.txt；'
                    '若环境未完整创建，请重命名 .venv 后重新启动。'
                )
    return find_python('RTD_SERVICE_PYTHON', (executable,), f'sqlite3, {DEPENDENCIES}')


def read_port(value):
    try:
        port = int(value)
        if 1 <= port <= 65535:
            return port
    except (TypeError, ValueError):
        pass
    raise ValueError('端口必须是 1 到 65535 之间的整数。')


def service_identity(pid, port):
    """The start time distinguishes a reused PID from the original service."""
    if type(pid) is not int or pid <= 1:
        return None
    result = subprocess.run(
        ['/bin/ps', '-ww', '-p', str(pid), '-o', 'lstart=', '-o', 'command='],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        env={**os.environ, 'LC_ALL': 'en_US.UTF-8'},
    )
    command = result.stdout.strip()
    if result.returncode == 0 and command.endswith(f' {SERVER} --port {port} --storage {STORAGE}'):
        return command
    return None


def owned_service():
    try:
        record = json.loads(PID_FILE.read_text(encoding='utf-8'))
        if type(record) is int:
            record = {'pid': record, 'port': PORT_FILE.read_text(encoding='ascii').strip()}
        port = read_port(record['port'])
        identity = service_identity(record['pid'], port)
        if identity and record.get('identity', identity) == identity:
            return record['pid'], port, identity
    except (FileNotFoundError, ValueError, TypeError, KeyError):
        pass
    return None


def clear_record():
    PID_FILE.unlink(missing_ok=True)
    PORT_FILE.unlink(missing_ok=True)


def available_port(preferred):
    for port in range(preferred, 65536):
        with socket.socket() as candidate:
            try:
                candidate.bind(('127.0.0.1', port))
            except OSError as exc:
                if exc.errno not in (errno.EADDRINUSE, getattr(errno, 'WSAEADDRINUSE', None)):
                    raise
            else:
                return port
    raise RuntimeError('找不到可用的本地端口。')


def ready(pid, port):
    listener = subprocess.run(
        ['/usr/sbin/lsof', '-a', '-p', str(pid), f'-iTCP:{port}', '-sTCP:LISTEN', '-t'],
        capture_output=True, text=True,
    )
    if str(pid) not in listener.stdout.split():
        return False
    try:
        with HTTP.open(f'http://127.0.0.1:{port}/api/health', timeout=1) as response:
            health = json.load(response)
            return isinstance(health, dict) and health.get('status') == 'ok'
    except (OSError, ValueError):
        return False


def open_dashboard(port):
    url = f'http://127.0.0.1:{port}'
    print(f'RTD 服务已就绪：{url}')
    if subprocess.run(['/usr/bin/open', url]).returncode:
        print(f'请在浏览器中打开 {url}')


def start():
    preferred = read_port(os.environ.get('RTD_PORT') or '8765')
    running = owned_service()
    if running:
        pid, port, _ = running
        if ready(pid, port):
            open_dashboard(port)
            return
        raise RuntimeError('上次启动的 RTD 服务仍在运行，但未通过健康检查。请先运行停止脚本。')

    service_setting = os.environ.get('RTD_SERVICE_PYTHON')
    if service_setting:
        service_python = find_python('RTD_SERVICE_PYTHON', (), 'sqlite3, openpyxl')
        candidates = (service_python, *PYTHON_CANDIDATES)
    else:
        candidates = PYTHON_CANDIDATES
    try:
        algorithm_python = find_python('RTD_ALGORITHM_PYTHON', candidates, DEPENDENCIES)
        if not service_setting:
            service_python = find_python('RTD_SERVICE_PYTHON', (algorithm_python, *candidates), 'sqlite3, openpyxl')
    except RuntimeError:
        if service_setting or os.environ.get('RTD_ALGORITHM_PYTHON'):
            raise
        service_python = algorithm_python = prepare_python()
    port = available_port(preferred)
    clear_record()
    with LOG.open('ab') as log:
        process = subprocess.Popen(
            [service_python, '-B', str(SERVER), '--port', str(port), '--storage', str(STORAGE)],
            cwd=ROOT, env={**os.environ, 'RTD_ALGORITHM_PYTHON': algorithm_python},
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    deadline = time.monotonic() + STARTUP_SECONDS
    try:
        while process.poll() is None and time.monotonic() < deadline:
            if ready(process.pid, port):
                identity = service_identity(process.pid, port)
                if not identity:
                    raise RuntimeError('无法确认 RTD 服务的进程身份。')
                PID_FILE.write_text(json.dumps({'pid': process.pid, 'port': port, 'identity': identity}), encoding='utf-8')
                break
            time.sleep(0.25)
        else:
            raise RuntimeError('RTD 未能在规定时间内启动。')
    except (Exception, KeyboardInterrupt):
        process.terminate()
        raise
    open_dashboard(port)


def stop():
    running = owned_service()
    if not running:
        clear_record()
        print('此项目没有由 macOS 启动器运行的 RTD 服务。')
        return
    pid, port, identity = running
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + 10
    while service_identity(pid, port) == identity:
        if time.monotonic() >= deadline:
            raise RuntimeError(f'RTD 服务仍在停止中（PID {pid}）。')
        time.sleep(0.25)
    clear_record()
    print('RTD macOS 服务已停止。')


def main(action):
    import fcntl

    STORAGE.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with (STORAGE / 'rtd-macos.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('已有 RTD 启停操作正在进行。') from None
        {'start': start, 'stop': stop}[action]()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('start', 'stop'))
    try:
        main(parser.parse_args().action)
    except (OSError, RuntimeError, ValueError) as error:
        print(f'{error}\n启动日志：{LOG}', file=sys.stderr)
        sys.exit(1)
