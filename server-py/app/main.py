"""FastAPI 入口 (对应原 Express app.ts + bin/www.ts)
启动: uvicorn app.main:app --host 0.0.0.0 --port 7002
"""
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import PORT, UPLOAD_DIR
from .routers import chat, conversations, health, knowledge, project, skills, speech, template, upload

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


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=PORT, reload=False)