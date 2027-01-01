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

import hashlib
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from langchain_core.embeddings import Embeddings

from . import knowledge_compact, knowledge_sparse, knowledge_worker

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
# 入库流水线: 分批向量化, 边算边累积到写库批次后立即写入 Chroma
# (不再等整篇文档全部向量化完再统一写库, 避免数万条向量常驻内存, 也能实时上报进度)
EMBED_BATCH_SIZE = max(16, int(os.getenv("KNOWLEDGE_EMBED_BATCH_SIZE", "128")))
# 写库批次与一个 DirectML 推理窗口 (4096) 对齐: 每窗 1 次 Chroma add;
# 实测 45k 向量批大小 2048 -> 4096, 写库 28.0s -> 24.3s (约 -13%)
EMBED_WRITE_BATCH_SIZE = max(128, min(4096, int(os.getenv("KNOWLEDGE_EMBED_WRITE_BATCH_SIZE", "4096"))))
# HNSW 查询扩搜参数: Chroma 默认 ef_search=100 在 9 万+ 片段的新索引上稠密检索
# 近似召回偏低 (Top12 命中 0/14, 精确余弦为 5/14); 提升到 1000 后稠密 Top12
# 命中恢复到 4/14, 不带 where 过滤的单次查询仍约 20ms, 混合检索约 37ms。
HNSW_EF_SEARCH = max(16, int(os.getenv("KNOWLEDGE_HNSW_EF_SEARCH", "1000")))
# 删除大文档 (如 10MB / 9 万+ 片段) 后 Chroma 的 HNSW 图与 SQLite 会留下大量空洞,
# 继续写入会从 ~0.4ms/条 恶化到 10ms+/条; 删除达到该片段数时重建集合回收空间 (只搬运剩余向量, 不重新向量化)。
COMPACT_DELETE_MIN_CHUNKS = max(512, int(os.getenv("KNOWLEDGE_COMPACT_DELETE_MIN_CHUNKS", "4096")))
# 删除大文档时若剩余片段较少, 直接从旧集合复制剩余片段到新集合再替换, 跳过
# Chroma 逐条 delete(where) (9 万条约 8s) 与二次重建; 剩余片段超过该阈值时仍走逐条删除。
COMPACT_COPY_MAX_CHUNKS = max(512, int(os.getenv("KNOWLEDGE_COMPACT_COPY_MAX_CHUNKS", "8192")))

# 入库进度回调: 接收 {status, totalChunks, embeddedChunks, storedChunks, documentId, ...}
ProgressCallback = Callable[[dict[str, Any]], None]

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


def compact_dir() -> Path:
    """紧凑向量索引目录 (每篇本地 GPU Worker 入库的新文档一个子目录)"""
    d = data_dir() / "compact"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _use_compact_index() -> bool:
    """是否由本地 GPU Worker 构建紧凑向量索引并同步, 取代 ECS 上 Chroma HNSW 写库"""
    return bool(knowledge_worker.enabled() and knowledge_worker.compact_index_enabled() and knowledge_compact.enabled())


def sparse_dir() -> Path:
    """BM25 稀疏索引持久化目录 (每篇文档一个子目录)"""
    d = data_dir() / "sparse"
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


def _heading_level_from_name(style_name: str | None) -> int | None:
    style_name = (style_name or "").strip()
    if not style_name:
        return None
    low = style_name.lower()
    if low in _TITLE_STYLES:
        return 0
    match = _HEADING_STYLE_RE.match(style_name)
    if match:
        return int(match.group(1))
    return None


def _heading_level(paragraph: Any) -> int | None:
    try:
        style_name = (paragraph.style.name or "").strip() if paragraph.style else ""
    except Exception:  # noqa: BLE001
        style_name = ""
    return _heading_level_from_name(style_name)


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
    from docx.enum.style import WD_STYLE_TYPE
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    doc_title = ""
    stack: list[tuple[int, str]] = []
    sections: list[dict[str, Any]] = []
    body_lines: list[str] = []

    # 一次建立 styleId -> 样式名 映射: python-docx 的 paragraph.style 每次都会遍历样式表,
    # 数万段落的文档会呈 O(段落数 × 样式数) 累计到几十秒; 直接读 w:pStyle/@w:val 查缓存可降到线性。
    style_name_by_id: dict[str, str] = {}
    try:
        for st in document.styles:
            if st.type == WD_STYLE_TYPE.PARAGRAPH:
                style_name_by_id[st.style_id] = (st.name or "").strip()
    except Exception:  # noqa: BLE001
        style_name_by_id = {}

    default_style_name = ""
    try:
        default_style = document.styles.default(WD_STYLE_TYPE.PARAGRAPH)
        default_style_name = (default_style.name or "").strip() if default_style is not None else ""
    except Exception:  # noqa: BLE001
        default_style_name = ""

    def style_name_of(paragraph: Paragraph) -> str:
        pPr = paragraph._p.pPr
        pStyle = pPr.find(qn("w:pStyle")) if pPr is not None else None
        style_id = pStyle.get(qn("w:val")) if pStyle is not None else ""
        if style_id:
            if style_id in style_name_by_id:
                return style_name_by_id[style_id]
            # 未在收集到的样式表里 (如样式继承/局部样式) 回退原始解析
            try:
                return (paragraph.style.name or "").strip()
            except Exception:  # noqa: BLE001
                return ""
        # 未显式指定样式时沿用段落默认样式名
        return default_style_name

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
            level = _heading_level_from_name(style_name_of(block))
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


def _embedding_device() -> str:
    """向量模型执行设备: 'dml' (Windows DirectML GPU 加速) 或 'cpu'。

    可用环境变量 KNOWLEDGE_EMBED_DEVICE=cpu 强制使用 CPU; 未安装 onnxruntime-directml 时自动走 CPU。
    """
    pref = (os.getenv("KNOWLEDGE_EMBED_DEVICE") or "auto").strip().lower()
    if pref == "cpu":
        return "cpu"
    try:
        import onnxruntime as ort

        providers = set(ort.get_available_providers())
    except Exception:  # noqa: BLE001
        return "cpu"
    if pref == "dml" or "DmlExecutionProvider" in providers:
        return "dml" if "DmlExecutionProvider" in providers else "cpu"
    return "cpu"


