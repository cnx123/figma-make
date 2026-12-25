"""/api/health — 自测用接口

返回进程启动时间 + 关键模块的「已加载文件」路径/mtime/大小。
自测脚本拿它和磁盘上的真实 mtime 对比, 就能发现「代码改了但服务还在跑旧版本」
(uvicorn --reload 没生效是最常见原因)。
"""
import os
import sys
import time
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()

PROCESS_START = time.time()

TRACKED_MODULES = [
    "app.main",
    "app.code_cleaner",
    "app.runtime_verifier",
    "app.edit_flow",
    "app.memory_store",
    "app.conversation_store",
    "app.nodes.assembly",
    "app.routers.chat",
    "app.routers.conversations",
    "app.routers.project",
    "app.routers.health",
]


def _module_info(name: str) -> dict:
    module = sys.modules.get(name)
    path = getattr(module, "__file__", None)
    if not path:
        return {"name": name, "loaded": False}
    file_path = Path(path)
    try:
        stat = file_path.stat()
    except OSError:
        return {"name": name, "loaded": True, "path": str(file_path), "missing": True}
    return {
        "name": name,
        "loaded": True,
        "path": str(file_path),
        "mtime": stat.st_mtime,
        "size": stat.st_size,
    }


@router.get("/api/health")
async def health() -> dict:
    return {
        "ok": True,
        "pid": os.getpid(),
        "processStart": PROCESS_START,
        "startedAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(PROCESS_START)),
        "python": sys.version.split()[0],
        "modules": [_module_info(name) for name in TRACKED_MODULES],
    }
