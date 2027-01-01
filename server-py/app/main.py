"""FastAPI 入口 (对应原 Express app.ts + bin/www.ts)
启动: uvicorn app.main:app --host 0.0.0.0 --port 7002
"""
import logging

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import auth as auth_service
from . import knowledge_base as kb
from .config import PORT, UPLOAD_DIR
from .routers import auth, chat, conversations, health, knowledge, project, skills, speech, template, upload

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("server")

app = FastAPI(title="Duyi Figma Make - Python Backend", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat.router)
app.include_router(auth.router)
app.include_router(health.router)
app.include_router(template.router)
app.include_router(upload.router)
app.include_router(project.router)
app.include_router(conversations.router)
app.include_router(knowledge.router)
app.include_router(skills.router)
app.include_router(speech.router)
app.mount("/api/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")


@app.get("/")
async def root():
    return "Welcome to the API server! (FastAPI + LangGraph, Vue 3 output)"


@app.on_event("startup")
async def startup():
    logger.info("🚀 Traditional graph built (Vue 3 output). Server port: %d", PORT)
    try:
        users = await run_in_threadpool(auth_service.ensure_seeded)
        logger.info(
            "[Auth] 账号体系就绪: %d 个用户 (%s)",
            len(users), ", ".join(str(u.get("username")) for u in users[:5]),
        )
    except Exception as error:  # noqa: BLE001
        logger.warning("[Auth] 初始化账号失败: %s", error)
    try:
        cleaned = await run_in_threadpool(kb.cleanup_orphans)
        if cleaned.get("removed"):
            logger.info("[Knowledge] 启动清理未完成入库残留: %d 个", len(cleaned["removed"]))
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 启动清理残留失败 (忽略): %s", error)
    try:
        warm = await run_in_threadpool(kb.warmup_runtime)
        logger.info(
            "[Knowledge] 启动预热完成: 稀疏索引 %d 篇 (补建=%s), 向量模型预热=%s (%.2fs), 向量库预热=%s (%.2fs), 总耗时 %.2fs",
            int(warm.get("sparseDocs") or 0),
            bool(warm.get("sparseBuilt")),
            bool(warm.get("embedderWarmed")),
            float(warm.get("embedderLoadSeconds") or 0.0),
            bool(warm.get("chromaWarmed")),
            float(warm.get("chromaLoadSeconds") or 0.0),
            float(warm.get("seconds") or 0.0),
        )
    except Exception as error:  # noqa: BLE001
        logger.warning("[Knowledge] 启动预热失败 (忽略): %s", error)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=PORT, reload=False)