class LocalChineseEmbeddings(Embeddings):
    """LangChain Embeddings 封装: bge-small-zh-v1.5 (ONNX, 512 维).

    Windows 检测到 onnxruntime-directml 时优先使用 :class:`DmlFp16Embedder`
    (DirectML GPU + FP16 + 仅输出 CLS 向量 + 定长桶批处理); 不可用时回退到
    fastembed DirectML, 再回退 CPU.
    """

    def __init__(self, model_name: str = EMBEDDING_MODEL_NAME) -> None:
        self.model_name = model_name
        self._model: Any = None
        self._dml_runner: Any = None
        self._device: str = "cpu"
        self._lock = threading.Lock()

    def _ensure_loaded(self) -> None:
        if self._model is not None or self._dml_runner is not None:
            return
        with self._lock:
            if self._model is not None or self._dml_runner is not None:
                return
            from fastembed import TextEmbedding

            kwargs: dict[str, Any] = {"model_name": self.model_name}
            model_dir = ensure_model_files()
            ready = all(
                (model_dir / name).exists() and (model_dir / name).stat().st_size > 0
                for name in DEFAULT_MODEL_FILES
            )
            if ready:
                kwargs["specific_model_path"] = str(model_dir)
            device = _embedding_device()
            if device == "dml":
                # 1) 首选: 自研 DirectML FP16 + CLS-only 定长桶推理器
                if ready:
                    try:
                        from .knowledge_embed_dml import DmlFp16Embedder

                        self._dml_runner = DmlFp16Embedder(model_dir, hidden_size=VECTOR_DIM)
                        self._device = "dml"
                        logger.info(
                            "[Knowledge] 加载向量模型 %s (DirectML GPU 加速 · DmlExecutionProvider · FP16/CLS 优化)",
                            self.model_name,
                        )
                        return
                    except Exception as error:  # noqa: BLE001
                        logger.warning(
                            "[Knowledge] DirectML FP16 推理器初始化失败, 回退 fastembed DirectML: %s",
                            error,
                        )
                # 2) 次选: fastembed DirectML
                logger.info("[Knowledge] 加载向量模型 %s (DirectML GPU 加速)", self.model_name)
                try:
                    self._model = TextEmbedding(**kwargs, providers=["DmlExecutionProvider"])
                    self._device = "dml"
                except Exception as error:  # noqa: BLE001
                    logger.warning("[Knowledge] DirectML 初始化失败, 回退 CPU: %s", error)
                    self._model = TextEmbedding(**kwargs)
                    self._device = "cpu"
            else:
                logger.info("[Knowledge] 加载向量模型 %s (CPU)", self.model_name)
                self._model = TextEmbedding(**kwargs)
                self._device = "cpu"

    def _get_model(self):
        self._ensure_loaded()
        return self._model

    @property
    def device(self) -> str:
        """当前实际使用的推理设备 ('dml' 或 'cpu')"""
        self._ensure_loaded()
        return self._device

    @property
    def uses_dml_runner(self) -> bool:
        self._ensure_loaded()
        return self._dml_runner is not None

    def iter_embed_windows(
        self,
        texts: list[str],
        progress_cb: Any = None,
    ):
        """按原顺序分窗 yield (起始下标, float32 向量矩阵), 供入库流式写库使用."""
        import numpy as np

        self._ensure_loaded()
        if self._dml_runner is not None:
            yield from self._dml_runner.iter_windows(texts, progress_cb=progress_cb)
            return
        window_size = max(EMBED_BATCH_SIZE, EMBED_WRITE_BATCH_SIZE)
        for window_start in range(0, len(texts), window_size):
            window = texts[window_start:window_start + window_size]
            blocks = []
            for offset in range(0, len(window), EMBED_BATCH_SIZE):
                batch = window[offset:offset + EMBED_BATCH_SIZE]
                blocks.append(self.embed_batch(batch))
                if progress_cb is not None:
                    progress_cb(window_start + offset + len(batch))
            vectors = np.concatenate(blocks, axis=0) if len(blocks) > 1 else blocks[0]
            yield window_start, vectors

    def embed_batch(self, texts: list[str]):
        """单批文本一次性向量化, 返回 numpy float32 矩阵 (跳过逐条 tolist, 也便于 Chroma 直接消费)"""
        import numpy as np

        if not texts:
            return np.zeros((0, VECTOR_DIM), dtype=np.float32)
        self._ensure_loaded()
        if self._dml_runner is not None:
            return self._dml_runner.embed_texts(texts)
        model = self._get_model()
        vectors = [vec for vec in model.embed(texts)]
        if not vectors:
            return np.zeros((0, VECTOR_DIM), dtype=np.float32)
        return np.asarray(vectors, dtype=np.float32)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        import numpy as np

        self._ensure_loaded()
        if self._dml_runner is not None:
            blocks = [vectors for _, vectors in self._dml_runner.iter_windows(texts, window_size=512)]
            return np.concatenate(blocks, axis=0).tolist() if blocks else []
        vectors: list[list[float]] = []
        batch_size = EMBED_BATCH_SIZE
        for start in range(0, len(texts), batch_size):
            batch = texts[start:start + batch_size]
            vectors.extend(self.embed_batch(batch).tolist())
        return vectors

    def embed_query(self, text: str) -> list[float]:
        self._ensure_loaded()
        if self._dml_runner is not None:
            return self._dml_runner.embed_query(text)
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
_chroma_client: Any = None
# 文档入库/删除串行执行, 避免 manifest 与向量库状态不一致
_write_lock = threading.Lock()
# 删除文档后的向量清理/重建放到单线程后台执行, DELETE 接口先移除清单与文件并立即返回;
# 向量清理与写入共用 _write_lock 串行执行, 保证集合重建不与入库写库并发。
_maintenance_executor = None
_maintenance_executor_lock = threading.Lock()
# 索引版本号: 入库/删除/重建后递增, 用于失效多文档组合视图缓存
_index_generation = 0
# 多文档组合视图缓存: cache_key -> (index_generation, SparseIndexView)
_sparse_cache: dict[str, tuple[int, knowledge_sparse.SparseIndexView]] = {}
# 单篇文档稀疏索引内存缓存: docId -> SparseDocIndex (首次从磁盘加载后常驻)
_sparse_docs: dict[str, knowledge_sparse.SparseDocIndex] = {}
_sparse_load_events: dict[str, threading.Event] = {}
_sparse_lock = threading.RLock()


def _evict_sparse_doc(doc_id: str) -> None:
    """移除单篇文档的内存稀疏索引并清理组合视图缓存"""
    with _sparse_lock:
        doc = _sparse_docs.pop(doc_id, None)
    if doc is not None:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass
    with _sparse_lock:
        _sparse_cache.clear()


def reset_sparse_caches() -> None:
    """清空全部内存稀疏索引与组合视图 (测试/压测模拟重启后的冷缓存用)"""
    with _sparse_lock:
        docs = list(_sparse_docs.values())
        _sparse_docs.clear()
        _sparse_cache.clear()
        _sparse_load_events.clear()
    for doc in docs:
        try:
            doc.close()
        except Exception:  # noqa: BLE001
            pass


def sparse_cache_info() -> dict[str, Any]:
    with _sparse_lock:
        return {
            "cachedDocs": sorted(_sparse_docs.keys()),
            "cachedViews": sorted(_sparse_cache.keys()),
            "memoryAvgdl": {doc_id: round(doc.avgdl, 3) for doc_id, doc in _sparse_docs.items()},
        }


def _remove_sparse_dir(doc_id: str) -> None:
    target = sparse_dir() / doc_id
    if not target.exists():
        return
    for attempt in range(4):
        try:
            shutil.rmtree(target)
            return
        except OSError:
            if attempt == 3:
                logger.warning("[Knowledge] 删除稀疏索引目录失败 (忽略): %s", target)
            else:
                time.sleep(0.05)


def _new_chroma_schema():
    """新集合的 Schema: cosine 距离 + HNSW ef_search, 并关闭 #document 全文倒排索引。

    新入库链路不再把片段全文写进 Chroma (原文由稀疏索引 texts.bin 提供), 但 Chroma
    默认仍会给 #document 建 FTS5 索引 (每条占约 4KB 页面, 删除后也不回收), 是写库
    慢和库膨胀的主要来源之一; 显式关闭后只保留向量与元数据索引。
    """
    from chromadb.api.types import Schema, FtsIndexConfig, VectorIndexConfig, HnswIndexConfig

    schema = Schema()
    schema.delete_index(config=FtsIndexConfig(), key="#document")
    schema.create_index(config=VectorIndexConfig(space="cosine", hnsw=HnswIndexConfig(ef_search=HNSW_EF_SEARCH)))
    return schema


def _cleanup_unused_chroma_segment_dirs() -> int:
    """删除 Chroma 集合重建后残留在磁盘上的旧 HNSW segment 目录 (仅保留当前 segments 表引用项)。

    返回仍未能删除的旧目录数量 (Windows 下旧句柄尚未释放时 rmtree 会失败, 可重试)。
    """
    import sqlite3

    root = chroma_dir()
    db = root / "chroma.sqlite3"
    if not db.exists():
        return 0
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        active = {row[0] for row in con.execute("select id from segments")}
        con.close()
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 读取 Chroma segments 失败, 跳过旧目录清理: %s", error)
        return 0
    leftover = 0
    for child in root.iterdir():
        if child.is_dir() and child.name not in active:
            try:
                shutil.rmtree(child)
            except OSError:
                leftover += 1
    return leftover


def get_collection():
    global _collection, _chroma_client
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
                _chroma_client = client
                try:
                    collection = client.get_collection(name=COLLECTION_NAME)
                except Exception:  # noqa: BLE001
                    collection = client.create_collection(name=COLLECTION_NAME, schema=_new_chroma_schema())
                try:
                    hnsw_cfg = (collection.configuration or {}).get("hnsw") or {}
                    current_ef = int(hnsw_cfg.get("ef_search") or 0)
                    if current_ef != HNSW_EF_SEARCH:
                        collection.modify(configuration={"hnsw": {"ef_search": HNSW_EF_SEARCH}})
                        # modify 后重新取 collection, 确保当前进程的查询句柄立即生效
                        collection = client.get_collection(name=COLLECTION_NAME)
                        logger.info(
                            "[Knowledge] HNSW ef_search 已调整: %s -> %s",
                            current_ef, HNSW_EF_SEARCH,
                        )
                except Exception as error:  # noqa: BLE001
                    logger.warning("[Knowledge] 调整 HNSW ef_search 失败 (保持原配置): %s", error)
                _collection = collection
                # 启动时清理上次删除/重建遗留的旧 HNSW segment 目录 (新进程不会映射旧文件)
                try:
                    _cleanup_unused_chroma_segment_dirs()
                except Exception as error:  # noqa: BLE001
                    logger.debug("[Knowledge] 启动清理旧 Chroma 目录失败 (忽略): %s", error)
    return _collection


