"""技能 (Skill): 提前封装好的专业流程提示词, 选中后注入各工作流的提示词中反复复用。

实现方式参考豆包技能:
- 每个技能是一份 Markdown (SKILL.md): 顶部 frontmatter 写 name / title / description / icon, 正文是完整流程说明
- 内置技能: server-py/skills/<id>/SKILL.md (随项目分发, 只读)
- 自定义技能: 用户数据目录 %LOCALAPPDATA%/duyi-figma-make/skills/<id>.json (不进项目目录, 可新建 / 编辑 / 删除)

用户在聊天框点击「技能」选择后, 前端把 skillIds 传给 /api/chat,
由 build_skill_prompt() 拼成专业流程提示词块, 注入需求分析 / 规划 / 代码生成 / 修改 / 验收的提示词中。
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from pathlib import Path

logger = logging.getLogger("server.skills")

BASE_DIR = Path(__file__).resolve().parent.parent  # server-py/
BUILTIN_SKILLS_DIR = BASE_DIR / "skills"

ID_REGEX = re.compile(r"^[\w.-]{1,80}$")
MAX_NAME_LEN = 40
MAX_DESCRIPTION_LEN = 200
MAX_PROMPT_LEN = 20000
# 单个技能注入提示词时的最大长度, 防止超长自定义技能撑爆上下文
MAX_INJECT_PROMPT_LEN = 8000
DEFAULT_ICON = "Sparkles"


def _now_ms() -> int:
    return int(time.time() * 1000)


def valid_skill_id(skill_id: str | None) -> bool:
    return bool(skill_id and ID_REGEX.match(skill_id))


# ==================== 内置技能 (SKILL.md) ====================

def _parse_skill_markdown(text: str) -> tuple[dict[str, str], str]:
    """解析 SKILL.md: 顶部 --- frontmatter (key: value) + 正文"""
    meta: dict[str, str] = {}
    body = text.replace("\r\n", "\n").strip()
    if body.startswith("---"):
        end = body.find("\n---", 3)
        if end != -1:
            header = body[3:end].strip("\n")
            body = body[end + 4:].lstrip("\n")
            for line in header.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or ":" not in line:
                    continue
                key, value = line.split(":", 1)
                meta[key.strip()] = value.strip().strip('"').strip("'")
    return meta, body.strip()


def _load_builtin_skills() -> list[dict]:
    if not BUILTIN_SKILLS_DIR.is_dir():
        return []
    loaded: list[tuple[int, str, dict]] = []
    for path in sorted(BUILTIN_SKILLS_DIR.glob("*/SKILL.md")):
        try:
            meta, body = _parse_skill_markdown(path.read_text(encoding="utf-8"))
        except OSError as error:
            logger.warning("[Skills] 读取内置技能失败 %s: %s", path, error)
            continue
        skill_id = meta.get("name") or path.parent.name
        if not body:
            continue
        try:
            order = int(meta.get("order") or 100)
        except ValueError:
            order = 100
        loaded.append((order, skill_id, {
            "id": skill_id,
            "name": meta.get("title") or skill_id,
            "description": meta.get("description") or "",
            "icon": meta.get("icon") or DEFAULT_ICON,
            "prompt": body,
            "builtin": True,
            "createdAt": 0,
            "updatedAt": 0,
        }))
    loaded.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in loaded]


# ==================== 自定义技能 (用户数据目录 JSON) ====================

def _custom_dir() -> Path:
    root = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(root) / "duyi-figma-make" / "skills"


def _custom_path(skill_id: str) -> Path:
    return _custom_dir() / f"{skill_id}.json"


def _load_custom_skills() -> list[dict]:
    directory = _custom_dir()
    if not directory.is_dir():
        return []
    items: list[dict] = []
    for path in directory.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            logger.warning("[Skills] 读取自定义技能失败 %s: %s", path, error)
            continue
        if not isinstance(data, dict) or not valid_skill_id(str(data.get("id") or "")):
            continue
        items.append({
            "id": str(data["id"]),
            "name": str(data.get("name") or "未命名技能"),
            "description": str(data.get("description") or ""),
            "icon": str(data.get("icon") or DEFAULT_ICON),
            "prompt": str(data.get("prompt") or ""),
            "builtin": False,
            "createdAt": int(data.get("createdAt") or 0),
            "updatedAt": int(data.get("updatedAt") or 0),
        })
    items.sort(key=lambda item: item.get("updatedAt") or 0, reverse=True)
    return items


def _write_custom_skill(skill: dict) -> None:
    directory = _custom_dir()
    directory.mkdir(parents=True, exist_ok=True)
    _custom_path(skill["id"]).write_text(
        json.dumps(skill, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _clean_text(value: object, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _validate_payload(name: str, description: str, prompt: str) -> tuple[str, str, str]:
    name = _clean_text(name, MAX_NAME_LEN + 1)
    description = _clean_text(description, MAX_DESCRIPTION_LEN + 1)
    prompt = str(prompt or "").replace("\r\n", "\n").strip()
    if not name:
        raise ValueError("技能名称不能为空")
    if len(name) > MAX_NAME_LEN:
        raise ValueError(f"技能名称不能超过 {MAX_NAME_LEN} 个字符")
    if len(description) > MAX_DESCRIPTION_LEN:
        raise ValueError(f"技能描述不能超过 {MAX_DESCRIPTION_LEN} 个字符")
    if not prompt:
        raise ValueError("技能提示词不能为空")
    if len(prompt) > MAX_PROMPT_LEN:
        raise ValueError(f"技能提示词不能超过 {MAX_PROMPT_LEN} 个字符")
    return name, description, prompt


# ==================== 对外接口 ====================

def list_skills() -> list[dict]:
    """全部技能: 内置在前 (固定顺序), 自定义在后 (最近更新优先)"""
    return [*_load_builtin_skills(), *_load_custom_skills()]


def get_skill(skill_id: str) -> dict | None:
    if not valid_skill_id(skill_id):
        return None
    for skill in list_skills():
        if skill["id"] == skill_id:
            return skill
    return None


def get_skills(skill_ids: list[str]) -> list[dict]:
    wanted: list[str] = []
    for raw in skill_ids or []:
        sid = str(raw or "").strip()
        if sid and sid not in wanted:
            wanted.append(sid)
    if not wanted:
        return []
    by_id = {skill["id"]: skill for skill in list_skills()}
    return [by_id[sid] for sid in wanted if sid in by_id]


def create_skill(
    name: str,
    description: str = "",
    prompt: str = "",
    icon: str | None = None,
) -> dict:
    name, description, prompt = _validate_payload(name, description, prompt)
    now = _now_ms()
    skill = {
        "id": f"custom-{uuid.uuid4().hex[:10]}",
        "name": name,
        "description": description,
        "icon": _clean_text(icon, 40) or DEFAULT_ICON,
        "prompt": prompt,
        "builtin": False,
        "createdAt": now,
        "updatedAt": now,
    }
    _write_custom_skill(skill)
    logger.info("✨ [Skills] 新建自定义技能: %s (%s)", skill["name"], skill["id"])
    return skill


def update_skill(
    skill_id: str,
    name: str | None = None,
    description: str | None = None,
    prompt: str | None = None,
    icon: str | None = None,
) -> dict:
    if not valid_skill_id(skill_id):
        raise ValueError("非法的技能 ID")
    if any(skill["id"] == skill_id for skill in _load_builtin_skills()):
        raise PermissionError("内置技能不可修改，可以复制为自定义技能后再编辑")
    existing = next((s for s in _load_custom_skills() if s["id"] == skill_id), None)
    if existing is None:
        raise KeyError("技能不存在或已被删除")
    next_name, next_desc, next_prompt = _validate_payload(
        name if name is not None else existing["name"],
        description if description is not None else existing["description"],
        prompt if prompt is not None else existing["prompt"],
    )
    updated = {
        **existing,
        "name": next_name,
        "description": next_desc,
        "prompt": next_prompt,
        "icon": (_clean_text(icon, 40) or existing.get("icon") or DEFAULT_ICON) if icon is not None else existing.get("icon") or DEFAULT_ICON,
        "updatedAt": _now_ms(),
    }
    _write_custom_skill(updated)
    logger.info("✏️ [Skills] 更新自定义技能: %s (%s)", updated["name"], skill_id)
    return updated


def delete_skill(skill_id: str) -> bool:
    if not valid_skill_id(skill_id):
        raise ValueError("非法的技能 ID")
    if any(skill["id"] == skill_id for skill in _load_builtin_skills()):
        raise PermissionError("内置技能不可删除")
    path = _custom_path(skill_id)
    if not path.exists():
        return False
    path.unlink()
    logger.info("🗑️ [Skills] 删除自定义技能: %s", skill_id)
    return True


def build_skill_prompt(skill_ids: list[str] | None) -> str:
    """把选中的技能拼成注入各工作流提示词的专业流程块; 未选返回空字符串"""
    skills = get_skills(skill_ids or [])
    if not skills:
        return ""
    blocks: list[str] = []
    for skill in skills:
        body = skill["prompt"].strip()
        if len(body) > MAX_INJECT_PROMPT_LEN:
            body = body[:MAX_INJECT_PROMPT_LEN].rstrip() + "\n…（技能内容过长已截断）"
        blocks.append(f"### 技能：{skill['name']}\n技能说明：{skill['description'] or '无'}\n{body}")
    return (
        "\n\n【已启用的专业技能（必须严格按技能中的流程、规范与检查清单拆解并完成本次任务；"
        "与用户明确要求冲突时以用户要求为准，但技能里的结构、交互与质量要求仍需满足）】\n"
        + "\n\n---\n\n".join(blocks)
    )