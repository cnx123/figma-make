"""技能接口: 列表 / 新建自定义技能 / 编辑 / 删除"""
import logging

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .. import skills as skill_store

logger = logging.getLogger("server.skills_api")
router = APIRouter()


class SkillCreateRequest(BaseModel):
    name: str = ""
    description: str = ""
    prompt: str = ""
    icon: str | None = None


class SkillUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    prompt: str | None = None
    icon: str | None = None


@router.get("/api/skills")
async def list_skills():
    """全部技能 (内置 + 自定义)"""
    items = await run_in_threadpool(skill_store.list_skills)
    return {"skills": items, "total": len(items)}


@router.post("/api/skills", status_code=201)
async def create_skill(body: SkillCreateRequest):
    """新建自定义技能"""
    try:
        skill = await run_in_threadpool(
            skill_store.create_skill, body.name, body.description, body.prompt, body.icon
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"skill": skill}


@router.put("/api/skills/{skill_id}")
async def update_skill(skill_id: str, body: SkillUpdateRequest):
    """编辑自定义技能 (内置技能不可修改)"""
    try:
        skill = await run_in_threadpool(
            skill_store.update_skill, skill_id, body.name, body.description, body.prompt, body.icon
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error).strip("'")) from error
    return {"skill": skill}


@router.delete("/api/skills/{skill_id}")
async def delete_skill(skill_id: str):
    """删除自定义技能 (内置技能不可删除)"""
    try:
        deleted = await run_in_threadpool(skill_store.delete_skill, skill_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    if not deleted:
        raise HTTPException(status_code=404, detail="技能不存在或已被删除")
    return {"ok": True, "id": skill_id}