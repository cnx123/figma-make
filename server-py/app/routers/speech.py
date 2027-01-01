"""语音识别路由：本机离线 Whisper，中英文识别，无需 API Key。"""
from __future__ import annotations

import logging

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool

from ..speech import (
    MAX_AUDIO_BYTES,
    SpeechError,
    ensure_assets_async,
    get_assets_status,
    transcribe_bytes,
)

logger = logging.getLogger("speech-router")

router = APIRouter(prefix="/api/speech", tags=["speech"])


@router.get("/status")
async def speech_status():
    ensure_assets_async()
    return get_assets_status()


@router.post("/transcribe")
async def speech_transcribe(
    file: UploadFile = File(...),
    language: str = Form("auto"),
    prompt: str = Form(""),
    context: str = Form(""),
):
    raw = await file.read()
    if len(raw) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=400, detail="音频文件过大（最大 30MB）")
    try:
        # 在线程池里执行 CPU 密集的本地推理，避免阻塞事件循环
        result = await run_in_threadpool(transcribe_bytes, raw, language, prompt, context[:1500] if context else "")
    except SpeechError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.exception("语音识别失败")
        raise HTTPException(status_code=500, detail=f"语音识别失败: {exc}") from exc
    return result