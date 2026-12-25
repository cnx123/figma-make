"""知识库: Word 文档解析 -> 语义切分(首尾重叠) -> 向量化 -> 本地 Chroma 向量库存储

流程:
1. 用 LangChain 的 Docx2txtLoader 解析 .docx
2. 用 LangChain 的 RecursiveCharacterTextSplitter 按语义边界切分:
   优先段落/换行 -> 句号/问号/感叹号/分号 -> 逗号 -> 空格, chunk_size≈500 字,
   相邻片段保留 80 字重叠, 尽量保证语义完整、不过大也不过小
3. 用本地中文向量模型 bge-small-zh-v1.5 (fastembed / ONNX) 生成 512 维向量
4. 存入本地嵌入式向量数据库 Chroma (PersistentClient), 文档元信息保存在 documents.json

存放位置 (在系统用户数据目录, 不进项目目录):
    Windows: %LOCALAPPDATA%\\duyi-figma-make\\knowledge
    其它:    ~/.local/share/duyi-figma-make/knowledge
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from langchain_core.embeddings import Embeddings

logger = logging.getLogger("server.knowledge")

SUPPORTED_EXTENSIONS = (".docx",)
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
COLLECTION_NAME = "knowledge_chunks"

# 切分参数: 380 字左右一段, 相邻段重叠 60 字, 优先在语义/章节边界断开
# (参考常见 RAG 实践: 中文 chunk 过大会稀释语义、过小会丢上下文, 350~450 字较均衡)
CHUNK_SIZE = int(os.getenv("KNOWLEDGE_CHUNK_SIZE", "380"))
CHUNK_OVERLAP = int(os.getenv("KNOWLEDGE_CHUNK_OVERLAP", "60"))
MIN_CHUNK_CHARS = int(os.getenv("KNOWLEDGE_MIN_CHUNK_CHARS", "80"))
# 合并碎片后的上限: 保证加上首尾重叠后最终每段仍接近 chunk_size, 不会过大
MAX_MERGED_CHARS = max(MIN_CHUNK_CHARS, CHUNK_SIZE - CHUNK_OVERLAP + 30)

SEPARATORS = [
    "\n\n", "\n",
    "。", "！", "？", "；", "…",
    ". ", "! ", "? ", "; ",
    "，", ", ", "、",
    " ", "",
]

EMBEDDING_MODEL_NAME = os.getenv("KNOWLEDGE_EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")
VECTOR_DIM = int(os.getenv("KNOWLEDGE_VECTOR_DIM", "512"))

# 默认模型从 ModelScope 下载 ONNX 文件 (国内可直连, 不依赖 HuggingFace)
MODELSCOPE_REPO = os.getenv("KNOWLEDGE_MODELSCOPE_REPO", "Qdrant/bge-small-zh-v1.5")
MODELSCOPE_URL = (
    "https://www.modelscope.cn/api/v1/models/{repo}/repo?Revision=master&FilePath={file}"
)
DEFAULT_MODEL_FILES = [
    "model_optimized.onnx",
    "config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "vocab.txt",
    "ort_config.json",
]


# ---------------------------------------------------------------------------
# 目录与持久化
# ---------------------------------------------------------------------------

def _base_dir() -> Path:
    override = os.getenv("KNOWLEDGE_DIR")
    if override:
        return Path(override)
    root = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(root) / "duyi-figma-make" / "knowledge"


def data_dir() -> Path:
    d = _base_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def files_dir() -> Path:
    d = data_dir() / "files"
    d.mkdir(parents=True, exist_ok=True)
    return d


def chroma_dir() -> Path:
    d = data_dir() / "chroma"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _manifest_path() -> Path:
    return data_dir() / "documents.json"


def _model_dir() -> Path:
    override = os.getenv("KNOWLEDGE_MODEL_DIR")
    if override:
        return Path(override)
    return data_dir() / "models" / EMBEDDING_MODEL_NAME.split("/")[-1]


def _now_ms() -> int:
    return int(time.time() * 1000)


ID_RE = re.compile(r"^doc-[\w-]{4,64}$")


def valid_doc_id(doc_id: str | None) -> bool:
    return bool(doc_id and ID_RE.match(doc_id))


def is_supported_document(filename: str | None) -> bool:
    name = (filename or "").strip().lower()
    return name.endswith(SUPPORTED_EXTENSIONS)


_manifest_lock = threading.Lock()


def _read_manifest() -> list[dict[str, Any]]:
    path = _manifest_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("[Knowledge] documents.json 读取失败, 按空列表处理")
        return []
    docs = data.get("documents") if isinstance(data, dict) else data
    return [d for d in docs if isinstance(d, dict)] if isinstance(docs, list) else []


def _write_manifest(docs: list[dict[str, Any]]) -> None:
    path = _manifest_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"documents": docs}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# 文档解析 + 语义切分 (LangChain)
# ---------------------------------------------------------------------------

def load_docx_text(path: Path) -> str:
    """用 LangChain 的 Docx2txtLoader 解析 Word 文档"""
    from langchain_community.document_loaders import Docx2txtLoader

    documents = Docx2txtLoader(str(path)).load()
    parts: list[str] = []
    for doc in documents:
        text = (doc.page_content or "").replace("\r\n", "\n").replace("\r", "\n")
        # 行内多余空白压成一个空格, 保留段落换行
        lines = [re.sub(r"[ \t\u3000]+", " ", line).strip() for line in text.split("\n")]
        cleaned = "\n".join(lines)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        if cleaned:
            parts.append(cleaned)
    return "\n\n".join(parts).strip()


def _merge_small_chunks(chunks: list[str]) -> list[str]:
    """把过小的碎片并入相邻片段, 避免出现只有几个字的孤立块 (保证每段不过小)"""
    merged: list[str] = []
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        if merged and len(merged[-1]) < MIN_CHUNK_CHARS and len(merged[-1]) + len(chunk) <= MAX_MERGED_CHARS:
            merged[-1] = f"{merged[-1]}\n{chunk}"
        else:
            merged.append(chunk)
    # 末尾仍过小: 在不超出上限的前提下合并到前一段, 避免出现只有几个字的孤立块
    if (
        len(merged) >= 2
        and len(merged[-1]) < MIN_CHUNK_CHARS
        and len(merged[-2]) + 1 + len(merged[-1]) <= MAX_MERGED_CHARS
    ):
        tail = merged.pop()
        merged[-1] = f"{merged[-1]}\n{tail}"
    return merged


def _semantic_tail(prev: str, overlap: int) -> str:
    """取上一段结尾约 overlap 个字作为下一段开头, 尽量对齐到句子/换行边界"""
    if overlap <= 0 or not prev:
        return ""
    tail = prev[-overlap:].strip()
    if not tail:
        return ""
    # 若 tail 开头落在句子中间, 优先从 tail 前半段最近的句末标点之后开始, 保持语义完整
    boundary_chars = "。！？；!?;\n"
    search_limit = max(1, len(tail) // 2)
    for idx, ch in enumerate(tail[:search_limit]):
        if ch in boundary_chars:
            candidate = tail[idx + 1:].strip()
            if len(candidate) >= max(20, overlap // 3):
                return candidate
    # 英文单词中间截断时, 尽量从下一个空格之后开始
    if tail[0].isalnum() and len(prev) > overlap and prev[-overlap - 1].isalnum():
        space = tail.find(" ")
        if 0 < space < len(tail) // 2:
            return tail[space + 1:].strip()
    return tail


def _apply_head_tail_overlap(chunks: list[str], overlap: int) -> list[str]:
    """给相邻片段加首尾重叠: 下一段开头带上上一段结尾约 overlap 个字"""
    if overlap <= 0 or len(chunks) <= 1:
        return chunks
    result: list[str] = []
    for index, chunk in enumerate(chunks):
        if index == 0:
            result.append(chunk)
            continue
        tail = _semantic_tail(chunks[index - 1], overlap)
        if tail:
            result.append(f"{tail}\n{chunk}".strip())
        else:
            result.append(chunk)
    return result


def split_document(text: str, chunk_size: int | None = None, chunk_overlap: int | None = None) -> list[str]:
    """调用 LangChain RecursiveCharacterTextSplitter 按语义边界切分, 并保证相邻片段首尾重叠

    先按「不含重叠」的目标长度 (chunk_size - chunk_overlap) 在段落/句子边界切分,
    再由 _apply_head_tail_overlap 在每段开头补上上一段结尾约 chunk_overlap 个字,
    这样最终每段长度约 chunk_size, 且首尾重叠稳定可控 (不会因某一句太长而几乎不重叠)。
    """
    from langchain_text_splitters import RecursiveCharacterTextSplitter

    size = chunk_size or CHUNK_SIZE
    overlap = chunk_overlap if chunk_overlap is not None else CHUNK_OVERLAP
    overlap = max(0, min(overlap, max(0, size - 1)))
    base_size = max(120, size - overlap)
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=base_size,
        chunk_overlap=0,
        separators=SEPARATORS,
        keep_separator=True,
        strip_whitespace=True,
        add_start_index=True,
    )
    docs = splitter.create_documents([text])
    chunks = [doc.page_content.strip() for doc in docs if (doc.page_content or "").strip()]
    return _apply_head_tail_overlap(_merge_small_chunks(chunks), overlap)


# ---------------------------------------------------------------------------
# 章节感知的语义分片 (面向结构复杂的长文档):
# 1. 用 python-docx 读取标题层级 (Title / Heading 1~N / 第X章 等), 记录章节路径
# 2. 同一章节内的正文作为一个语义单元, 过长再按句子/段落边界递归切分并首尾重叠
# 3. 每个片段开头带上「文档名 / 一级标题 / 二级标题」上下文前缀, 避免脱离章节后语义丢失
# 4. 解析不到结构时回退到纯文本语义切分
# ---------------------------------------------------------------------------

_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*(\d+)$", re.IGNORECASE)
_TITLE_STYLES = {"title", "标题", "文档标题", "subtitle", "副标题"}
_CHAPTER_HEADING_RE = re.compile(r"^第[一二三四五六七八九十百千万零〇\d]+[章节篇部分]")
_NUMBERED_HEADING_RE = re.compile(r"^(\d+(?:\.\d+){1,3})[、.\s]+[^\s。！？；]{1,40}$")
_HASH_HEADING_RE = re.compile(r"^(#{1,4})\s+\S")


def _heading_level(paragraph: Any) -> int | None:
    try:
        style_name = (paragraph.style.name or "").strip() if paragraph.style else ""
    except Exception:  # noqa: BLE001
        style_name = ""
    if not style_name:
        return None
    low = style_name.lower()
    if low in _TITLE_STYLES:
        return 0
    match = _HEADING_STYLE_RE.match(style_name)
    if match:
        return int(match.group(1))
    return None


def _heuristic_heading_level(text: str) -> int | None:
    """针对未设置标题样式、但用「第X章 / # 标题 / 1.2 小节」书写的文档做结构识别"""
    value = (text or "").strip()
    if not value or len(value) > 60 or value.endswith(("。", "；", ";", "，", ",")):
        return None
    if _CHAPTER_HEADING_RE.match(value):
        return 1
    hash_match = _HASH_HEADING_RE.match(value)
    if hash_match:
        return len(hash_match.group(1))
    numbered = _NUMBERED_HEADING_RE.match(value)
    if numbered:
        return min(4, numbered.group(1).count(".") + 1)
    return None


