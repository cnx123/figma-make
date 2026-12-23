"""POST /api/projects/delete — 删除整个项目

删除范围 (与前端「删除项目」按钮 / 重新创建项目对应):
1. 项目长期记忆文件 (%LOCALAPPDATA%\\duyi-figma-make\\memory\\<projectId>.json)
2. 三个 LangGraph 图里属于该项目的线程状态 (threadId = <projectId>-v<N>)
3. 该项目上传过的设计稿图片 (server-py/uploads 下对应的文件)
"""
import logging
import re

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import edit_flow, graph, mcp_flow
from ..config import UPLOAD_DIR
from ..memory_store import delete_memory

logger = logging.getLogger("server.project")
router = APIRouter()

PROJECT_ID_REGEX = re.compile(r"^[\w.-]+$")
SAFE_NAME_REGEX = re.compile(r"^[\w.-]+$")


class DeleteProjectRequest(BaseModel):
    projectId: str
    # 该项目聊天里引用过的图片 URL (如 /api/uploads/xxx.png), 一并清理本地文件
    uploadUrls: list[str] = Field(default_factory=list)


def _delete_thread_states(project_id: str) -> int:
    """删除项目中所有版本线程的 LangGraph 状态, 返回删除的线程数"""
    removed = 0
    agents = (
        getattr(graph, "traditional_agent", None),
        getattr(edit_flow, "edit_agent", None),
        getattr(mcp_flow, "mcp_agent", None),
    )
    for agent in agents:
        checkpointer = getattr(agent, "checkpointer", None)
        storage = getattr(checkpointer, "storage", None)
        if storage is None or not hasattr(checkpointer, "delete_thread"):
            continue
        thread_ids = [
            tid for tid in list(storage.keys())
            if isinstance(tid, str) and (tid == project_id or tid.startswith(f"{project_id}-v"))
        ]
        for tid in thread_ids:
            try:
                checkpointer.delete_thread(tid)
                removed += 1
            except Exception as error:  # noqa: BLE001
                logger.warning("[Project] 删除线程状态失败 %s: %s", tid, error)
    return removed


def _delete_uploads(upload_urls: list[str]) -> int:
    """删除属于该项目的上传图片 (只允许 uploads 目录下的单层文件名)"""
    removed = 0
    upload_root = UPLOAD_DIR.resolve()
    for url in upload_urls or []:
        name = str(url).split("?")[0].rsplit("/", 1)[-1]
        if not name or not SAFE_NAME_REGEX.match(name):
            continue
        target = (UPLOAD_DIR / name).resolve()
        if target.parent != upload_root:
            continue
        try:
            target.unlink()
            removed += 1
        except FileNotFoundError:
            continue
        except OSError as error:  # noqa: BLE001
            logger.warning("[Project] 删除上传文件失败 %s: %s", name, error)
    return removed


@router.post("/api/projects/delete")
async def delete_project(body: DeleteProjectRequest) -> dict:
    project_id = (body.projectId or "").strip()
    if not project_id or not PROJECT_ID_REGEX.match(project_id):
        raise HTTPException(status_code=400, detail="非法的项目 ID")

    memory_deleted = delete_memory(project_id)
    threads_deleted = _delete_thread_states(project_id)
    uploads_deleted = _delete_uploads(body.uploadUrls)

    logger.info(
        "🗑️ 项目已删除: %s (记忆=%s, 线程=%d, 上传图片=%d)",
        project_id, memory_deleted, threads_deleted, uploads_deleted,
    )
    return {
        "ok": True,
        "projectId": project_id,
        "memoryDeleted": memory_deleted,
        "threadsDeleted": threads_deleted,
        "uploadsDeleted": uploads_deleted,
    }