def compact_collection(
    keep_doc_ids: list[str] | None = None,
    expected_live: int | None = None,
) -> dict[str, Any]:
    """重建 Chroma 集合, 回收大文档删除后 HNSW 图/SQLite 的空间与删除标记。

    两种模式:
    - keep_doc_ids 为 None: 复制旧集合中所有存活片段 (调用方已先 delete)。
    - keep_doc_ids 为列表: 不调用旧集合 delete, 只复制列出的剩余文档片段到新集合后
      直接替换旧集合; 删除 10MB 单文档且剩余片段较少时, 跳过 Chroma 逐条删除 (约 8s)。

    只搬运已存向量与元数据, 不重新向量化, 不改动原文/稀疏索引;
    调用方需持有 _write_lock。
    """
    global _collection
    import numpy as np

    t0 = time.perf_counter()
    old_coll = get_collection()
    live_before = int(expected_live) if expected_live is not None else int(old_coll.count())
    client = _chroma_client
    if client is None:
        raise RuntimeError("Chroma 客户端尚未初始化")
    tmp_name = f"{COLLECTION_NAME}_compact_tmp"
    try:
        client.delete_collection(name=tmp_name)
    except Exception:  # noqa: BLE001
        pass
    tmp = client.create_collection(name=tmp_name, schema=_new_chroma_schema())
    copied = 0
    old_deleted = False
    try:
        page = 4096 if keep_doc_ids is not None else 2048
        if keep_doc_ids is not None:
            doc_filters = [{"docId": str(doc_id)} for doc_id in keep_doc_ids if doc_id]
        else:
            doc_filters = [None]
        for where in doc_filters:
            offset = 0
            while True:
                kwargs: dict[str, Any] = {"include": ["embeddings", "metadatas"], "limit": page, "offset": offset}
                if where is not None:
                    kwargs["where"] = where
                res = old_coll.get(**kwargs)
                ids = res.get("ids") or []
                if not ids:
                    break
                embeddings = res.get("embeddings")
                embeddings = np.asarray(embeddings, dtype=np.float32) if embeddings is not None else None
                if embeddings is None or len(embeddings) != len(ids):
                    raise RuntimeError("重建向量库时读取 embeddings 数量异常")
                tmp.add(
                    ids=ids,
                    embeddings=embeddings,
                    metadatas=res.get("metadatas") or [None] * len(ids),
                )
                copied += len(ids)
                offset += len(ids)
                if len(ids) < page:
                    break
        if copied != live_before:
            raise RuntimeError(f"重建向量库条数不一致: live={live_before} copied={copied}")
        try:
            client.delete_collection(name=COLLECTION_NAME)
            old_deleted = True
        except Exception:
            raise
        tmp.modify(name=COLLECTION_NAME)
    except Exception:
        # 旧集合尚未删除时清理临时集合, 避免残留; 旧集合保持可用
        if not old_deleted:
            try:
                client.delete_collection(name=tmp_name)
            except Exception:
                pass
        raise
    new_coll = client.get_collection(name=COLLECTION_NAME)
    try:
        new_coll.modify(configuration={"hnsw": {"ef_search": HNSW_EF_SEARCH}})
        new_coll = client.get_collection(name=COLLECTION_NAME)
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 重建后调整 HNSW ef_search 失败 (保持原配置): %s", error)
    _collection = new_coll
    # 显式释放旧集合/临时句柄; Windows 上旧 HNSW 文件可能仍被内存映射,
    # 这里只做一次非阻塞清理, 删除失败时留到下次启动由启动清理回收, 不再 sleep 等待。
    old_coll = None
    tmp = None
    import gc

    gc.collect()
    leftover = 0
    try:
        leftover = _cleanup_unused_chroma_segment_dirs()
    except Exception as error:  # noqa: BLE001
        logger.debug("[Knowledge] 清理旧 Chroma 目录失败 (忽略): %s", error)
    if leftover:
        logger.info("[Knowledge] 旧向量段目录将在下次启动时清理: %d 个", leftover)
    info = {
        "liveChunks": copied,
        "elapsedSeconds": round(time.perf_counter() - t0, 2),
        "chromaBytes": _dir_size_bytes(chroma_dir()),
        "mode": "copy-remaining" if keep_doc_ids is not None else "compact",
    }
    logger.info("[Knowledge] 向量库已重建回收: %d 片段 | 模式=%s | 耗时 %.2fs | 目录 %.1f MB",
                copied, info["mode"], info["elapsedSeconds"], info["chromaBytes"] / 1024 / 1024)
    return info


def _dir_size_bytes(path: Path) -> int:
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


# ---------------------------------------------------------------------------
# BM25 稀疏索引持久化: 构建 / 加载 / 预热
# ---------------------------------------------------------------------------

def _build_sparse_from_collection(doc_id: str) -> "knowledge_sparse.SparseDocIndex | None":
    """从 Chroma 拉取单篇文档全部片段并构建持久化稀疏索引 (旧数据首次升级/文件缺失时兜底)"""
    manifest_doc = next((d for d in _read_manifest() if d.get("id") == doc_id), None)
    if manifest_doc is not None and manifest_doc.get("vectorStore") == "compact-int8":
        # 紧凑索引文档不在 Chroma 中, 稀疏索引缺失时直接从保存的原始 docx 重新切分补建
        stored_path = files_dir() / f"{doc_id}.docx"
        if not stored_path.exists():
            return None
        doc_name = str(manifest_doc.get("name") or doc_id)
        _char_count, chunks = prepare_docx_chunks(stored_path)
        if not chunks:
            return None
        knowledge_sparse.build_sparse_artifacts(
            sparse_dir(),
            doc_id,
            doc_name,
            list(range(len(chunks))),
            chunks,
        )
        return knowledge_sparse.SparseDocIndex.load(sparse_dir() / doc_id)
    collection = get_collection()
    result = _fetch_all_rows(collection, where={"docId": doc_id}, include=["documents", "metadatas"])
    ids = result.get("ids") or []
    documents = result.get("documents") or []
    metadatas = result.get("metadatas") or []
    if not ids:
        return None
    doc_name = ""
    for meta in metadatas:
        meta = meta or {}
        doc_name = str(meta.get("docName") or "")
        if doc_name:
            break
    if not doc_name:
        manifest_doc = next((d for d in _read_manifest() if d.get("id") == doc_id), None)
        doc_name = str((manifest_doc or {}).get("name") or doc_id)
    rows: list[tuple[int, str, str]] = []
    if any(str(text or "").strip() for text in documents):
        # 旧数据: Chroma 中保存了 fragments 原文
        for text, meta in zip(documents, metadatas):
            meta = meta or {}
            try:
                chunk_index = int(meta.get("chunkIndex") or 0)
            except (TypeError, ValueError):
                chunk_index = 0
            rows.append((chunk_index, str(text or ""), str(meta.get("docName") or doc_name)))
        rows.sort(key=lambda item: item[0])
    else:
        # 新数据: Chroma 只存向量/元数据, 原文从持久化保存的原始 docx 重新解析切分
        stored_path = files_dir() / f"{doc_id}.docx"
        if not stored_path.exists():
            return None
        _char_count, chunks = prepare_docx_chunks(stored_path)
        rows = [(i, str(text), doc_name) for i, text in enumerate(chunks)]
    knowledge_sparse.build_sparse_artifacts(
        sparse_dir(),
        doc_id,
        doc_name,
        [item[0] for item in rows],
        [item[1] for item in rows],
    )
    return knowledge_sparse.SparseDocIndex.load(sparse_dir() / doc_id)


def _get_or_load_sparse_doc(doc_id: str) -> "knowledge_sparse.SparseDocIndex | None":
    """获取单篇文档的稀疏索引: 内存缓存 -> 磁盘持久化文件 -> 从 Chroma 重建兜底"""
    doc_id = str(doc_id or "").strip()
    if not valid_doc_id(doc_id):
        return None
    with _sparse_lock:
        cached = _sparse_docs.get(doc_id)
        if cached is not None:
            return cached
        event = _sparse_load_events.get(doc_id)
        if event is None:
            event = threading.Event()
            _sparse_load_events[doc_id] = event
            is_loader = True
        else:
            is_loader = False
    if not is_loader:
        # 并发首问: 等另一个线程把同篇文档加载/构建完, 不重复加载
        event.wait(timeout=180)
        with _sparse_lock:
            cached = _sparse_docs.get(doc_id)
        return cached
    try:
        path = sparse_dir() / doc_id
        index: "knowledge_sparse.SparseDocIndex | None" = None
        if (path / "meta.json").exists():
            try:
                index = knowledge_sparse.SparseDocIndex.load(path)
            except Exception as error:  # noqa: BLE001
                logger.warning("[Knowledge] 稀疏索引损坏, 将从向量库重建: %s (%s)", doc_id, error)
        if index is None:
            t0 = time.perf_counter()
            index = _build_sparse_from_collection(doc_id)
            if index is not None:
                logger.info(
                    "[Knowledge] 已从向量库补建稀疏索引: %s | 耗时 %.1fs",
                    doc_id, time.perf_counter() - t0,
                )
        if index is not None:
            with _sparse_lock:
                existing = _sparse_docs.get(doc_id)
                if existing is not None:
                    index.close()
                    index = existing
                else:
                    _sparse_docs[doc_id] = index
        return index
    finally:
        with _sparse_lock:
            current = _sparse_load_events.get(doc_id)
            if current is event:
                _sparse_load_events.pop(doc_id, None)
        event.set()


def _start_sparse_build(
    doc_id: str,
    doc_name: str,
    chunks: list[str],
) -> tuple[threading.Thread, threading.Event, dict[str, Any]]:
    """在后台线程构建并落盘稀疏索引 (解析完成后立即启动, 与向量化并行)"""
    cancel = threading.Event()
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["meta"] = knowledge_sparse.build_sparse_artifacts(
                sparse_dir(),
                doc_id,
                doc_name,
                list(range(len(chunks))),
                chunks,
                cancel_event=cancel,
            )
        except knowledge_sparse.SparseBuildCancelled:
            result["cancelled"] = True
        except Exception as error:  # noqa: BLE001
            result["error"] = error
            logger.warning(
                "[Knowledge] 后台稀疏索引构建失败: %s | %s: %s",
                doc_id, type(error).__name__, error,
            )

    thread = threading.Thread(target=run, name=f"kb-sparse-{doc_id}", daemon=True)
    thread.start()
    return thread, cancel, result