def _table_to_text(table: Any) -> str:
    rows: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            cell_text = re.sub(r"[ \t\u3000]+", " ", (cell.text or "").replace("\n", " ")).strip()
            if not cells or cells[-1] != cell_text:
                cells.append(cell_text)
        if any(cells):
            rows.append(" | ".join(cells))
    return "\n".join(rows).strip()


def load_docx_sections(path: Path) -> tuple[str, list[dict[str, Any]]]:
    """读取 Word 文档的章节结构, 返回 (文档标题, [{path: [标题路径], text: 正文}...])"""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    doc_title = ""
    stack: list[tuple[int, str]] = []
    sections: list[dict[str, Any]] = []
    body_lines: list[str] = []

    def flush_section() -> None:
        nonlocal body_lines
        body = "\n".join(body_lines).strip()
        if body:
            sections.append({"path": [title for _, title in stack if title], "text": body})
        body_lines = []

    blocks: list[Any] = []
    try:
        blocks = list(document.iter_inner_content())
    except Exception:  # noqa: BLE001
        blocks = [*list(document.paragraphs), *list(document.tables)]

    for block in blocks:
        if isinstance(block, Paragraph):
            text = re.sub(r"[ \t\u3000]+", " ", block.text or "").strip()
            if not text:
                continue
            level = _heading_level(block)
            if level is None:
                level = _heuristic_heading_level(text)
            if level is not None:
                flush_section()
                if level == 0:
                    if not doc_title:
                        doc_title = text
                else:
                    while stack and stack[-1][0] >= level:
                        stack.pop()
                    stack.append((level, text))
                if level == 0:
                    while stack and stack[-1][0] >= 0:
                        stack.pop()
                    stack.append((0, text))
                else:
                    continue
                continue
            body_lines.append(text)
        elif isinstance(block, Table):
            table_text = _table_to_text(block)
            if table_text:
                body_lines.append(table_text)
    flush_section()

    title = doc_title or path.stem
    for section in sections:
        path_titles = list(section.get("path") or [])
        if not path_titles:
            path_titles = [title]
        elif path_titles[0] != title:
            path_titles.insert(0, title)
        section["path"] = path_titles
    return title, sections


