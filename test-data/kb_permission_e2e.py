# -*- coding: utf-8 -*-
"""隔离测试实例 (7099) 上的知识库权限全链路验证。"""
from __future__ import annotations

import json
import sys

import requests

BASE = "http://127.0.0.1:7099"
SFX = sys.argv[1]
ALICE = f"alice_{SFX}"
BOB = f"bob_{SFX}"
DOC_A = "doc-test-aaaa1111"
DOC_B = "doc-test-bbbb2222"

session = requests.Session()
session.trust_env = False

passed = 0
failed = 0


def check(name: str, cond: bool, detail: object = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS  {name}")
    else:
        failed += 1
        print(f"FAIL  {name}  -> {detail}")


def req(method: str, path: str, token: str | None = None, body: dict | None = None, **kw):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return session.request(method, BASE + path, headers=headers, json=body, timeout=30, **kw)


def login(username: str, password: str):
    r = req("POST", "/api/auth/login", body={"username": username, "password": password})
    return r


def chat_status(token: str | None, doc_ids: list[str]):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {
        "messages": [{"role": "user", "content": "公司年假怎么规定？"}],
        "threadId": "perm-test",
        "knowledgeDocIds": doc_ids,
        "knowledgeDocNames": ["测试文档.docx"] * len(doc_ids),
    }
    r = requests.post(BASE + "/api/chat", headers=headers, json=payload, stream=True, timeout=30)
    status = r.status_code
    text = ""
    if status != 200:
        text = r.text
    r.close()
    return status, text


# 1. 管理员登录
r = login("admin", "123456")
check("管理员 admin/123456 登录成功", r.status_code == 200 and r.json()["user"]["role"] == "admin", r.text)
admin = r.json()["token"]

# 2. 创建普通用户
for name in (ALICE, BOB):
    r = req("POST", "/api/auth/users", admin, {"username": name, "password": "pass1234", "displayName": name, "role": "user"})
    check(f"管理员创建用户 {name}", r.status_code == 201 and r.json()["user"]["role"] == "user", r.text)

r = req("POST", "/api/auth/users", admin, {"username": ALICE, "password": "pass1234"})
check("重复用户名创建被拒绝 (400)", r.status_code == 400, r.text)
r = req("POST", "/api/auth/users", admin, {"username": "x", "password": "pass1234"})
check("非法用户名被拒绝 (400)", r.status_code == 400, r.text)
r = req("POST", "/api/auth/users", admin, {"username": f"short_{SFX}", "password": "123"})
check("过短密码被拒绝 (400)", r.status_code == 400, r.text)

# 3. 普通用户登录
r = login(ALICE, "pass1234")
check("普通用户登录成功", r.status_code == 200 and r.json()["user"]["role"] == "user", r.text)
alice = r.json()["token"]
r = login(BOB, "pass1234")
bob = r.json()["token"]

# 4. 未授权时普通用户看不到任何文档, 检索被拒绝; 管理员能看到全部
r = req("GET", "/api/knowledge/documents", alice)
docs = r.json().get("documents", [])
check("未授权普通用户文档列表为空", r.status_code == 200 and docs == [], r.text)
r = req("GET", "/api/knowledge/documents", admin)
check("管理员可看到全部 2 个文档并带权限配置",
      r.status_code == 200 and len(r.json()["documents"]) == 2
      and all(d.get("access", {}).get("mode") == "restricted" for d in r.json()["documents"]), r.text)

# 5. 普通用户越权管理接口全部 403
for method, path, body, label in [
    ("GET", "/api/auth/users", None, "查看用户列表"),
    ("POST", "/api/auth/users", {"username": "hack", "password": "pass1234"}, "新建用户"),
    ("GET", "/api/knowledge/jobs", None, "查看入库任务"),
    ("POST", "/api/knowledge/reindex", None, "重建索引"),
    ("PUT", f"/api/knowledge/documents/{DOC_A}/permissions", {"mode": "public", "allowedUsers": []}, "修改文档权限"),
    ("DELETE", f"/api/knowledge/documents/{DOC_A}", None, "删除文档"),
]:
    r = req(method, path, alice, body)
    check(f"普通用户禁止{label} (403)", r.status_code == 403, f"{r.status_code} {r.text}")
r = req("POST", "/api/knowledge/documents", alice, files={"file": ("a.docx", b"x")})
check("普通用户禁止上传文档 (403)", r.status_code == 403, f"{r.status_code} {r.text}")

# 6. 检索鉴权: 未登录 401; 未授权 403
status, text = chat_status(None, [DOC_A])
check("未登录检索知识库被拒绝 (401)", status == 401, f"{status} {text}")
status, text = chat_status(alice, [DOC_A])
check("未授权用户检索知识库被拒绝 (403)", status == 403 and "权限" in text, f"{status} {text}")

# 7. 管理员授权 alice 访问文档 A
r = req("PUT", f"/api/knowledge/documents/{DOC_A}/permissions", admin,
        {"mode": "restricted", "allowedUsers": [ALICE]})
check("管理员授权 alice 访问文档 A", r.status_code == 200 and r.json()["access"]["allowedUsers"] == [ALICE], r.text)

r = req("GET", "/api/knowledge/documents", alice)
docs = r.json().get("documents", [])
check("alice 仅能看到已授权的文档 A",
      r.status_code == 200 and [d["id"] for d in docs] == [DOC_A]
      and docs[0]["access"] == {"mode": "restricted", "granted": True}, r.text)

status, text = chat_status(alice, [DOC_B])
check("alice 检索未授权文档 B 被拒绝 (403)", status == 403, f"{status} {text}")
status, text = chat_status(alice, [DOC_A, DOC_B])
check("alice 混选未授权文档被整体拒绝 (403)", status == 403, f"{status} {text}")
status, text = chat_status(alice, [DOC_A])
check("alice 检索已授权文档 A 通过鉴权 (200 SSE 流开始)", status == 200, f"{status} {text}")

status, text = chat_status(admin, [DOC_B])
check("管理员无需授权即可检索任意文档 (200 SSE 流开始)", status == 200, f"{status} {text}")

# 8. 文档 B 设为所有登录用户可访问
r = req("PUT", f"/api/knowledge/documents/{DOC_B}/permissions", admin,
        {"mode": "public", "allowedUsers": []})
check("文档 B 设为公开 (public)", r.status_code == 200 and r.json()["access"]["mode"] == "public", r.text)
r = req("GET", "/api/knowledge/documents", bob)
check("公开后 bob 能看到文档 B", r.status_code == 200 and [d["id"] for d in r.json()["documents"]] == [DOC_B], r.text)
status, text = chat_status(bob, [DOC_B])
check("bob 可检索公开文档 B (200)", status == 200, f"{status} {text}")
status, text = chat_status(bob, [DOC_A])
check("bob 仍不可检索未授权的私有文档 A (403)", status == 403, f"{status} {text}")

# 9. 参数校验
r = req("PUT", f"/api/knowledge/documents/{DOC_A}/permissions", admin,
        {"mode": "restricted", "allowedUsers": ["not_exist_user"]})
check("授权不存在的用户被拒绝 (400)", r.status_code == 400, r.text)
r = req("PUT", f"/api/knowledge/documents/{DOC_A}/permissions", admin,
        {"mode": "weird", "allowedUsers": []})
check("非法权限模式被拒绝 (400)", r.status_code == 400, r.text)
r = req("PUT", "/api/knowledge/documents/doc-nope-0000/permissions", admin,
        {"mode": "public", "allowedUsers": []})
check("不存在的文档返回 404", r.status_code == 404, r.text)

# 10. 多用户授权 + 删除用户后自动清理授权
r = req("PUT", f"/api/knowledge/documents/{DOC_A}/permissions", admin,
        {"mode": "restricted", "allowedUsers": [ALICE, BOB]})
check("同时授权 alice 与 bob", r.status_code == 200 and sorted(r.json()["access"]["allowedUsers"]) == sorted([ALICE, BOB]), r.text)
r = req("DELETE", f"/api/auth/users/{BOB}", admin)
check("管理员删除用户 bob", r.status_code == 200, r.text)
r = req("GET", "/api/knowledge/documents", admin)
doc_a = next(d for d in r.json()["documents"] if d["id"] == DOC_A)
check("删除 bob 后自动从文档授权名单移除", doc_a["access"]["allowedUsers"] == [ALICE], doc_a)
r = req("GET", "/api/auth/me", bob)
check("被删除用户的令牌立即失效 (401)", r.status_code == 401, f"{r.status_code} {r.text}")
r = req("DELETE", f"/api/auth/users/{BOB}", admin)
check("重复删除用户返回 404", r.status_code == 404, r.text)

# 11. 停用 / 启用账号
r = req("PUT", f"/api/auth/users/{ALICE}", admin, {"enabled": False})
check("管理员停用 alice", r.status_code == 200 and r.json()["user"]["enabled"] is False, r.text)
r = req("GET", "/api/auth/me", alice)
check("停用后已签发令牌失效 (401)", r.status_code == 401, f"{r.status_code} {r.text}")
r = login(ALICE, "pass1234")
check("停用账号无法登录 (403)", r.status_code == 403, r.text)
r = req("PUT", f"/api/auth/users/{ALICE}", admin, {"enabled": True})
check("管理员重新启用 alice", r.status_code == 200 and r.json()["user"]["enabled"] is True, r.text)
r = login(ALICE, "pass1234")
alice = r.json()["token"]

# 12. 保护规则
r = req("DELETE", "/api/auth/users/admin", admin)
check("不能删除当前登录账号 (400)", r.status_code == 400, r.text)
r = req("PUT", "/api/auth/users/admin", admin, {"role": "user"})
check("不能取消当前登录账号的管理员身份 (400)", r.status_code == 400, r.text)
r = req("PUT", f"/api/auth/users/{ALICE}", admin, {"password": "newpass99"})
check("管理员可重置密码", r.status_code == 200, r.text)
check("旧密码失效", login(ALICE, "pass1234").status_code == 401)
check("新密码可登录", login(ALICE, "newpass99").status_code == 200)

# 13. 退出登录
r = req("POST", "/api/auth/logout", admin)
check("退出登录接口正常", r.status_code == 200 and r.json().get("ok") is True, r.text)

print(f"\n总计: {passed} 通过, {failed} 失败")
sys.exit(0 if failed == 0 else 1)
