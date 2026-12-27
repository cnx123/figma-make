"""对话历史持久化: 每个对话一个 JSON 文件, 供「历史对话」列表 / 查看 / 继续编辑使用

存放位置与项目长期记忆一致 (在系统用户数据目录, 不进项目目录):
    Windows: %LOCALAPPDATA%\\duyi-figma-make\\conversations
    其它:    ~/.local/share/duyi-figma-make/conversations
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

logger = logging.getLogger("server.conversations")

MAX_CONVERSATIONS = 200
PREVIEW_LEN = 60
TITLE_LEN = 30
ID_REGEX = re.compile(r"^[\w.-]{1,80}$")


def _base_dir() -> Path:
    root = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(root) / "duyi-figma-make" / "conversations"


def _path(conv_id: str) -> Path:
    return _base_dir() / f"{conv_id}.json"


def valid_id(conv_id: str | None) -> bool:
    return bool(conv_id and ID_REGEX.match(conv_id))


def _now_ms() -> int:
    return int(time.time() * 1000)


def _snippet(value: object, limit: int) -> str:
    text = value.strip() if isinstance(value, str) else ""
    text = re.sub(r"\s+", " ", text)
    if not text:
        return ""
    return text[:limit] + ("…" if len(text) > limit else "")


def _derive_title(messages: list | None) -> str:
    """对话标题取第一条用户消息 (只有图片时用「设计稿生成」)"""
    for message in messages or []:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        snippet = _snippet(message.get("content"), TITLE_LEN)
        if snippet:
            return snippet
        if message.get("attachments"):
            return "设计稿生成"
    return "新对话"


def _derive_preview(messages: list | None) -> str:
    """列表里的摘要: 最后一条有文字的消息"""
    for message in reversed(messages or []):
        if not isinstance(message, dict):
            continue
        snippet = _snippet(message.get("content"), PREVIEW_LEN)
        if snippet:
            return snippet
    return ""


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(record: dict) -> None:
    path = _path(record["id"])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError as error:  # noqa: BLE001
        logger.warning("[Conversations] 写入失败 %s: %s", record.get("id"), error)


def _summary(record: dict) -> dict:
    messages = record.get("messages") if isinstance(record.get("messages"), list) else []
    return {
        "id": record.get("id"),
        "title": record.get("title") or "新对话",
        "createdAt": record.get("createdAt") or 0,
        "updatedAt": record.get("updatedAt") or 0,
        "messageCount": len(messages),
        "preview": _derive_preview(messages),
        "projectName": record.get("projectName") or "未命名项目",
        "hasFiles": bool(record.get("files")),
    }


def _prune() -> None:
    """超出上限时删除最久未更新的对话"""
    base = _base_dir()
    records: list[tuple[int, Path]] = []
    for path in base.glob("*.json"):
        record = _read(path)
        if not record:
            continue
        records.append((int(record.get("updatedAt") or 0), path))
    if len(records) <= MAX_CONVERSATIONS:
        return
    records.sort(key=lambda item: item[0])
    for _, path in records[: len(records) - MAX_CONVERSATIONS]:
        try:
            path.unlink()
        except OSError:
            continue


def list_conversations() -> list[dict]:
    base = _base_dir()
    if not base.exists():
        return []
    items: list[dict] = []
    for path in base.glob("*.json"):
        record = _read(path)
        if not record or not record.get("id") or not record.get("messages"):
            continue
        items.append(_summary(record))
    items.sort(key=lambda item: item.get("updatedAt") or 0, reverse=True)
    return items[:MAX_CONVERSATIONS]


def get_conversation(conv_id: str) -> dict | None:
    if not valid_id(conv_id):
        return None
    return _read(_path(conv_id))


def _normalize_skills(value: object) -> list[dict] | None:
    """规范化对话选中的技能: 只保留 skillId 非空的 {skillId, skillName}; 非列表返回 None"""
    if not isinstance(value, list):
        return None
    skills: list[dict] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        skill_id = item.get("skillId")
        if not isinstance(skill_id, str) or not skill_id.strip() or skill_id in seen:
            continue
        seen.add(skill_id)
        name = item.get("skillName")
        skills.append({
            "skillId": skill_id.strip(),
            "skillName": name if isinstance(name, str) else "",
        })
    return skills


def save_conversation(conv_id: str, payload: dict) -> dict:
    existing = get_conversation(conv_id) or {}
    messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
    title = _snippet(payload.get("title"), 60) or existing.get("title") or _derive_title(messages)
    if title == "新对话":
        title = _derive_title(messages)
    now = _now_ms()
    selected_skills = _normalize_skills(payload.get("selectedSkills"))
    if selected_skills is None:
        # 旧客户端未带该字段时保留已有值, 避免误清空
        selected_skills = _normalize_skills(existing.get("selectedSkills")) or []
    record = {
        "id": conv_id,
        "title": title[:60],
        "createdAt": existing.get("createdAt") or payload.get("createdAt") or now,
        "updatedAt": now,
        "projectId": payload.get("projectId") or existing.get("projectId") or conv_id,
        "projectName": payload.get("projectName") or existing.get("projectName") or "未命名项目",
        "currentVersion": int(payload.get("currentVersion") or 0),
        "currentFlow": payload.get("currentFlow"),
        "messages": messages,
        "messageThoughts": payload.get("messageThoughts")
        if isinstance(payload.get("messageThoughts"), dict) else {},
        "versions": payload.get("versions") if isinstance(payload.get("versions"), list) else [],
        "files": payload.get("files") if isinstance(payload.get("files"), dict) else None,
        "selectedSkills": selected_skills,
    }
    _write(record)
    _prune()
    return _summary(record)


def delete_conversation(conv_id: str) -> bool:
    if not valid_id(conv_id):
        return False
    try:
        _path(conv_id).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as error:  # noqa: BLE001
        logger.warning("[Conversations] 删除失败 %s: %s", conv_id, error)
        return False