def split_sections(
    sections: list[dict[str, Any]],
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
) -> list[str]:
    """把章节正文切分成带章节上下文前缀的语义片段 (过长章节递归切分 + 首尾重叠)"""
    size = chunk_size or CHUNK_SIZE
    overlap = chunk_overlap if chunk_overlap is not None else CHUNK_OVERLAP
    chunks: list[str] = []
    for section in sections:
        body = (section.get("text") or "").strip()
        if not body:
            continue
        path_titles = [str(t).strip() for t in (section.get("path") or []) if str(t).strip()]
        prefix = " / ".join(path_titles)
        for raw_chunk in split_document(body, size, overlap):
            text = raw_chunk.strip()
            if not text:
                continue
            if prefix:
                # 片段自带章节上下文, 检索命中后既知道来自哪一章, 也能保留标题里的关键词
                chunks.append(f"【{prefix}】\n{text}")
            else:
                chunks.append(text)
    return chunks


def prepare_docx_chunks(path: Path) -> tuple[int, list[str]]:
    """解析 Word 文档并切分: 优先章节感知切分, 失败或解析不到章节时回退纯文本切分"""
    try:
        _title, sections = load_docx_sections(path)
        chunks = split_sections(sections)
        if chunks:
            char_count = sum(len((s.get("text") or "").strip()) for s in sections)
            return char_count, chunks
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 章节结构解析失败, 回退纯文本语义切分: %s", error)
    text = load_docx_text(path)
    return len(text), split_document(text)


