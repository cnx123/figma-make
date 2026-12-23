"""项目长期记忆: 跨轮次保存用户偏好与设计决策

存放位置在系统用户数据目录 (不进项目目录), 避免写文件触发 uvicorn --reload:
    Windows: %LOCALAPPDATA%\\duyi-figma-make\\memory
    其它:    ~/.local/share/duyi-figma-make/memory
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path

logger = logging.getLogger("server.memory")

MAX_NOTES = 30


def _base_dir() -> Path:
    root = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(root) / "duyi-figma-make" / "memory"


def _path(key: str) -> Path:
    safe = re.sub(r"[^\w.-]", "_", key).strip("_") or "default"
    return _base_dir() / f"{safe[:80]}.json"


def load_memory(key: str | None) -> list[str]:
    if not key:
        return []
    path = _path(key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    notes = data.get("notes")
    return [n for n in notes if isinstance(n, str) and n.strip()][:MAX_NOTES] if isinstance(notes, list) else []


def delete_memory(key: str | None) -> bool:
    """删除某个项目的长期记忆文件, 返回是否真的删除了文件"""
    if not key:
        return False
    path = _path(key)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as error:  # noqa: BLE001
        logger.warning("[Memory] 删除失败: %s", error)
        return False


def merge_memory(key: str | None, notes: list[str] | None) -> list[str]:
    """合并新的记忆点 (去重、保序、限长), 返回合并后的完整记忆"""
    if not key:
        return []
    current = load_memory(key)
    for note in notes or []:
        text = (note or "").strip()
        if not text or text in current:
            continue
        current.append(text)
    current = current[-MAX_NOTES:]
    try:
        path = _path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"key": key, "notes": current, "updatedAt": int(time.time())},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError as error:  # noqa: BLE001
        logger.warning("[Memory] 写入失败: %s", error)
    return current
