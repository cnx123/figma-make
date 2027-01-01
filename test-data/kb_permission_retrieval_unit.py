# -*- coding: utf-8 -*-
"""知识库检索节点权限兜底单元验证 (直接驱动 kb_retrieve_node, 不访问真实向量库/模型)。"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

tmp = tempfile.mkdtemp(prefix="fm-kb-unit-")
os.environ["KNOWLEDGE_DIR"] = tmp
os.environ.setdefault("KB_WORKER_SERVER", "")
os.environ.setdefault("KB_WORKER_TOKEN", "")

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server-py"))
from app import knowledge_base as kb  # noqa: E402
from app import knowledge_flow as kf  # noqa: E402

calls: list[dict] = []


def fake_hybrid_search(query, keywords=None, doc_id=None, top_k=12, query_vector=None, doc_ids=None):
    calls.append({"doc_ids": list(doc_ids or [])})
    return [{"docId": (doc_ids or ["?"])[0], "docName": "N", "chunkIndex": 0, "text": "t", "score": 0.9}]


kf.kb.hybrid_search = fake_hybrid_search

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print("PASS ", name)
    else:
        failed += 1
        print("FAIL ", name, "->", detail)


def run(state):
    calls.clear()
    return asyncio.run(kf.kb_retrieve_node(state))


# 1. 授权列表只包含 a: 即使请求了 a+b, 也只检索 a
out = run({"docIds": ["doc-a", "doc-b"], "docNames": ["A", "B"], "authorizedDocIds": ["doc-a"],
           "queryVector": [0.0], "question": "q", "expandedQuery": "q", "keywords": []})
check("只检索已授权文档 A (过滤掉未授权的 B)", calls and calls[0]["doc_ids"] == ["doc-a"], calls)
check("返回结果与过滤后的 docIds 一致", out["kbRetrieve"]["docIds"] == ["doc-a"] and len(out["candidates"]) == 1, out)

# 2. 只授权了 b
out = run({"docIds": ["doc-a", "doc-b"], "docNames": ["A", "B"], "authorizedDocIds": ["doc-b"],
           "queryVector": [0.0], "question": "q", "expandedQuery": "q", "keywords": []})
check("授权 B 时只检索 B", calls and calls[0]["doc_ids"] == ["doc-b"], calls)

# 3. 授权列表为空: 绝不调用检索 (不会回退成全库检索)
out = run({"docIds": ["doc-a"], "docNames": ["A"], "authorizedDocIds": [],
           "queryVector": [0.0], "question": "q", "expandedQuery": "q", "keywords": []})
check("无任何授权文档时不发起检索且返回空结果", calls == [] and out["candidates"] == [], f"{calls} {out}")

# 4. 未传 authorizedDocIds (向后兼容) 时按请求的 docIds 检索
out = run({"docIds": ["doc-a"], "docNames": ["A"], "queryVector": [0.0],
           "question": "q", "expandedQuery": "q", "keywords": []})
check("未传授权列表时保持原有按 docIds 检索行为", calls and calls[0]["doc_ids"] == ["doc-a"], calls)

# 5. 权限判定与文档列表过滤 (pure functions)
doc_restricted = {"id": "doc-a", "accessMode": "restricted", "allowedUsers": ["alice"]}
doc_public = {"id": "doc-b", "accessMode": "public", "allowedUsers": []}
doc_legacy = {"id": "doc-c"}
admin = {"username": "admin", "role": "admin"}
alice = {"username": "alice", "role": "user"}
bob = {"username": "bob", "role": "user"}
check("管理员可访问任意文档", kb.can_access_doc(admin, doc_restricted) and kb.can_access_doc(admin, doc_legacy))
check("被授权用户可访问 restricted 文档", kb.can_access_doc(alice, doc_restricted))
check("未授权用户不可访问 restricted 文档", not kb.can_access_doc(bob, doc_restricted))
check("公开文档所有登录用户可访问", kb.can_access_doc(bob, doc_public))
check("旧文档缺省仅管理员可访问", kb.can_access_doc(admin, doc_legacy) and not kb.can_access_doc(alice, doc_legacy))
check("未登录用户不可访问任何文档", not kb.can_access_doc(None, doc_public))
check("授权用户被纳入 allowedUsers", kb._normalize_access(doc_restricted)["allowedUsers"] == ["alice"])
check("公开文档缺省 allowedUsers 为空", kb._normalize_access(doc_public)["allowedUsers"] == [])

print(f"\n总计: {passed} 通过, {failed} 失败")
sys.exit(0 if failed == 0 else 1)