# ---------------------------------------------------------------------------
# 向量模型 (bge-small-zh-v1.5 / ONNX, 本地推理)
# ---------------------------------------------------------------------------

def _download_file(url: str, dest: Path, timeout: int = 180) -> None:
    tmp = dest.with_name(dest.name + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp, "wb") as out:
        while True:
            block = resp.read(1024 * 512)
            if not block:
                break
            out.write(block)
    os.replace(tmp, dest)


def ensure_model_files() -> Path:
    """确保默认中文向量模型文件存在; 缺失时从 ModelScope 自动下载 (仅首次, ~90MB)"""
    model_dir = _model_dir()
    model_dir.mkdir(parents=True, exist_ok=True)
    missing = [
        name for name in DEFAULT_MODEL_FILES
        if not (model_dir / name).exists() or (model_dir / name).stat().st_size == 0
    ]
    if not missing:
        return model_dir
    if EMBEDDING_MODEL_NAME != "BAAI/bge-small-zh-v1.5":
        # 非默认模型: 交给 fastembed 自动下载
        return model_dir
    logger.info("[Knowledge] 首次使用, 开始下载向量模型 %s (%d 个文件)", EMBEDDING_MODEL_NAME, len(missing))
    for name in missing:
        url = MODELSCOPE_URL.format(repo=MODELSCOPE_REPO, file=urllib.parse.quote(name))
        dest = model_dir / name
        try:
            logger.info("[Knowledge] 下载 %s -> %s", name, dest)
            _download_file(url, dest)
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 下载 %s 失败: %s", name, error)
            # 已下载的部分文件保留, fastembed 会走自己的下载/缓存兜底
    return model_dir


class LocalChineseEmbeddings(Embeddings):
    """LangChain Embeddings 封装: fastembed + bge-small-zh-v1.5 (ONNX, 512 维)"""

    def __init__(self, model_name: str = EMBEDDING_MODEL_NAME) -> None:
        self.model_name = model_name
        self._model: Any = None
        self._lock = threading.Lock()

    def _get_model(self):
        if self._model is None:
            with self._lock:
                if self._model is None:
                    from fastembed import TextEmbedding

                    kwargs: dict[str, Any] = {"model_name": self.model_name}
                    model_dir = ensure_model_files()
                    ready = all(
                        (model_dir / name).exists() and (model_dir / name).stat().st_size > 0
                        for name in DEFAULT_MODEL_FILES
                    )
                    if ready:
                        kwargs["specific_model_path"] = str(model_dir)
                    logger.info("[Knowledge] 加载向量模型 %s", self.model_name)
                    self._model = TextEmbedding(**kwargs)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._get_model()
        vectors: list[list[float]] = []
        batch_size = 32
        for start in range(0, len(texts), batch_size):
            batch = texts[start:start + batch_size]
            vectors.extend(vec.tolist() for vec in model.embed(batch))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


_embedder_lock = threading.Lock()
_embedder: LocalChineseEmbeddings | None = None


def get_embeddings() -> LocalChineseEmbeddings:
    global _embedder
    if _embedder is None:
        with _embedder_lock:
            if _embedder is None:
                _embedder = LocalChineseEmbeddings()
    return _embedder


# ---------------------------------------------------------------------------
# 向量库 (Chroma 持久化, 本地嵌入式小型向量数据库)
# ---------------------------------------------------------------------------

_chroma_lock = threading.Lock()
_collection: Any = None
# 文档入库/删除串行执行, 避免 manifest 与向量库状态不一致
_write_lock = threading.Lock()
# 索引版本号: 入库/删除/重建后递增, 用于失效关键词 BM25 缓存
_index_generation = 0
# index_generation, corpus, key->index 映射, 各片段词频, 文档频率, 平均长度
_sparse_cache: dict[str, tuple[int, list[dict[str, Any]], dict[tuple[Any, Any], int], list[Counter], dict[str, int], float]] = {}


