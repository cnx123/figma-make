"""对话历史 API: 列表 / 详情 / 保存(新建或更新) / 删除"""
import logging

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..conversation_store import (
    delete_conversation,
    get_conversation,
    list_conversations,
    save_conversation,
    valid_id,
)

logger = logging.getLogger("server.conversations")
router = APIRouter()


class SaveConversationRequest(BaseModel):
    title: str | None = None
    projectId: str | None = None
    projectName: str | None = None
    currentVersion: int | None = 0
    currentFlow: str | None = None
    messages: list[dict] = Field(default_factory=list)
    messageThoughts: dict = Field(default_factory=dict)
    versions: list[dict] = Field(default_factory=list)
    files: dict[str, str] | None = None


def _check_id(conv_id: str) -> None:
    if not valid_id(conv_id):
        raise HTTPException(status_code=400, detail="非法的对话 ID")


@router.get("/api/conversations")
async def list_conversations_api() -> dict:
    return {"conversations": list_conversations()}


@router.get("/api/conversations/{conv_id}")
async def get_conversation_api(conv_id: str) -> dict:
    _check_id(conv_id)
    record = get_conversation(conv_id)
    if not record:
        raise HTTPException(status_code=404, detail="对话不存在")
    return record


@router.put("/api/conversations/{conv_id}")
async def save_conversation_api(conv_id: str, body: SaveConversationRequest) -> dict:
    _check_id(conv_id)
    summary = save_conversation(conv_id, body.model_dump())
    logger.info("💾 对话已保存: %s (%d 条消息)", conv_id, summary.get("messageCount") or 0)
    return {"ok": True, "conversation": summary}


@router.delete("/api/conversations/{conv_id}")
async def delete_conversation_api(conv_id: str) -> dict:
    _check_id(conv_id)
    deleted = delete_conversation(conv_id)
    logger.info("🗑️ 对话历史已删除: %s (deleted=%s)", conv_id, deleted)
    return {"ok": True, "deleted": deleted}