def _finish_sparse_build(
    doc_id: str,
    thread: threading.Thread,
    cancel: threading.Event,
    result: dict[str, Any],
    cancel_on_wait: bool = False,
) -> dict[str, Any] | None:
    """等待后台稀疏索引构建完成 (正常入库时它早已在向量化期间完成)"""
    if cancel_on_wait:
        cancel.set()
    if thread.is_alive():
        t0 = time.perf_counter()
        thread.join()
        waited = time.perf_counter() - t0
        if waited > 0.5:
            logger.info("[Knowledge] 等待后台稀疏索引构建收尾: %s | %.1fs", doc_id, waited)
    if result.get("cancelled") or result.get("error"):
        return None
    return result.get("meta")


def _prewarm_sparse_docs(doc_ids: list[str]) -> dict[str, Any]:
    """预热指定文档的稀疏索引到内存 (入库/重建完成后调用, 让首次提问直接命中)"""
    t0 = time.perf_counter()
    warmed = 0
    for doc_id in doc_ids:
        try:
            doc = _get_or_load_sparse_doc(doc_id)
            if doc is not None:
                warmed += 1
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 预热稀疏索引失败 %s: %s", doc_id, error)
    return {"warmed": warmed, "seconds": round(time.perf_counter() - t0, 3)}


def warmup_runtime() -> dict[str, Any]:
    """服务启动预热: 加载/补建全部文档稀疏索引, 预加载本地向量模型 (不触发联网下载)。"""
    t0 = time.perf_counter()
    result: dict[str, Any] = {
        "sparseDocs": 0,
        "sparseBuilt": False,
        "embedderWarmed": False,
    }
    docs = _read_manifest()
    for item in docs:
        doc_id = str(item.get("id") or "")
        if not valid_doc_id(doc_id):
            continue
        existed = (sparse_dir() / doc_id / "meta.json").exists()
        try:
            index = _get_or_load_sparse_doc(doc_id)
            if index is not None:
                result["sparseDocs"] += 1
                if not existed:
                    result["sparseBuilt"] = True
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 启动加载稀疏索引失败 %s: %s", doc_id, error)
    # 预热整库组合视图, 避免首次整库检索再拼装
    try:
        _get_sparse_index([])
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 启动预热整库稀疏视图失败 (忽略): %s", error)
    # 预加载向量模型并做一次真实 embed_query (触发 ONNX/DirectML 模型初始化, 避免首问再等)
    warm_vector: list[float] | None = None
    try:
        model_file = _model_dir() / "model_optimized.onnx"
        if model_file.exists():
            t_model = time.perf_counter()
            warm_vector = get_embeddings().embed_query("预热")
            result["embedderWarmed"] = True
            result["embedderLoadSeconds"] = round(time.perf_counter() - t_model, 3)
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 启动预热向量模型失败 (忽略): %s", error)
    # 预加载 Chroma 客户端/集合/HNSW 索引, 避免服务重启后首问再等 2~3 秒初始化
    try:
        t_chroma = time.perf_counter()
        coll = get_collection()
        coll.count()
        if warm_vector is not None:
            coll.query(query_embeddings=[warm_vector], n_results=1, include=["distances"])
        result["chromaWarmed"] = True
        result["chromaLoadSeconds"] = round(time.perf_counter() - t_chroma, 3)
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 启动预热向量库失败 (忽略): %s", error)
    # 预热紧凑向量索引 (本地 GPU Worker 入库的新文档), 避免重启后首问再加载矩阵
    compact_docs = [d for d in docs if d.get("vectorStore") == "compact-int8"]
    if compact_docs:
        try:
            t_compact = time.perf_counter()
            info = knowledge_compact.preload_docs(compact_dir(), compact_docs)
            result["compactDocs"] = int(info.get("documents") or 0)
            result["compactLoadSeconds"] = round(time.perf_counter() - t_compact, 3)
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 启动预热紧凑向量索引失败 (忽略): %s", error)
    result["seconds"] = round(time.perf_counter() - t0, 3)
    return result


# ---------------------------------------------------------------------------
# 业务操作: 权限 / 列表 / 入库 / 删除 / 检索
# ---------------------------------------------------------------------------

ACCESS_MODES = ("restricted", "public")


def _normalize_access(doc: dict[str, Any]) -> dict[str, Any]:
    """读取文档访问控制配置 (兼容旧文档: 缺省视为「仅管理员 + 已授权用户」)"""
    mode = doc.get("accessMode")
    mode = mode if mode in ACCESS_MODES else "restricted"
    allowed: list[str] = []
    raw_users = doc.get("allowedUsers")
    if isinstance(raw_users, list):
        for item in raw_users:
            name = str(item or "").strip()
            if name and name not in allowed:
                allowed.append(name)
    return {
        "mode": mode,
        "allowedUsers": allowed,
        "owner": str(doc.get("ownerUsername") or "").strip(),
    }


def can_access_doc(user: dict[str, Any] | None, doc: dict[str, Any] | None) -> bool:
    """当前用户是否有权检索/使用该知识库文档: 管理员始终可用; 普通用户需文档为公开或已被授权"""
    if not isinstance(user, dict) or not user.get("username") or not isinstance(doc, dict):
        return False
    if user.get("role") == "admin":
        return True
    access = _normalize_access(doc)
    if access["mode"] == "public":
        return True
    return user.get("username") in access["allowedUsers"]


def accessible_doc_ids(user: dict[str, Any] | None) -> list[str]:
    """当前用户可访问的文档 ID 列表"""
    if not isinstance(user, dict) or not user.get("username"):
        return []
    with _manifest_lock:
        docs = _read_manifest()
    return [str(d.get("id")) for d in docs if d.get("id") and can_access_doc(user, d)]


def get_document(doc_id: str) -> dict[str, Any] | None:
    with _manifest_lock:
        docs = _read_manifest()
    return next((d for d in docs if d.get("id") == doc_id), None)


def set_document_permissions(
    doc_id: str,
    mode: str = "restricted",
    allowed_users: list[str] | None = None,
) -> dict[str, Any] | None:
    """设置知识库文档的访问权限 (仅管理员可调用, 由路由层校验)"""
    if mode not in ACCESS_MODES:
        raise ValueError("不支持的权限模式")
    clean_users: list[str] = []
    for item in allowed_users or []:
        name = str(item or "").strip()
        if name and name not in clean_users:
            clean_users.append(name)
    with _manifest_lock:
        docs = _read_manifest()
        target = next((d for d in docs if d.get("id") == doc_id), None)
        if target is None:
            return None
        target["accessMode"] = mode
        target["allowedUsers"] = clean_users
        target["permissionsUpdatedAt"] = _now_ms()
        _write_manifest(docs)
        updated = dict(target)
    logger.info(
        "[Knowledge] 更新文档权限: %s | mode=%s | allowedUsers=%s",
        doc_id, mode, ",".join(clean_users) or "-",
    )
    return updated


def remove_user_permissions(username: str) -> int:
    """用户被删除后, 从所有知识库文档的授权名单中移除该用户"""
    name = str(username or "").strip()
    if not name:
        return 0
    with _manifest_lock:
        docs = _read_manifest()
        changed = 0
        for doc in docs:
            users = doc.get("allowedUsers")
            if isinstance(users, list) and name in users:
                doc["allowedUsers"] = [u for u in users if u != name]
                doc["permissionsUpdatedAt"] = _now_ms()
                changed += 1
        if changed:
            _write_manifest(docs)
    return changed


def list_documents(user: dict[str, Any] | None = None) -> dict[str, Any]:
    """文档列表: 传入 user 时只返回该用户有权访问的文档 (管理员可见全部并附带权限配置)"""
    docs = _read_manifest()
    if user is not None:
        is_admin = user.get("role") == "admin"
        visible: list[dict[str, Any]] = []
        for doc in docs:
            if not can_access_doc(user, doc):
                continue
            item = dict(doc)
            access = _normalize_access(doc)
            if is_admin:
                item["access"] = access
            else:
                item["access"] = {"mode": access["mode"], "granted": True}
            visible.append(item)
        docs = visible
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