def get_collection():
    global _collection
    if _collection is None:
        with _chroma_lock:
            if _collection is None:
                import chromadb
                from chromadb.config import Settings

                logger.info("[Knowledge] 初始化 Chroma 向量库: %s", chroma_dir())
                client = chromadb.PersistentClient(
                    path=str(chroma_dir()),
                    settings=Settings(anonymized_telemetry=False, allow_reset=False),
                )
                _collection = client.get_or_create_collection(
                    name=COLLECTION_NAME,
                    metadata={"hnsw:space": "cosine"},
                )
    return _collection


# ---------------------------------------------------------------------------
# 业务操作: 列表 / 入库 / 删除 / 检索
# ---------------------------------------------------------------------------

def list_documents() -> dict[str, Any]:
    docs = _read_manifest()
    docs.sort(key=lambda d: int(d.get("createdAt") or 0), reverse=True)
    return {
        "documents": docs,
        "total": len(docs),
        "totalChunks": sum(int(d.get("chunkCount") or 0) for d in docs),
        "embeddingModel": EMBEDDING_MODEL_NAME,
        "chunkSize": CHUNK_SIZE,
        "chunkOverlap": CHUNK_OVERLAP,
    }


def _clean_filename(filename: str) -> str:
    name = Path(filename or "").name.strip()
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    return name[:120] or "未命名文档.docx"


