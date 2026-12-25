"""知识库接口: 文档列表 / 上传 Word 文档解析入库 / 删除文档"""
import logging

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from .. import knowledge_base as kb

logger = logging.getLogger("server.knowledge")
router = APIRouter()


@router.get("/api/knowledge/documents")
async def list_knowledge_documents():
    """已入库的知识库文档列表"""
    return await run_in_threadpool(kb.list_documents)


@router.post("/api/knowledge/documents", status_code=201)
async def upload_knowledge_document(file: UploadFile = File(...)):
    """上传 Word 文档 -> LangChain 解析/语义切分 -> 向量化 -> 存入向量知识库"""
    filename = file.filename or ""
    if not kb.is_supported_document(filename):
        raise HTTPException(status_code=400, detail="目前仅支持 Word 文档（.docx）")
    content = await file.read(kb.MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="上传的文件内容为空")
    if len(content) > kb.MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"文件过大，单个文档不能超过 {kb.MAX_UPLOAD_BYTES // (1024 * 1024)}MB",
        )
    try:
        document = await run_in_threadpool(kb.add_document, filename, content)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except Exception as error:  # noqa: BLE001
        logger.exception("[Knowledge] 文档入库失败: %s", filename)
        raise HTTPException(status_code=500, detail=f"文档解析或入库失败：{error}") from error
    return {"document": document}


@router.post("/api/knowledge/reindex")
async def reindex_knowledge_documents():
    """按最新切分规则重建知识库全部文档的向量索引 (复用已保存的原始 Word 文件)"""
    try:
        result = await run_in_threadpool(kb.reindex_all_documents)
    except Exception as error:  # noqa: BLE001
        logger.exception("[Knowledge] 重建索引失败")
        raise HTTPException(status_code=500, detail=f"重建索引失败：{error}") from error
    return result


@router.delete("/api/knowledge/documents/{doc_id}")
async def delete_knowledge_document(doc_id: str):
    """删除知识库文档及其全部向量片段"""
    if not kb.valid_doc_id(doc_id):
        raise HTTPException(status_code=400, detail="非法的文档 ID")
    deleted = await run_in_threadpool(kb.delete_document, doc_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="文档不存在或已被删除")
    return {"ok": True, "id": doc_id}