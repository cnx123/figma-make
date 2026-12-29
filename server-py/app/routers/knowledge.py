"""知识库接口: 文档列表 / 上传 Word 文档后台入库 + 进度查询 / 删除文档"""
import logging

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool

from .. import knowledge_base as kb
from .. import knowledge_jobs

logger = logging.getLogger("server.knowledge")
router = APIRouter()


@router.get("/api/knowledge/documents")
async def list_knowledge_documents():
    """已入库的知识库文档列表"""
    return await run_in_threadpool(kb.list_documents)


@router.post("/api/knowledge/documents", status_code=202)
async def upload_knowledge_document(file: UploadFile = File(...)):
    """上传 Word 文档: 校验后立即返回后台入库任务 (202), 通过 /api/knowledge/jobs/{jobId} 查询进度"""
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
        job = await run_in_threadpool(knowledge_jobs.submit_upload, filename, content)
    except Exception as error:  # noqa: BLE001
        logger.exception("[Knowledge] 创建入库任务失败: %s", filename)
        raise HTTPException(status_code=500, detail=f"创建入库任务失败：{error}") from error
    return {"accepted": True, "job": job}


@router.get("/api/knowledge/jobs")
async def list_knowledge_jobs(active: bool = Query(False, description="仅返回进行中的入库任务")):
    """入库任务列表 (active=true 时只返回排队/解析/向量化中的任务)"""
    return {"jobs": knowledge_jobs.list_jobs(active_only=active)}


@router.get("/api/knowledge/jobs/{job_id}")
async def get_knowledge_job(job_id: str):
    """查询单个后台入库任务的进度与结果"""
    job = knowledge_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="入库任务不存在或已过期")
    return {"job": job}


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
    deleted = await run_in_threadpool(kb.delete_document, doc_id, False)
    if not deleted:
        raise HTTPException(status_code=404, detail="文档不存在或已被删除")
    return {"ok": True, "id": doc_id}