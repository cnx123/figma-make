r"""带「改代码自动重启」的开发服务器(替代 uvicorn --reload)

Windows + 某些沙箱环境里 uvicorn --reload 会出现「Reloading... 之后再没起来」,
导致前端拿到的一直是旧代码。这个脚本用最笨但确定的方式工作:
轮询 app/ 下所有 .py 的 mtime, 一变就杀掉子进程重新拉一个 uvicorn。

用法(在 server-py 下):
    .\.venv\Scripts\python.exe scripts\dev_server.py            # 默认 7002
    .\.venv\Scripts\python.exe scripts\dev_server.py --port 7002 --no-watch
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]


def snapshot(root: Path) -> dict[str, float]:
    state: dict[str, float] = {}
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        try:
            state[str(path)] = path.stat().st_mtime
        except OSError:
            continue
    return state


def start_server(port: int) -> subprocess.Popen:
    command = [
        sys.executable, "-m", "uvicorn", "app.main:app",
        "--host", "0.0.0.0", "--port", str(port),
    ]
    print(f"[dev] 启动 uvicorn: {' '.join(command)}", flush=True)
    return subprocess.Popen(command, cwd=str(SERVER_DIR))


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        print("[dev] 子进程未退出, 强杀", flush=True)
        process.kill()
        process.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description="duyi-figma-make 开发服务器")
    parser.add_argument("--port", type=int, default=7002)
    parser.add_argument("--no-watch", action="store_true", help="只启动, 不监视文件变化")
    parser.add_argument("--interval", type=float, default=0.8)
    args = parser.parse_args()

    app_dir = SERVER_DIR / "app"
    state = snapshot(app_dir)
    process = start_server(args.port)
    print(f"[dev] 监视 {app_dir} (共 {len(state)} 个 .py), PID={process.pid}", flush=True)

    try:
        while True:
            time.sleep(args.interval)
            if not args.no_watch:
                current = snapshot(app_dir)
                changed = sorted(
                    path for path, mtime in current.items()
                    if state.get(path) != mtime
                )
                if changed:
                    names = ", ".join(Path(p).relative_to(SERVER_DIR).as_posix() for p in changed[:4])
                    print(f"[dev] 检测到改动({names}), 重启", flush=True)
                    stop_server(process)
                    state = snapshot(app_dir)
                    process = start_server(args.port)
                    print(f"[dev] 已重启, PID={process.pid}", flush=True)
                    continue
            if process.poll() is not None:
                code = process.returncode
                print(f"[dev] 服务退出(code={code}), 2s 后重启", flush=True)
                time.sleep(2)
                process = start_server(args.port)
    except KeyboardInterrupt:
        print("[dev] 收到 Ctrl+C, 关闭", flush=True)
    finally:
        stop_server(process)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
