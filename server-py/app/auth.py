"""用户账号与登录鉴权 (真实后端账号体系)。

- 用户数据持久化在本地 JSON (默认 %LOCALAPPDATA%/duyi-figma-make/auth/users.json, 可用 AUTH_DIR 覆盖)
- 密码使用 PBKDF2-HMAC-SHA256 加盐哈希保存, 不保存明文
- 登录成功后签发 HMAC-SHA256 签名令牌 (无状态, 服务重启后仍然有效)
- 角色: admin (管理员) / user (普通用户)
- 首次初始化自动创建内置管理员 admin / 123456 (可用 AUTH_ADMIN_PASSWORD 覆盖初始密码)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

ROLES = ("admin", "user")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff.-]{2,32}$")
PASSWORD_MIN_LENGTH = 6
PASSWORD_MAX_LENGTH = 128
TOKEN_VERSION = "v1"
TOKEN_TTL_SECONDS = int(os.getenv("AUTH_TOKEN_TTL_SECONDS", str(7 * 24 * 3600)))
PBKDF2_ITERATIONS = 120_000

_lock = threading.RLock()
_secret_cache: dict[str, bytes] = {}


class AuthError(ValueError):
    """账号/权限相关业务错误 (message 直接展示给用户)"""


def _auth_dir() -> Path:
    override = os.getenv("AUTH_DIR")
    if override:
        d = Path(override)
    else:
        root = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
        d = Path(root) / "duyi-figma-make" / "auth"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _users_path() -> Path:
    return _auth_dir() / "users.json"


def _secret_path() -> Path:
    return _auth_dir() / "secret.key"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _secret() -> bytes:
    path = _secret_path()
    key = str(path)
    if key in _secret_cache:
        return _secret_cache[key]
    with _lock:
        if key in _secret_cache:
            return _secret_cache[key]
        if path.exists():
            raw = path.read_text(encoding="utf-8").strip()
            secret = raw.encode("utf-8") if raw else secrets.token_bytes(32)
        else:
            secret = secrets.token_bytes(32)
            path.write_text(secret.hex(), encoding="utf-8")
        _secret_cache[key] = secret
        return secret


# ---------------------------------------------------------------------------
# 密码哈希 / 令牌
# ---------------------------------------------------------------------------

def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = (stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _issue_token(username: str) -> str:
    now = int(time.time())
    payload = {"u": username, "iat": now, "exp": now + TOKEN_TTL_SECONDS}
    body = _b64encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signing_input = f"{TOKEN_VERSION}.{body}".encode("ascii")
    sig = _b64encode(hmac.new(_secret(), signing_input, hashlib.sha256).digest())
    return f"{TOKEN_VERSION}.{body}.{sig}"


def _decode_token(token: str) -> dict[str, Any] | None:
    try:
        version, body, sig = (token or "").strip().split(".")
        if version != TOKEN_VERSION:
            return None
        expected = _b64encode(
            hmac.new(_secret(), f"{version}.{body}".encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_b64decode(body))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        username = str(payload.get("u") or "")
        return {"username": username} if username else None
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


# ---------------------------------------------------------------------------
# 存储
# ---------------------------------------------------------------------------

def _read_users() -> list[dict[str, Any]]:
    path = _users_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    users = data.get("users") if isinstance(data, dict) else data
    return [u for u in users if isinstance(u, dict) and u.get("username")] if isinstance(users, list) else []


def _write_users(users: list[dict[str, Any]]) -> None:
    path = _users_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"users": users}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _public_user(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "username": str(record.get("username") or ""),
        "displayName": str(record.get("displayName") or record.get("username") or ""),
        "role": record.get("role") if record.get("role") in ROLES else "user",
        "enabled": bool(record.get("enabled", True)),
        "createdAt": int(record.get("createdAt") or 0),
        "updatedAt": int(record.get("updatedAt") or 0),
    }


def _ensure_seeded_locked() -> list[dict[str, Any]]:
    users = _read_users()
    if users:
        return users
    now = _now_ms()
    admin_password = os.getenv("AUTH_ADMIN_PASSWORD") or "123456"
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    admin_name = os.getenv("AUTH_ADMIN_USERNAME") or "admin"
    users = [{
        "username": admin_name,
        "displayName": "管理员",
        "passwordHash": _hash_password(admin_password),
        "role": "admin",
        "enabled": True,
        "createdAt": now,
        "updatedAt": now,
    }]
    _write_users(users)
    return users


def ensure_seeded() -> list[dict[str, Any]]:
    with _lock:
        return _ensure_seeded_locked()


# ---------------------------------------------------------------------------
# 业务操作
# ---------------------------------------------------------------------------

def validate_username(username: str) -> str:
    name = (username or "").strip()
    if not USERNAME_RE.match(name):
        raise AuthError("用户名需为 2~32 位中文、字母、数字、下划线、点或短横线")
    return name


def validate_password(password: str) -> str:
    value = password or ""
    if len(value) < PASSWORD_MIN_LENGTH:
        raise AuthError(f"密码长度不能少于 {PASSWORD_MIN_LENGTH} 位")
    if len(value) > PASSWORD_MAX_LENGTH:
        raise AuthError(f"密码长度不能超过 {PASSWORD_MAX_LENGTH} 位")
    return value


def list_users() -> list[dict[str, Any]]:
    with _lock:
        users = _ensure_seeded_locked()
    return [_public_user(u) for u in users]


def get_user(username: str) -> dict[str, Any] | None:
    with _lock:
        for record in _ensure_seeded_locked():
            if record.get("username") == username:
                return _public_user(record)
    return None


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    """校验账号密码, 成功返回 {token, user}"""
    name = (username or "").strip()
    if not name or not password:
        return None
    with _lock:
        users = _ensure_seeded_locked()
        for record in users:
            if record.get("username") != name:
                continue
            if not record.get("enabled", True):
                raise AuthError("该账号已被停用，请联系管理员")
            if not _verify_password(password, str(record.get("passwordHash") or "")):
                return None
            return {"token": _issue_token(name), "user": _public_user(record)}
    return None


def verify_token(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    decoded = _decode_token(token)
    if not decoded:
        return None
    with _lock:
        for record in _ensure_seeded_locked():
            if record.get("username") == decoded["username"]:
                if not record.get("enabled", True):
                    return None
                return _public_user(record)
    return None


def is_admin(user: dict[str, Any] | None) -> bool:
    return bool(user and user.get("role") == "admin")


def _active_admin_count(users: list[dict[str, Any]]) -> int:
    return sum(
        1 for u in users
        if u.get("role") == "admin" and u.get("enabled", True)
    )


def create_user(
    username: str,
    password: str,
    display_name: str | None = None,
    role: str = "user",
) -> dict[str, Any]:
    name = validate_username(username)
    pwd = validate_password(password)
    role_value = role if role in ROLES else "user"
    display = (display_name or "").strip()[:40] or name
    with _lock:
        users = _ensure_seeded_locked()
        if any(u.get("username") == name for u in users):
            raise AuthError("用户名已存在")
        now = _now_ms()
        record = {
            "username": name,
            "displayName": display,
            "passwordHash": _hash_password(pwd),
            "role": role_value,
            "enabled": True,
            "createdAt": now,
            "updatedAt": now,
        }
        users.append(record)
        _write_users(users)
        return _public_user(record)


def update_user(
    username: str,
    *,
    display_name: str | None = None,
    password: str | None = None,
    role: str | None = None,
    enabled: bool | None = None,
    actor: str | None = None,
) -> dict[str, Any]:
    with _lock:
        users = _ensure_seeded_locked()
        record = next((u for u in users if u.get("username") == username), None)
        if record is None:
            raise KeyError("用户不存在")
        new_role = role if role in ROLES else record.get("role", "user")
        new_enabled = bool(record.get("enabled", True)) if enabled is None else bool(enabled)
        if record.get("role") == "admin" and record.get("enabled", True):
            losing_admin = new_role != "admin" or not new_enabled
            if losing_admin and _active_admin_count(users) <= 1:
                raise AuthError("至少需要保留一名启用中的管理员")
        if actor and actor == username and not new_enabled:
            raise AuthError("不能停用当前登录的账号")
        if actor and actor == username and new_role != "admin":
            raise AuthError("不能取消当前登录账号的管理员身份")
        if display_name is not None:
            display = display_name.strip()[:40]
            if display:
                record["displayName"] = display
        if password:
            record["passwordHash"] = _hash_password(validate_password(password))
        record["role"] = new_role
        record["enabled"] = new_enabled
        record["updatedAt"] = _now_ms()
        _write_users(users)
        return _public_user(record)


def delete_user(username: str, actor: str | None = None) -> bool:
    with _lock:
        users = _ensure_seeded_locked()
        record = next((u for u in users if u.get("username") == username), None)
        if record is None:
            return False
        if actor and actor == username:
            raise AuthError("不能删除当前登录的账号")
        if record.get("role") == "admin" and record.get("enabled", True) and _active_admin_count(users) <= 1:
            raise AuthError("至少需要保留一名启用中的管理员")
        users = [u for u in users if u.get("username") != username]
        _write_users(users)
        return True