def _stream_embed_and_add(
    collection: Any,
    doc_id: str,
    name: str,
    chunks: list[str],
    progress_cb: ProgressCallback | None = None,
) -> int:
    """流式向量化 + 分批写库, 返回向量维度。

    - GPU (DirectML) 按窗口 (4096 片段) 向量化, 每窗计算完立即写入 Chroma;
    - 写库批次与窗口对齐 (默认 4096), 92k 向量约 23 次 add, 减少 HNSW 事务/同步开销;
    - 写库放在主流程同步执行: 实测 Chroma add 在 Python 线程中长时间持有 GIL, 另开写库线程
      与 GPU 推理并发反而让向量化从 92s 拖慢到 164s (总耗时比串行更差), 因此保持串行;
    - 向量内存占用恒定为一个窗口 (~8MB), 并实时上报 片段数 / 百分比 / 剩余时间。
    """
    import numpy as np

    total = len(chunks)
    batch_size = EMBED_BATCH_SIZE
    write_batch_size = max(batch_size, EMBED_WRITE_BATCH_SIZE)
    use_worker = knowledge_worker.enabled()
    if use_worker:
        knowledge_worker.ensure_available()
        embedder = None
        engine = "gpu-worker"
    else:
        embedder = get_embeddings()
        engine = str(getattr(embedder, "device", "unknown"))
    state: dict[str, Any] = {"embedded": 0, "stored": 0, "dim": 0}
    write_stats: dict[str, Any] = {"seconds": 0.0, "calls": 0}
    pending: dict[str, Any] = {"start": None, "blocks": []}

    def report() -> None:
        if progress_cb is None:
            return
        try:
            progress_cb({
                "status": "embedding",
                "embeddedChunks": state["embedded"],
                "storedChunks": state["stored"],
                "totalChunks": total,
                "embedEngine": engine,
            })
        except Exception as error:  # noqa: BLE001
            logger.debug("[Knowledge] 进度回调异常: %s", error)

    def flush_pending() -> None:
        if pending["start"] is None or not pending["blocks"]:
            return
        start = int(pending["start"])
        blocks = pending["blocks"]
        vectors = blocks[0] if len(blocks) == 1 else np.concatenate(blocks, axis=0)
        docs = chunks[start:start + len(vectors)]
        pending["start"] = None
        pending["blocks"] = []
        count = len(docs)
        t_add = time.perf_counter()
        # Chroma 只保存向量 + 轻量元数据, 不再写入 380 字/条的 documents 文本
        # (92000+ 条中文全文写入 SQLite/FTS 是写库主要耗时之一); 片段原文已由
        # 持久化稀疏索引 texts.bin 保存, 检索命中时按 docId/chunkIndex 按需读取。
        collection.add(
            ids=[f"{doc_id}:{start + i}" for i in range(count)],
            embeddings=vectors,
            metadatas=[
                {"docId": doc_id, "docName": name, "chunkIndex": start + i}
                for i in range(count)
            ],
        )
        write_stats["seconds"] += time.perf_counter() - t_add
        write_stats["calls"] += 1
        state["stored"] += count

    t_pipeline_start = time.perf_counter()
    last_report = [0.0]

    def on_embedded(done: int) -> None:
        state["embedded"] = done
        now = time.perf_counter()
        if done >= total or now - last_report[0] >= 0.2:
            last_report[0] = now
            report()

    if use_worker:
        session = knowledge_worker.create_session(doc_id, name, chunks, VECTOR_DIM)
        window_iter = session.iter_windows(progress_cb=on_embedded)
    else:
        window_iter = embedder.iter_embed_windows(chunks, progress_cb=on_embedded)

    for window_start, window_vectors in window_iter:
        window_docs = chunks[window_start:window_start + len(window_vectors)]
        vectors_arr = np.ascontiguousarray(window_vectors, dtype=np.float32)
        if vectors_arr.ndim != 2 or vectors_arr.shape[0] != len(window_docs):
            raise RuntimeError("向量化返回结果数量异常")
        if not state["dim"]:
            state["dim"] = int(vectors_arr.shape[1])
            if state["dim"] != VECTOR_DIM:
                logger.warning("[Knowledge] 向量维度 %d 与配置 %d 不一致", state["dim"], VECTOR_DIM)
        state["embedded"] = max(int(state["embedded"]), window_start + len(window_docs))
        if pending["start"] is None:
            pending["start"] = window_start
        pending["blocks"].append(vectors_arr)
        pending_count = sum(len(block) for block in pending["blocks"])
        if pending_count >= write_batch_size:
            flush_pending()
        last_report[0] = time.perf_counter()
        report()
    flush_pending()

    total_seconds = time.perf_counter() - t_pipeline_start
    write_seconds = float(write_stats["seconds"])
    embed_seconds = max(0.0, total_seconds - write_seconds)
    if total:
        logger.info(
            "[Knowledge] 向量化完成: %d 片段 (已写库 %d) | 设备=%s | GPU向量化 %.1fs + 写库 %.1fs (%d 次 add) = %.1fs (等效 %.1f 片段/s)",
            total, int(state["stored"]), engine,
            embed_seconds, write_seconds, int(write_stats["calls"]),
            total_seconds, total / max(total_seconds, 1e-6),
        )
    return int(state["dim"])


def _stream_embed_and_compact_index(
    doc_id: str,
    name: str,
    chunks: list[str],
    progress_cb: ProgressCallback | None = None,
) -> tuple[int, dict[str, Any]]:
    """本地 GPU Worker 量化构建 + 流式同步紧凑向量索引, 不在 ECS 上构建 Chroma HNSW。

    Worker 每个窗口回传 int8 量化向量 (2.1MB/4096 条) + 每行归一化因子, 比 float16 减半;
    线上只做顺序追加写文件 (约 115MB/22.5 万条), 不再发生 641s 的 Chroma add 写库。
    """
    total = len(chunks)
    knowledge_worker.ensure_available()
    engine = "gpu-worker-local-index"
    state: dict[str, Any] = {"embedded": 0, "stored": 0}
    writer = knowledge_compact.CompactWriter(compact_dir(), doc_id, name, total, VECTOR_DIM)

    def report() -> None:
        if progress_cb is None:
            return
        try:
            progress_cb({
                "status": "embedding",
                "embeddedChunks": state["embedded"],
                "storedChunks": state["stored"],
                "totalChunks": total,
                "embedEngine": engine,
            })
        except Exception as error:  # noqa: BLE001
            logger.debug("[Knowledge] 进度回调异常: %s", error)

    t_pipeline_start = time.perf_counter()
    session = None
    try:
        session = knowledge_worker.create_session(doc_id, name, chunks, VECTOR_DIM, encoding="int8")
        report()

        def on_embedded(done: int) -> None:
            state["embedded"] = max(int(state["embedded"]), int(done))

        for start, payload in session.iter_windows(progress_cb=on_embedded):
            if not isinstance(payload, dict) or payload.get("encoding") != "int8":
                raise RuntimeError("GPU Worker 未按紧凑索引编码回传向量")
            codes = payload.get("codes")
            inv_norms = payload.get("invNorms")
            if codes is None or inv_norms is None:
                raise RuntimeError("GPU Worker 回传向量数据不完整")
            count = int(codes.shape[0])
            state["embedded"] = max(int(state["embedded"]), int(start) + count)
            writer.append(int(start), codes, inv_norms)
            state["stored"] += count
            report()
        writer.finish()
    except Exception:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
        writer.abort()
        raise

    total_seconds = time.perf_counter() - t_pipeline_start
    write_seconds = float(writer.write_seconds)
    embed_seconds = max(0.0, total_seconds - write_seconds)
    if total:
        logger.info(
            "[Knowledge] 本地索引同步完成: %d 片段 (已写索引 %d) | 设备=%s | GPU向量化+回传 %.1fs + 写紧凑索引 %.1fs = %.1fs (等效 %.1f 片段/s)",
            total, int(state["stored"]), engine,
            embed_seconds, write_seconds, total_seconds, total / max(total_seconds, 1e-6),
        )
    return VECTOR_DIM, {
        "writeSeconds": round(write_seconds, 3),
        "totalSeconds": round(total_seconds, 3),
    }


_content_hash_cache: dict[str, tuple[int, int, str]] = {}


def content_sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _stored_file_hash(path: Path) -> str:
    stat = path.stat()
    key = str(path)
    cached = _content_hash_cache.get(key)
    if cached and cached[0] == stat.st_size and cached[1] == stat.st_mtime_ns:
        return cached[2]
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    _content_hash_cache[key] = (stat.st_size, stat.st_mtime_ns, digest)
    return digest


def find_duplicate_document(content: bytes) -> dict[str, Any] | None:
    """按原始 docx 内容哈希查找已有文档; 重复上传直接复用已有向量索引。

    向 Chroma HNSW 中重复插入完全相同的向量会引发严重的路径回退 (实测 92,875 条
    相同向量写库从 ~75s 恶化到 ~301s), 因此上传前按 SHA-256 做内容去重。
    """
    wanted = content_sha256(content)
    for doc in _read_manifest():
        doc_id = str(doc.get("id") or "")
        if not valid_doc_id(doc_id):
            continue
        if doc.get("contentHash") == wanted:
            return doc
        stored = files_dir() / f"{doc_id}.docx"
        if not stored.exists():
            continue
        try:
            if _stored_file_hash(stored) == wanted:
                return doc
        except OSError:
            continue
    return None


