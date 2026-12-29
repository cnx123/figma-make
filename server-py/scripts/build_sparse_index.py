"""为知识库中已有文档补建/重建 BM25 稀疏索引文件。

用法:
    python scripts/build_sparse_index.py --all
    python scripts/build_sparse_index.py --doc-id doc-xxxx
    python scripts/build_sparse_index.py --all --force

说明:
    - 新上传/重建的文档会在后台自动构建稀疏索引, 一般不需要手动运行本脚本;
    - 本脚本主要用于旧版本升级后为存量文档补建 (从 Chroma 向量库读取片段, 不修改向量数据)。
    - 运行前后端同时存在时只读 Chroma, 写入独立的 sparse/<docId>/ 目录, 不动 documents.json。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import knowledge_base as kb  # noqa: E402
from app import knowledge_sparse as ks  # noqa: E402


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def main() -> int:
    parser = argparse.ArgumentParser(description="补建知识库 BM25 稀疏索引")
    parser.add_argument("--doc-id", action="append", default=[], help="指定文档 ID, 可重复")
    parser.add_argument("--all", action="store_true", help="处理清单中的全部文档")
    parser.add_argument("--force", action="store_true", help="已存在也重新构建")
    args = parser.parse_args()

    docs = kb._read_manifest()
    if args.all or not args.doc_id:
        target_ids = [str(d.get("id")) for d in docs if d.get("id")]
    else:
        target_ids = [str(x) for x in args.doc_id]

    results = []
    for doc_id in target_ids:
        if not kb.valid_doc_id(doc_id):
            continue
        target = kb.sparse_dir() / doc_id
        existed = (target / "meta.json").exists()
        if existed and not args.force:
            results.append({"docId": doc_id, "skipped": True, "reason": "already exists"})
            continue
        if existed:
            kb._remove_sparse_dir(doc_id)
        t0 = time.perf_counter()
        index = kb._build_sparse_from_collection(doc_id)
        build_seconds = time.perf_counter() - t0
        if index is None:
            results.append({"docId": doc_id, "skipped": True, "reason": "no chunks"})
            continue
        index.close()
        kb.reset_sparse_caches()
        # 冷加载计时 (模拟服务重启后的首次加载)
        kb.reset_sparse_caches()
        t1 = time.perf_counter()
        loaded = kb._get_or_load_sparse_doc(doc_id)
        load_seconds = time.perf_counter() - t1
        results.append({
            "docId": doc_id,
            "name": loaded.doc_name if loaded else None,
            "chunks": loaded.chunk_count if loaded else 0,
            "vocabSize": loaded.vocab_size if loaded else 0,
            "postingCount": loaded.posting_count if loaded else 0,
            "buildSeconds": round(build_seconds, 3),
            "loadSeconds": round(load_seconds, 3),
            "sizeMB": round(_dir_size(target) / (1024 * 1024), 2),
        })
        kb.reset_sparse_caches()
    print(json.dumps({"documents": results, "sparseDir": str(kb.sparse_dir())}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())