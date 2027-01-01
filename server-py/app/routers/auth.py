"""账号与权限接口: 登录 / 当前用户 / 用户管理 (仅管理员)"""
import logging

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .. import auth as auth_service
from .. import knowledge_base as kb

logger = logging.getLogger("server.auth")
router = APIRouter()


def _extract_token(authorization: str | None, x_auth_token: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    if x_auth_token:
        return x_auth_token.strip() or None
    return None


def get_optional_user(
    authorization: str | None = Header(default=None),
    x_auth_token: str | None = Header(default=None, alias="X-Auth-Token"),
) -> dict | None:
    """解析登录令牌: 未携带或无效时返回 None (不抛错, 供可选鉴权的接口使用)"""
    token = _extract_token(authorization, x_auth_token)
    if not token:
        return None
    return auth_service.verify_token(token)


def get_current_user(user: dict | None = Depends(get_optional_user)) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if not auth_service.is_admin(user):
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


class LoginRequest(BaseModel):
    username: str = ""
    password: str = ""


class UserCreateRequest(BaseModel):
    username: str = ""
    password: str = ""
    displayName: str | None = None
    role: str = "user"


class UserUpdateRequest(BaseModel):
    displayName: str | None = None
    password: str | None = None
    role: str | None = None
    enabled: bool | None = None


@router.post("/api/auth/login")
async def login(body: LoginRequest):
    """账号密码登录, 返回访问令牌与用户信息"""
    try:
        result = await run_in_threadpool(auth_service.authenticate, body.username, body.password)
    except auth_service.AuthError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    if not result:
        raise HTTPException(status_code=401, detail="用户名或密码错误，请重新输入")
    logger.info("[Auth] 用户登录: %s (%s)", result["user"]["username"], result["user"]["role"])
    return result


@router.get("/api/auth/me")
async def me(user: dict = Depends(get_current_user)):
    """当前登录用户信息 (用于恢复登录态 / 校验令牌)"""
    return {"user": user}


@router.post("/api/auth/logout")
async def logout(user: dict | None = Depends(get_optional_user)):
    """退出登录 (令牌为无状态签名, 客户端丢弃令牌即可)"""
    if user:
        logger.info("[Auth] 用户退出: %s", user.get("username"))
    return {"ok": True}


@router.get("/api/auth/users")
async def list_users(_admin: dict = Depends(require_admin)):
    """全部用户列表 (仅管理员)"""
    users = await run_in_threadpool(auth_service.list_users)
    return {"users": users, "total": len(users)}


@router.post("/api/auth/users", status_code=201)
async def create_user(body: UserCreateRequest, _admin: dict = Depends(require_admin)):
    """新建用户 (仅管理员)"""
    try:
        user = await run_in_threadpool(
            auth_service.create_user, body.username, body.password, body.displayName, body.role
        )
    except auth_service.AuthError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    logger.info("[Auth] 新建用户: %s (%s)", user["username"], user["role"])
    return {"user": user}


@router.put("/api/auth/users/{username}")
async def update_user(
    username: str,
    body: UserUpdateRequest,
    admin: dict = Depends(require_admin),
):
    """修改用户资料 / 重置密码 / 调整角色 / 启用停用 (仅管理员)"""
    try:
        user = await run_in_threadpool(
            auth_service.update_user,
            username,
            display_name=body.displayName,
            password=body.password or None,
            role=body.role,
            enabled=body.enabled,
            actor=admin.get("username"),
        )
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error).strip("'")) from error
    except auth_service.AuthError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"user": user}


@router.delete("/api/auth/users/{username}")
async def delete_user(username: str, admin: dict = Depends(require_admin)):
    """删除用户 (仅管理员), 同时移除该用户在知识库文档上的授权记录"""
    try:
        deleted = await run_in_threadpool(auth_service.delete_user, username, admin.get("username"))
    except auth_service.AuthError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if not deleted:
        raise HTTPException(status_code=404, detail="用户不存在")
    try:
        await run_in_threadpool(kb.remove_user_permissions, username)
    except Exception as error:  # noqa: BLE001
        logger.warning("[Auth] 清理已删除用户的知识库授权失败 (%s): %s", username, error)
    return {"ok": True, "username": username}