def add_document(
    filename: str,
    content: bytes,
    progress_cb: ProgressCallback | None = None,
    doc_id: str | None = None,
    owner_username: str = "",
    access_mode: str = "restricted",
    allowed_users: list[str] | None = None,
) -> dict[str, Any]:
    """解析上传的 Word 文档 -> 章节感知语义切分 -> 流式向量化+并发写入 Chroma, 返回文档信息"""
    global _index_generation
    name = _clean_filename(filename)
    if not is_supported_document(name):
        raise ValueError("目前仅支持 Word 文档（.docx）")
    if not content:
        raise ValueError("上传的文件内容为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError(f"文件过大，单个文档不能超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB")

    doc_id = doc_id or f"doc-{_now_ms()}-{uuid.uuid4().hex[:6]}"
    if not valid_doc_id(doc_id):
        raise ValueError("非法的文档 ID")
    stored_path = files_dir() / f"{doc_id}.docx"

    def report(payload: dict[str, Any]) -> None:
        if progress_cb is None:
            return
        try:
            progress_cb(payload)
        except Exception as error:  # noqa: BLE001
            logger.debug("[Knowledge] 进度回调异常: %s", error)

    with _write_lock:
        if knowledge_worker.enabled():
            knowledge_worker.ensure_available()
        stored_path.write_bytes(content)
        use_compact = _use_compact_index()
        coll = None
        compact_stats: dict[str, Any] | None = None
        sparse_thread: threading.Thread | None = None
        sparse_cancel: threading.Event | None = None
        sparse_result: dict[str, Any] = {}
        t_start = time.time()
        try:
            report({"status": "parsing", "documentId": doc_id})
            char_count, chunks = prepare_docx_chunks(stored_path)
            if not chunks:
                raise ValueError("文档内容过短，无法切分出有效片段")
            t_parse = time.time()
            logger.info(
                "[Knowledge] 解析完成: %s | 字符 %d | 片段 %d | 耗时 %.1fs",
                name, char_count, len(chunks), t_parse - t_start,
            )
            report({
                "status": "embedding",
                "documentId": doc_id,
                "totalChunks": len(chunks),
                "embeddedChunks": 0,
                "storedChunks": 0,
            })

            # 解析完成后立即在后台构建稀疏索引 (与 GPU 向量化/索引同步并行), 入库完成时即可直接加载
            sparse_thread, sparse_cancel, sparse_result = _start_sparse_build(doc_id, name, chunks)
            if use_compact:
                vector_dim, compact_stats = _stream_embed_and_compact_index(doc_id, name, chunks, progress_cb)
            else:
                coll = get_collection()
                vector_dim = _stream_embed_and_add(coll, doc_id, name, chunks, progress_cb)
        except Exception:
            if sparse_cancel is not None:
                sparse_cancel.set()
            if sparse_thread is not None:
                sparse_thread.join(timeout=1.5)
            stored_path.unlink(missing_ok=True)
            _remove_sparse_dir(doc_id)
            if use_compact:
                knowledge_compact.remove_doc(compact_dir(), doc_id)
            if coll is not None:
                try:
                    coll.delete(where={"docId": doc_id})
                except Exception:  # noqa: BLE001
                    pass
            raise

        # 向量化完成后, 稀疏索引后台线程通常已经完成; 等它落盘后再写 manifest, 保证对外可见时索引就绪
        sparse_meta = None
        if sparse_thread is not None and sparse_cancel is not None:
            sparse_meta = _finish_sparse_build(doc_id, sparse_thread, sparse_cancel, sparse_result)

        now = _now_ms()
        doc = {
            "id": doc_id,
            "name": name,
            "size": len(content),
            "contentHash": content_sha256(content),
            "charCount": char_count,
            "chunkCount": len(chunks),
            "chunkSize": CHUNK_SIZE,
            "chunkOverlap": CHUNK_OVERLAP,
            "embeddingModel": EMBEDDING_MODEL_NAME,
            "vectorDim": vector_dim or VECTOR_DIM,
            "vectorStore": "compact-int8" if use_compact else "chroma",
            "createdAt": now,
            "updatedAt": now,
            # 权限: 默认仅管理员 + 后续被授权的用户可检索
            "ownerUsername": str(owner_username or "").strip(),
            "accessMode": access_mode if access_mode in ACCESS_MODES else "restricted",
            "allowedUsers": [
                str(u).strip() for u in (allowed_users or []) if str(u or "").strip()
            ],
        }
        docs = _read_manifest()
        docs.append(doc)
        _write_manifest(docs)
        _index_generation += 1
        _sparse_cache.clear()
        t_done = time.time()
        work_seconds = max(0.001, t_done - t_parse)
        logger.info(
            "[Knowledge] 入库耗时: 解析切分 %.1fs | 向量化+写入 %.1fs (等效 %.0f 片段/s) | 总计 %.1fs",
            t_parse - t_start,
            work_seconds,
            len(chunks) / work_seconds,
            t_done - t_start,
        )
        if sparse_meta is None:
            logger.warning("[Knowledge] 稀疏索引未就绪, 将回退从向量库补建: %s", doc_id)
        prewarm = _prewarm_sparse_docs([doc_id])
        compact_preload = {"seconds": 0.0}
        if use_compact:
            compact_preload = knowledge_compact.preload_docs(compact_dir(), [doc])
        logger.info(
            "[Knowledge] 入库完成: id=%s name=%s chunks=%d vectorStore=%s | 稀疏索引预热 %.2fs | 紧凑索引预热 %.2fs",
            doc_id, name, len(chunks), doc.get("vectorStore"),
            float(prewarm.get("seconds") or 0.0),
            float(compact_preload.get("seconds") or 0.0),
        )
        return doc


def cleanup_orphans() -> dict[str, Any]:
    """清理上次进程异常退出遗留的未完成入库文件与向量片段 (仅清理清单里不存在的 docId)"""
    known = {str(d.get("id")) for d in _read_manifest() if d.get("id")}
    removed: list[str] = []
    for stored in files_dir().glob("doc-*.docx"):
        doc_id = stored.stem
        if doc_id in known:
            continue
        try:
            get_collection().delete(where={"docId": doc_id})
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 清理残留向量失败 %s: %s", doc_id, error)
        stored.unlink(missing_ok=True)
        _remove_sparse_dir(doc_id)
        removed.append(doc_id)
    # 清理稀疏索引目录: 未在清单中的孤儿目录, 以及上次异常退出遗留的临时构建目录
    _remove_sparse_orphans(known)
    # 清理紧凑向量索引目录: 未在清单中的孤儿目录, 以及异常退出遗留的 .tmp-/.old- 目录
    try:
        knowledge_compact.cleanup_orphans(compact_dir(), known)
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 清理孤儿紧凑索引失败 (忽略): %s", error)
    if removed:
        logger.info("[Knowledge] 已清理未完成入库的残留文件: %s", removed)
    return {"removed": removed}


def _remove_sparse_orphans(known: set[str]) -> list[str]:
    root = sparse_dir()
    removed: list[str] = []
    try:
        entries = list(root.iterdir())
    except OSError:
        return removed
    for entry in entries:
        if not entry.is_dir():
            continue
        name = entry.name
        if name.startswith("."):
            # .tmp-* / .old-*: 进程异常退出时未完成的构建
            shutil.rmtree(entry, ignore_errors=True)
            continue
        if name not in known:
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(name)
    if removed:
        logger.info("[Knowledge] 已清理孤儿稀疏索引目录: %s", removed)
    return removed


def reindex_document(doc_id: str) -> dict[str, Any]:
    """按最新的章节感知切分规则重新索引单篇文档 (复用已保存的原始 docx, 不改变 docId/名称)"""
    global _index_generation
    if not valid_doc_id(doc_id):
        raise ValueError("非法的文档 ID")
    cleanup_legacy: tuple[str, int, str] | None = None
    with _write_lock:
        if knowledge_worker.enabled():
            knowledge_worker.ensure_available()
        docs = _read_manifest()
        doc = next((d for d in docs if d.get("id") == doc_id), None)
        if doc is None:
            raise ValueError("文档不存在")
        doc_name = str(doc.get("name") or doc_id)
        stored_path = files_dir() / f"{doc_id}.docx"
        if not stored_path.exists():
            raise ValueError("原始 Word 文件不存在, 无法重建索引")
        char_count, chunks = prepare_docx_chunks(stored_path)
        if not chunks:
            raise ValueError("文档内容过短，无法切分出有效片段")
        # 重建前先释放旧的内存稀疏索引/紧凑索引 (避免 Windows/句柄占用导致原子替换失败)
        _evict_sparse_doc(doc_id)
        use_compact = _use_compact_index()
        was_compact = doc.get("vectorStore") == "compact-int8"
        if use_compact:
            knowledge_compact.evict(doc_id)
        sparse_thread, sparse_cancel, sparse_result = _start_sparse_build(doc_id, doc_name, chunks)
        try:
            if use_compact:
                vector_dim, _compact_stats = _stream_embed_and_compact_index(doc_id, doc_name, chunks)
            else:
                coll = get_collection()
                coll.delete(where={"docId": doc_id})
                knowledge_compact.remove_doc(compact_dir(), doc_id)
                # 复用异步入库同一套流式链路: DirectML GPU 向量化 + 分批同步写库
                vector_dim = _stream_embed_and_add(coll, doc_id, doc_name, chunks)
            now = _now_ms()
            updated = {
                **doc,
                "charCount": char_count,
                "chunkCount": len(chunks),
                "chunkSize": CHUNK_SIZE,
                "chunkOverlap": CHUNK_OVERLAP,
                "embeddingModel": EMBEDDING_MODEL_NAME,
                "vectorDim": vector_dim or VECTOR_DIM,
                "vectorStore": "compact-int8" if use_compact else "chroma",
                "updatedAt": now,
            }
            _write_manifest([updated if d.get("id") == doc_id else d for d in docs])
        except Exception:
            sparse_cancel.set()
            sparse_thread.join(timeout=1.5)
            raise
        sparse_meta = _finish_sparse_build(doc_id, sparse_thread, sparse_cancel, sparse_result)
        _index_generation += 1
        _sparse_cache.clear()
        if sparse_meta is None:
            # 新稀疏索引未生成时, 删掉旧文件避免与新片段错配, 首次提问会回退从向量库/原始文档补建
            _remove_sparse_dir(doc_id)
            logger.warning("[Knowledge] 重建时稀疏索引未就绪, 将回退补建: %s", doc_id)
        prewarm = _prewarm_sparse_docs([doc_id])
        compact_preload = {"seconds": 0.0}
        if use_compact:
            compact_preload = knowledge_compact.preload_docs(compact_dir(), [updated])
            if not was_compact:
                cleanup_legacy = (doc_id, int(doc.get("chunkCount") or 0), doc_name)
        logger.info(
            "[Knowledge] 重建索引完成: id=%s name=%s chunks=%d vectorStore=%s | 稀疏索引预热 %.2fs | 紧凑索引预热 %.2fs",
            doc_id,
            doc_name,
            len(chunks),
            updated.get("vectorStore"),
            float(prewarm.get("seconds") or 0.0),
            float(compact_preload.get("seconds") or 0.0),
        )
    if cleanup_legacy is not None:
        _get_maintenance_executor().submit(_delayed_cleanup_deleted_doc_vectors, *cleanup_legacy)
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


def _get_maintenance_executor():
    global _maintenance_executor
    if _maintenance_executor is None:
        with _maintenance_executor_lock:
            if _maintenance_executor is None:
                from concurrent.futures import ThreadPoolExecutor

                _maintenance_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kb-maint")
    return _maintenance_executor


def _cleanup_deleted_doc_vectors(doc_id: str, removed_chunks: int, doc_name: str = "") -> None:
    """后台清理已删除文档在 Chroma 中的向量, 并在剩余片段较少时重建回收。

    - 剩余片段 <= COMPACT_COPY_MAX_CHUNKS: 只复制剩余文档到新集合后替换 (约 1s), 跳过逐条 delete;
    - 剩余片段较多 (例如删 19MB 还剩 10MB 文档): 只执行 delete(where), 不再同步重建 9 万+ 片段
      (重建 HNSW 需约 50s, 是删除耗时达到 1~2 分钟的主因); 删除标记由后续启动/小文档重建回收。
    """
    t0 = time.perf_counter()
    with _write_lock:
        docs = _read_manifest()
        keep_ids = [str(d.get("id")) for d in docs if valid_doc_id(d.get("id"))]
        keep_chunks = sum(int(d.get("chunkCount") or 0) for d in docs)
        if removed_chunks >= COMPACT_DELETE_MIN_CHUNKS and keep_chunks <= COMPACT_COPY_MAX_CHUNKS:
            try:
                compact_collection(keep_doc_ids=keep_ids, expected_live=keep_chunks)
                logger.info(
                    "[Knowledge] 后台向量清理完成(快速重建): doc=%s name=%s 剩余=%s 耗时 %.2fs",
                    doc_id, doc_name, keep_chunks, time.perf_counter() - t0,
                )
                return
            except Exception as error:  # noqa: BLE001
                logger.warning("[Knowledge] 后台快速重建失败, 回退逐条删除: %s", error)
        try:
            # 大文档逐条 delete(where) 在 Chroma 原生调用中会长时间占用 GIL, 若在 DELETE
            # 响应发出前启动会拖住弹窗关闭和后续接口; 按 chunkIndex 分批删除, 每批之间短暂
            # 让出执行权, 事件循环可及时发送响应和处理请求。
            coll = get_collection()
            batch_size = 4000
            for start in range(0, max(removed_chunks, 0), batch_size):
                end = min(removed_chunks, start + batch_size)
                coll.delete(
                    where={
                        "$and": [
                            {"docId": doc_id},
                            {"chunkIndex": {"$gte": start}},
                            {"chunkIndex": {"$lt": end}},
                        ]
                    }
                )
                time.sleep(0.01)
            logger.info(
                "[Knowledge] 后台向量清理完成: doc=%s name=%s removed=%s 耗时 %.2fs",
                doc_id, doc_name, removed_chunks, time.perf_counter() - t0,
            )
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 后台删除向量片段失败: doc=%s error=%s", doc_id, error)


def _delayed_cleanup_deleted_doc_vectors(doc_id: str, removed_chunks: int, doc_name: str = "") -> None:
    """延迟启动后台清理, 先让 DELETE 响应写回浏览器并关闭确认弹窗, 再开始占用 Chroma/GIL 的重活。"""
    time.sleep(0.35)
    _cleanup_deleted_doc_vectors(doc_id, removed_chunks, doc_name)


def delete_document(doc_id: str, wait: bool = True) -> bool:
    """删除文档: 先移除清单/原始文件/稀疏索引, 再清理 Chroma 向量。

    API 调用使用 wait=False: 文档立即从列表和检索范围消失, 向量清理/重建在后台线程执行,
    避免删除 19MB (22 万+片段) 文档时同步等待 1~2 分钟。
    """
    global _index_generation
    if not valid_doc_id(doc_id):
        return False
    with _write_lock:
        docs = _read_manifest()
        doc = next((d for d in docs if d.get("id") == doc_id), None)
        if doc is None:
            return False
        removed_chunks = int(doc.get("chunkCount") or 0)
        is_compact = doc.get("vectorStore") == "compact-int8"
        remaining_docs = [d for d in docs if d.get("id") != doc_id]
        (files_dir() / f"{doc_id}.docx").unlink(missing_ok=True)
        _write_manifest(remaining_docs)
        _index_generation += 1
        _evict_sparse_doc(doc_id)
        _remove_sparse_dir(doc_id)
        if is_compact:
            # 紧凑索引直接删目录并清缓存, 无需 Chroma 批量删除/重建, 删除耗时从秒级降到毫秒级
            knowledge_compact.remove_doc(compact_dir(), doc_id)
        doc_name = str(doc.get("name") or "")
        logger.info(
            "[Knowledge] 已删除文档: id=%s name=%s chunks=%s vectorStore=%s 向量清理=%s",
            doc_id, doc_name, removed_chunks, "compact-int8" if is_compact else "chroma",
            "无需清理" if is_compact else ("同步" if wait else "后台"),
        )
    if is_compact:
        return True
    if wait:
        _cleanup_deleted_doc_vectors(doc_id, removed_chunks, doc_name)
    else:
        _get_maintenance_executor().submit(_delayed_cleanup_deleted_doc_vectors, doc_id, removed_chunks, doc_name)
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


def _fill_hit_texts(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从持久化稀疏索引的 texts.bin 按 (docId, chunkIndex) 按需读取命中片段原文"""
    indexes: dict[str, Any] = {}
    for hit in hits:
        doc_id = str(hit.get("docId") or "")
        if not doc_id:
            hit["text"] = ""
            continue
        if doc_id not in indexes:
            try:
                indexes[doc_id] = _get_or_load_sparse_doc(doc_id)
            except Exception as error:  # noqa: BLE001
                logger.warning("[Knowledge] 读取命中片段原文失败 %s: %s", doc_id, error)
                indexes[doc_id] = None
        index = indexes[doc_id]
        if index is None:
            hit["text"] = ""
            continue
        pos = index.local_pos(hit.get("chunkIndex"))
        hit["text"] = index.get_text(pos) if pos is not None else ""
    return hits


def _search_legacy_by_vector(
    query_vector: list[float],
    n_results: int,
    legacy_selected_ids: list[str],
    legacy_active_ids: set[str],
    docs_by_id: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """在原有 Chroma 全局集合中检索旧文档 (返回未填充原文的命中, 由上层统一合并填充)"""
    if not legacy_selected_ids:
        return []
    collection = get_collection()
    include = ["metadatas", "distances"]
    selected_ids = set(legacy_selected_ids)
    active_ids = set(legacy_active_ids)

    def collect_hits(result: dict[str, Any]) -> list[dict[str, Any]]:
        hits: list[dict[str, Any]] = []
        metadatas = (result.get("metadatas") or [[]])[0] or []
        distances = (result.get("distances") or [[]])[0] or []
        for meta, distance in zip(metadatas, distances):
            meta = meta or {}
            meta_doc_id = str(meta.get("docId"))
            if meta_doc_id not in active_ids:
                continue
            if meta_doc_id not in selected_ids:
                continue
            hits.append({
                "docId": meta.get("docId"),
                "docName": meta.get("docName"),
                "chunkIndex": meta.get("chunkIndex"),
                "text": "",
                "distance": round(float(distance), 4),
                "score": round(1.0 - float(distance), 4),
            })
            if len(hits) >= n_results:
                break
        return hits

    total_chroma = int(collection.count())
    if total_chroma <= 0:
        return []
    selected_count = sum(
        int(docs_by_id[item].get("chunkCount") or 0)
        for item in legacy_selected_ids
        if item in docs_by_id
    )
    if selected_count <= 0:
        return []
    expected = min(n_results, selected_count)
    # 所选旧文档就是 Chroma 中全部活跃数据时直接无 where 查询 (快约 15 倍);
    # 若 Chroma 存在待后台清理的删除残留, selected_count < total_chroma, 不能走这个捷径。
    if selected_count >= total_chroma:
        result = collection.query(
            query_embeddings=[query_vector],
            n_results=min(total_chroma, expected),
            include=include,
        )
        return collect_hits(result)
    # 所选旧文档占 Chroma 较大比例 (>=25%) 时, 先不带 where 查询并过滤; 命中不足再倍增重试
    if selected_count * 4 >= total_chroma:
        fetch = min(total_chroma, max(expected * 2, expected + 1))
        max_fetch = min(total_chroma, max(expected * 8, 512))
        while True:
            result = collection.query(
                query_embeddings=[query_vector],
                n_results=fetch,
                include=include,
            )
            hits = collect_hits(result)
            if len(hits) >= expected:
                return hits
            if fetch >= max_fetch or fetch >= total_chroma:
                break
            fetch = min(total_chroma, max_fetch, fetch * 2)

    # 回退 Chroma 原生 where 查询 (只在旧文档集合内搜索)
    result = collection.query(
        query_embeddings=[query_vector],
        n_results=min(total_chroma, max(expected, 1)),
        include=include,
        where=_doc_where(legacy_selected_ids),
    )
    return collect_hits(result)


def search_by_vector(
    query_vector: list[float],
    top_k: int = 10,
    doc_id: str | None = None,
    doc_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """按向量检索: 旧文档走 Chroma, 新文档走本地 Worker 构建的紧凑索引, 合并后返回 top-k"""
    if not query_vector or len(query_vector) != VECTOR_DIM:
        return []
    ids = _normalize_doc_ids(doc_id, doc_ids)
    manifest_docs = _read_manifest()
    docs_by_id = {str(d.get("id")): d for d in manifest_docs if d.get("id")}
    if not docs_by_id:
        return []
    if ids:
        # 过滤掉已从清单删除但后台向量清理尚未完成的文档, 避免删后仍被检索到
        ids = [item for item in ids if item in docs_by_id]
        if not ids:
            return []
    selected_doc_ids = ids if ids else list(docs_by_id.keys())
    legacy_ids = [
        item for item in selected_doc_ids
        if docs_by_id[item].get("vectorStore", "chroma") != "compact-int8"
    ]
    compact_docs = [
        docs_by_id[item] for item in selected_doc_ids
        if docs_by_id[item].get("vectorStore") == "compact-int8"
    ]
    legacy_active_ids = {
        item for item, doc in docs_by_id.items()
        if doc.get("vectorStore", "chroma") != "compact-int8"
    }
    n_results = max(1, int(top_k))
    hits: list[dict[str, Any]] = []
    if legacy_ids:
        hits.extend(_search_legacy_by_vector(query_vector, n_results, legacy_ids, legacy_active_ids, docs_by_id))
    if compact_docs:
        hits.extend(knowledge_compact.search_docs(compact_dir(), compact_docs, list(query_vector), n_results))
    if not hits:
        return []
    merged: dict[tuple[Any, Any], dict[str, Any]] = {}
    for hit in hits:
        key = (hit.get("docId"), hit.get("chunkIndex"))
        previous = merged.get(key)
        if previous is None or float(hit.get("score") or 0.0) > float(previous.get("score") or 0.0):
            merged[key] = hit
    ordered = sorted(
        merged.values(),
        key=lambda item: (
            -float(item.get("score") or 0.0),
            float(item.get("distance") or 0.0),
            str(item.get("docId") or ""),
            int(item.get("chunkIndex") or 0),
        ),
    )[:n_results]
    return _fill_hit_texts(ordered)


# ---------------------------------------------------------------------------
# 混合检索: 向量检索 (语义) + BM25 关键词检索, 提高复杂文档中的召回与精确度
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[\u4e00-\u9fff]+")


def _tokenize_for_bm25(text: str) -> list[str]:
    """中文按二元组切词(不依赖额外分词库), 英文/数字按单词, 适合中英文混合文档的关键词检索"""
    return knowledge_sparse.tokenize_for_bm25(text)


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "", (text or "").lower())


def _keyword_coverage(text: str, keywords: list[str]) -> float:
    haystack = _normalize_for_match(text)
    kws = [_normalize_for_match(str(k)) for k in keywords or [] if str(k).strip()]
    kws = [k for k in kws if len(k) >= 2]
    if not haystack or not kws:
        return 0.0
    return sum(1 for k in kws if k in haystack) / len(kws)


def _fetch_all_rows(
    collection: Any,
    where: dict[str, Any] | None = None,
    include: list[str] | None = None,
    page_size: int = 5000,
) -> dict[str, list[Any]]:
    """分页拉取匹配行 (ids/documents/metadatas)。

    Chroma 单次 get 若匹配行数过多 (例如单篇 10MB 文档被切成 9 万+ 片段), 在带上
    documents/metadatas 时会触发 SQLite 「too many SQL variables」错误, 必须按页拉取。
    """
    include = include or ["documents", "metadatas"]
    merged: dict[str, list[Any]] = {"ids": [], "documents": [], "metadatas": []}
    offset = 0
    while True:
        kwargs: dict[str, Any] = {"include": include, "limit": page_size, "offset": offset}
        if where is not None:
            kwargs["where"] = where
        result = collection.get(**kwargs)
        ids = result.get("ids") or []
        if not ids:
            break
        merged["ids"].extend(ids)
        if "documents" in include:
            merged["documents"].extend(result.get("documents") or [])
        if "metadatas" in include:
            merged["metadatas"].extend(result.get("metadatas") or [])
        offset += len(ids)
        if len(ids) < page_size:
            break
    return merged


def _get_sparse_index(
    doc_ids: list[str],
) -> knowledge_sparse.SparseIndexView:
    """获取指定文档(可为多篇, 空列表表示全部)的稀疏检索视图。

    每篇文档的 BM25 倒排索引在入库时已持久化到磁盘, 重启/入库后首问只需按需加载磁盘文件
    (10MB 文档约 0.1s), 不再从 Chroma 全量拉取片段和切词 (原 ~8.8s)。
    """
    ids_sorted = sorted({str(d).strip() for d in (doc_ids or []) if str(d or "").strip()})
    cache_key = "|".join(ids_sorted) if ids_sorted else "__all__"
    with _sparse_lock:
        cached = _sparse_cache.get(cache_key)
        if cached and cached[0] == _index_generation:
            return cached[1]

    target_ids = ids_sorted
    if not target_ids:
        # 全部文档: 按 docId 升序, 与旧实现 (docId, chunkIndex) 的 corpus 排序一致
        docs = _read_manifest()
        target_ids = sorted({str(d.get("id")) for d in docs if d.get("id")})
    loaded: list[knowledge_sparse.SparseDocIndex] = []
    for doc_id in target_ids:
        try:
            doc = _get_or_load_sparse_doc(doc_id)
        except Exception as error:  # noqa: BLE001
            logger.warning("[Knowledge] 加载稀疏索引失败 %s: %s", doc_id, error)
            doc = None
        if doc is not None:
            loaded.append(doc)
    view = knowledge_sparse.SparseIndexView(loaded)
    with _sparse_lock:
        _sparse_cache[cache_key] = (_index_generation, view)
    return view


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

    import numpy as np

    candidate_pool = max(top_k * 2, 24)
    dense_hits = search_by_vector(vector, top_k=candidate_pool, doc_ids=ids)
    view = _get_sparse_index(ids)
    if view.total_chunks == 0:
        return dense_hits[:top_k]

    sparse_query = f"{query} {' '.join(kws)}".strip()
    query_counts = Counter(_tokenize_for_bm25(sparse_query))
    bm25_all = view.bm25_scores(query_counts)
    if bm25_all.size:
        # 与旧实现 sorted(range(n), key=score, reverse=True) 等价: 分数降序, 同分按位置升序
        sparse_top = np.argsort(-bm25_all, kind="stable")[:candidate_pool].tolist()
    else:
        sparse_top = []
    max_bm25 = max((float(bm25_all[i]) for i in sparse_top), default=0.0)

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
        item = view.get_item(int(idx))
        if item is None:
            continue
        key = (item.get("docId"), item.get("chunkIndex"))
        if key not in seen:
            seen.add(key)
            candidate_keys.append(key)

    ranked: list[dict[str, Any]] = []
    for key in candidate_keys:
        idx = view.locate_key(key[0], key[1])
        if idx is None:
            continue
        item = view.get_item(idx)
        if item is None:
            continue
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