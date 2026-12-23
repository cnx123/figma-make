"""GET /api/template/:name — 返回 Sandpack 模板文件"""
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException

from ..config import TEMPLATE_DIR

logger = logging.getLogger("server.template")
router = APIRouter()


@router.get("/api/template/{name}")
async def get_template(name: str):
    # 兼容旧前端: react-ts 请求重定向到 vue3-ts 模板
    base = Path(TEMPLATE_DIR)
    if not base.exists():
        raise HTTPException(status_code=404, detail="Template directory not found")

    files: dict[str, dict[str, str]] = {}
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = "/" + path.relative_to(base).as_posix()
        files[rel] = {"code": path.read_text(encoding="utf-8")}
    return files