def add_document(filename: str, content: bytes) -> dict[str, Any]:
    """解析上传的 Word 文档 -> 章节感知语义切分 -> 向量化 -> 存入 Chroma, 返回文档信息"""
    global _index_generation
    name = _clean_filename(filename)
    if not is_supported_document(name):
        raise ValueError("目前仅支持 Word 文档（.docx）")
    if not content:
        raise ValueError("上传的文件内容为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError(f"文件过大，单个文档不能超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB")

    doc_id = f"doc-{_now_ms()}-{uuid.uuid4().hex[:6]}"
    stored_path = files_dir() / f"{doc_id}.docx"

    with _write_lock:
        stored_path.write_bytes(content)
        coll = None
        try:
            char_count, chunks = prepare_docx_chunks(stored_path)
            if not chunks:
                raise ValueError("文档内容过短，无法切分出有效片段")
            logger.info("[Knowledge] 解析完成: %s | 字符 %d | 片段 %d", name, char_count, len(chunks))

            vectors = get_embeddings().embed_documents(chunks)
            if vectors and len(vectors[0]) != VECTOR_DIM:
                logger.warning("[Knowledge] 向量维度 %d 与配置 %d 不一致", len(vectors[0]), VECTOR_DIM)

            coll = get_collection()
            ids = [f"{doc_id}:{i}" for i in range(len(chunks))]
            metadatas = [
                {"docId": doc_id, "docName": name, "chunkIndex": i}
                for i in range(len(chunks))
            ]
            # 分批写入, 避免单次请求过大
            batch = 100
            for start in range(0, len(chunks), batch):
                end = start + batch
                coll.add(
                    ids=ids[start:end],
                    embeddings=vectors[start:end],
                    documents=chunks[start:end],
                    metadatas=metadatas[start:end],
                )
        except Exception:
            stored_path.unlink(missing_ok=True)
            if coll is not None:
                try:
                    coll.delete(where={"docId": doc_id})
                except Exception:  # noqa: BLE001
                    pass
            raise

        now = _now_ms()
        doc = {
            "id": doc_id,
            "name": name,
            "size": len(content),
            "charCount": char_count,
            "chunkCount": len(chunks),
            "chunkSize": CHUNK_SIZE,
            "chunkOverlap": CHUNK_OVERLAP,
            "embeddingModel": EMBEDDING_MODEL_NAME,
            "vectorDim": len(vectors[0]) if vectors else VECTOR_DIM,
            "createdAt": now,
            "updatedAt": now,
        }
        docs = _read_manifest()
        docs.append(doc)
        _write_manifest(docs)
        _index_generation += 1
        _sparse_cache.clear()
        logger.info("[Knowledge] 入库完成: id=%s name=%s chunks=%d", doc_id, name, len(chunks))
        return doc


def reindex_document(doc_id: str) -> dict[str, Any]:
    """按最新的章节感知切分规则重新索引单篇文档 (复用已保存的原始 docx, 不改变 docId/名称)"""
    global _index_generation
    if not valid_doc_id(doc_id):
        raise ValueError("非法的文档 ID")
    with _write_lock:
        docs = _read_manifest()
        doc = next((d for d in docs if d.get("id") == doc_id), None)
        if doc is None:
            raise ValueError("文档不存在")
        stored_path = files_dir() / f"{doc_id}.docx"
        if not stored_path.exists():
            raise ValueError("原始 Word 文件不存在, 无法重建索引")
        char_count, chunks = prepare_docx_chunks(stored_path)
        if not chunks:
            raise ValueError("文档内容过短，无法切分出有效片段")
        vectors = get_embeddings().embed_documents(chunks)
        coll = get_collection()
        coll.delete(where={"docId": doc_id})
        ids = [f"{doc_id}:{i}" for i in range(len(chunks))]
        metadatas = [
            {"docId": doc_id, "docName": doc.get("name"), "chunkIndex": i}
            for i in range(len(chunks))
        ]
        batch = 100
        for start in range(0, len(chunks), batch):
            end = start + batch
            coll.add(
                ids=ids[start:end],
                embeddings=vectors[start:end],
                documents=chunks[start:end],
                metadatas=metadatas[start:end],
            )
        now = _now_ms()
        updated = {
            **doc,
            "charCount": char_count,
            "chunkCount": len(chunks),
            "chunkSize": CHUNK_SIZE,
            "chunkOverlap": CHUNK_OVERLAP,
            "embeddingModel": EMBEDDING_MODEL_NAME,
            "vectorDim": len(vectors[0]) if vectors else VECTOR_DIM,
            "updatedAt": now,
        }
        _write_manifest([updated if d.get("id") == doc_id else d for d in docs])
        _index_generation += 1
        _sparse_cache.clear()
        logger.info(
            "[Knowledge] 重建索引完成: id=%s name=%s chunks=%d",
            doc_id,
            doc.get("name"),
            len(chunks),
        )
        return updated


def reindex_all_documents() -> dict[str, Any]:
    """按最新切分规则重建当前知识库全部文档索引 (仅使用已保存的原始文件)"""
    docs = _read_manifest()
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for doc in docs:
        doc_id = str(doc.get("id") or "")
        try:
            updated = reindex_document(doc_id)
            results.append({"id": doc_id, "name": updated.get("name"), "chunkCount": updated.get("chunkCount")})
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 重建索引失败 %s: %s", doc_id, error)
            errors.append({"id": doc_id, "name": doc.get("name"), "error": str(error)})
    return {"reindexed": results, "total": len(results), "errors": errors}


def delete_document(doc_id: str) -> bool:
    """删除文档: 向量片段 + 原始文件 + 清单记录一并清理"""
    global _index_generation
    if not valid_doc_id(doc_id):
        return False
    with _write_lock:
        docs = _read_manifest()
        doc = next((d for d in docs if d.get("id") == doc_id), None)
        if doc is None:
            return False
        try:
            get_collection().delete(where={"docId": doc_id})
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 删除向量片段失败: %s", error)
        (files_dir() / f"{doc_id}.docx").unlink(missing_ok=True)
        _write_manifest([d for d in docs if d.get("id") != doc_id])
        _index_generation += 1
        _sparse_cache.clear()
        logger.info("[Knowledge] 已删除文档: id=%s name=%s", doc_id, doc.get("name"))
        return True


def _normalize_doc_ids(doc_id: str | None = None, doc_ids: list[str] | None = None) -> list[str]:
    """合并单文档/多文档参数并去重保序; 空列表表示不限定文档"""
    values: list[str] = []
    for raw in [*(doc_ids or []), *([doc_id] if doc_id else [])]:
        value = str(raw or "").strip()
        if value and value not in values:
            values.append(value)
    return values


def _doc_where(doc_ids: list[str]) -> dict[str, Any] | None:
    if not doc_ids:
        return None
    if len(doc_ids) == 1:
        return {"docId": doc_ids[0]}
    return {"docId": {"$in": doc_ids}}


def search(
    query: str,
    top_k: int = 4,
    doc_id: str | None = None,
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """向量相似度检索 (供后续对话引用知识库内容)"""
    if not (query or "").strip():
        return []
    vector = get_embeddings().embed_query(query)
    return search_by_vector(vector, top_k=top_k, doc_ids=_normalize_doc_ids(doc_id, doc_ids))


def search_by_vector(
    query_vector: list[float],
    top_k: int = 10,
    doc_id: str | None = None,
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """用已生成的查询向量在 Chroma 中检索; 可限定一篇或多篇文档"""
    if not query_vector or len(query_vector) != VECTOR_DIM:
        return []
    ids = _normalize_doc_ids(doc_id, doc_ids)
    collection = get_collection()
    where = _doc_where(ids)
    if where is not None:
        matched = collection.get(where=where, include=[])
        count = len(matched.get("ids") or [])
    else:
        count = collection.count()
    if count == 0:
        return []
    kwargs: dict[str, Any] = {
        "query_embeddings": [query_vector],
        "n_results": min(max(1, top_k), count),
        "include": ["documents", "metadatas", "distances"],
    }
    if where is not None:
        kwargs["where"] = where
    result = collection.query(**kwargs)
    hits: list[dict[str, Any]] = []
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]
    for text, meta, distance in zip(documents, metadatas, distances):
        meta = meta or {}
        hits.append({
            "docId": meta.get("docId"),
            "docName": meta.get("docName"),
            "chunkIndex": meta.get("chunkIndex"),
            "text": text,
            "distance": round(float(distance), 4),
            "score": round(1.0 - float(distance), 4),
        })
    return hits


# ---------------------------------------------------------------------------
# 混合检索: 向量检索 (语义) + BM25 关键词检索, 提高复杂文档中的召回与精确度
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")


def _tokenize_for_bm25(text: str) -> list[str]:
    """中文按二元组切词(不依赖额外分词库), 英文/数字按单词, 适合中英文混合文档的关键词检索"""
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer((text or "").lower()):
        seg = match.group(0)
        if seg[0].isascii():
            tokens.append(seg)
        elif len(seg) == 1:
            tokens.append(seg)
        else:
            tokens.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return tokens


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", (text or "").lower())


def _keyword_coverage(text: str, keywords: list[str]) -> float:
    haystack = _normalize_for_match(text)
    kws = [_normalize_for_match(str(k)) for k in keywords or [] if str(k).strip()]
    kws = [k for k in kws if len(k) >= 2]
    if not haystack or not kws:
        return 0.0
    return sum(1 for k in kws if k in haystack) / len(kws)


def _get_sparse_index(
    doc_ids: list[str],
) -> tuple[list[dict[str, Any]], dict[tuple[Any, Any], int], list[Counter], dict[str, int], float]:
    """读取指定文档(可为多篇, 空列表表示全部)的片段并构建/复用 BM25 统计 (按索引版本失效)"""
    ids_sorted = sorted(doc_ids)
    cache_key = "|".join(ids_sorted) if ids_sorted else "__all__"
    cached = _sparse_cache.get(cache_key)
    if cached and cached[0] == _index_generation:
        return cached[1], cached[2], cached[3], cached[4], cached[5]  # type: ignore[return-value]

    collection = get_collection()
    kwargs: dict[str, Any] = {"include": ["documents", "metadatas"]}
    where = _doc_where(ids_sorted)
    if where is not None:
        kwargs["where"] = where
    result = collection.get(**kwargs)
    ids = result.get("ids") or []
    documents = result.get("documents") or []
    metadatas = result.get("metadatas") or []
    corpus: list[dict[str, Any]] = []
    for item_id, text, meta in zip(ids, documents, metadatas):
        meta = meta or {}
        try:
            chunk_index = int(meta.get("chunkIndex") or 0)
        except (TypeError, ValueError):
            chunk_index = 0
        corpus.append({
            "id": item_id,
            "docId": meta.get("docId"),
            "docName": meta.get("docName"),
            "chunkIndex": chunk_index,
            "text": text or "",
        })
    corpus.sort(key=lambda d: (str(d.get("docId") or ""), int(d.get("chunkIndex") or 0)))

    key_to_idx: dict[tuple[Any, Any], int] = {}
    token_counts: list[Counter] = []
    df: Counter = Counter()
    total_len = 0
    for idx, item in enumerate(corpus):
        key_to_idx[(item.get("docId"), item.get("chunkIndex"))] = idx
        tokens = _tokenize_for_bm25(item.get("text") or "")
        counts = Counter(tokens)
        token_counts.append(counts)
        df.update(counts.keys())
        total_len += len(tokens)
    avgdl = (total_len / len(corpus)) if corpus else 0.0
    df_dict = dict(df)

    # 缓存结构: (索引版本, corpus, 位置映射, 词频, 文档频率, 平均长度)
    _sparse_cache[cache_key] = (
        _index_generation,
        corpus,
        key_to_idx,  # type: ignore[assignment]
        token_counts,
        df_dict,  # type: ignore[assignment]
        avgdl,
    )
    return corpus, key_to_idx, token_counts, df_dict, avgdl


def _bm25_scores(
    query: str,
    token_counts: list[Counter],
    df: dict[str, int],
    avgdl: float,
) -> list[float]:
    query_counts = Counter(_tokenize_for_bm25(query))
    if not query_counts or not token_counts:
        return [0.0] * len(token_counts)
    total_docs = len(token_counts)
    k1 = 1.5
    b = 0.75
    scores: list[float] = []
    for counts in token_counts:
        dl = sum(counts.values())
        score = 0.0
        for term, qtf in query_counts.items():
            freq = counts.get(term, 0)
            if not freq:
                continue
            doc_freq = df.get(term, 0)
            idf = math.log(1.0 + (total_docs - doc_freq + 0.5) / (doc_freq + 0.5))
            denom = freq + k1 * (1.0 - b + b * (dl / avgdl if avgdl else 0.0))
            score += qtf * idf * (freq * (k1 + 1.0) / denom)
        scores.append(score)
    return scores


def hybrid_search(
    query: str,
    keywords: list[str] | None = None,
    doc_id: str | None = None,
    top_k: int = 12,
    query_vector: list[float] | None = None,
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """关键词 + 向量混合检索 (支持单篇或多篇知识库文档):
    1. 向量检索召回语义相近片段 (cosine 相似度)
    2. BM25 关键词检索召回字面/实体精确匹配片段 (中文按二元组切词)
    3. 两路结果融合排序: 0.48*向量分 + 0.42*BM25归一化分 + 0.10*关键词覆盖率
    """
    query = (query or "").strip()
    if not query:
        return []
    kws = [str(k).strip() for k in (keywords or []) if str(k).strip()]
    ids = _normalize_doc_ids(doc_id, doc_ids)
    vector = query_vector if query_vector and len(query_vector) == VECTOR_DIM else get_embeddings().embed_query(query)

    candidate_pool = max(top_k * 2, 24)
    dense_hits = search_by_vector(vector, top_k=candidate_pool, doc_ids=ids)
    corpus, key_to_idx, token_counts, df, avgdl = _get_sparse_index(ids)
    if not corpus:
        return dense_hits[:top_k]

    sparse_query = f"{query} {' '.join(kws)}".strip()
    bm25_all = _bm25_scores(sparse_query, token_counts, df, avgdl)
    sparse_top = sorted(range(len(bm25_all)), key=lambda i: bm25_all[i], reverse=True)[:candidate_pool]
    max_bm25 = max((bm25_all[i] for i in sparse_top), default=0.0)

    dense_map: dict[tuple[Any, Any], float] = {}
    for hit in dense_hits:
        key = (hit.get("docId"), hit.get("chunkIndex"))
        dense_map[key] = max(float(hit.get("score") or 0.0), dense_map.get(key, 0.0))

    candidate_keys: list[tuple[Any, Any]] = []
    seen: set[tuple[Any, Any]] = set()
    for hit in dense_hits:
        key = (hit.get("docId"), hit.get("chunkIndex"))
        if key not in seen:
            seen.add(key)
            candidate_keys.append(key)
    for idx in sparse_top:
        item = corpus[idx]
        key = (item.get("docId"), item.get("chunkIndex"))
        if key not in seen:
            seen.add(key)
            candidate_keys.append(key)

    ranked: list[dict[str, Any]] = []
    for key in candidate_keys:
        idx = key_to_idx.get(key)
        if idx is None:
            continue
        item = corpus[idx]
        text = str(item.get("text") or "")
        dense_score = max(0.0, min(1.0, float(dense_map.get(key, 0.0))))
        bm25_score = float(bm25_all[idx]) if idx < len(bm25_all) else 0.0
        bm25_norm = (bm25_score / max_bm25) if max_bm25 > 0 else 0.0
        kw_cov = _keyword_coverage(text, kws)
        hybrid_score = dense_score * 0.48 + bm25_norm * 0.42 + kw_cov * 0.10
        ranked.append({
            "docId": item.get("docId"),
            "docName": item.get("docName"),
            "chunkIndex": item.get("chunkIndex"),
            "text": text,
            "distance": round(1.0 - dense_score, 4),
            "score": round(hybrid_score, 4),
            "hybridScore": round(hybrid_score, 4),
            "vectorScore": round(float(dense_map.get(key, 0.0)), 4),
            "bm25Score": round(bm25_score, 4),
            "keywordScore": round(kw_cov, 4),
            "matchSource": "hybrid",
        })

    # 极少数情况: 稠密命中不在 corpus 中 (例如索引更新间隙), 保留为纯向量结果
    for hit in dense_hits:
        key = (hit.get("docId"), hit.get("chunkIndex"))
        if any((r.get("docId"), r.get("chunkIndex")) == key for r in ranked):
            continue
        dense_score = max(0.0, min(1.0, float(hit.get("score") or 0.0)))
        kw_cov = _keyword_coverage(str(hit.get("text") or ""), kws)
        hybrid_score = dense_score * 0.48 + kw_cov * 0.10
        ranked.append({
            **hit,
            "score": round(hybrid_score, 4),
            "hybridScore": round(hybrid_score, 4),
            "vectorScore": round(float(hit.get("score") or 0.0), 4),
            "bm25Score": 0.0,
            "keywordScore": round(kw_cov, 4),
            "matchSource": "vector",
        })

    ranked.sort(
        key=lambda c: (float(c.get("hybridScore") or 0.0), float(c.get("vectorScore") or 0.0)),
        reverse=True,
    )
    return ranked[: max(1, top_k)]


def collection_count() -> int:
    """当前向量库中的片段总数"""
    return int(get_collection().count())