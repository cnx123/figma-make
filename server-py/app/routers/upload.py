"""POST /api/upload/image — 图片上传 (OSS 已配置走 OSS, 否则本地 uploads 兜底)"""
import logging
import os
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile

from ..config import UPLOAD_DIR

logger = logging.getLogger("server.upload")
router = APIRouter()

ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
MAX_FILE_SIZE = 10 * 1024 * 1024


@router.post("/api/upload/image")
async def upload_image(file: UploadFile = File(...)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="只支持 PNG、JPG、GIF、WebP 格式的图片")

    data = await file.read()
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(status_code=400, detail="图片大小不能超过 10MB")

    ak = os.getenv("ALI_OSS_AK")
    sk = os.getenv("ALI_OSS_SK")
    bucket_name = os.getenv("ALI_OSS_BUCKET")
    endpoint = os.getenv("ALI_OSS_ENDPOINT", "oss-cn-hangzhou.aliyuncs.com")
    unique_name = f"{uuid.uuid4().hex[:12]}{ext}"

    # 未配置 OSS: 本地存储兜底, 通过 /api/uploads 静态服务访问 (Vite 代理同源可用)
    if not (ak and sk and bucket_name):
        local_path = UPLOAD_DIR / unique_name
        local_path.write_bytes(data)
        logger.info("📁 Image saved locally: %s (%d bytes)", local_path, len(data))
        return {
            "success": True,
            "url": f"/api/uploads/{unique_name}",
            "filename": unique_name,
            "originalName": file.filename,
            "size": len(data),
        }

    try:
        import oss2  # 延迟导入, 未配置 OSS 时不影响其他功能

        auth = oss2.Auth(ak, sk)
        bucket = oss2.Bucket(auth, endpoint, bucket_name)
        oss_path = f"figma-make/uploads/{unique_name}"
        bucket.put_object(oss_path, data)
        url = f"https://{bucket_name}.{endpoint}/{oss_path}"
        return {
            "success": True,
            "url": url,
            "filename": unique_name,
            "originalName": file.filename,
            "size": len(data),
        }
    except HTTPException:
        raise
    except Exception as error:  # noqa: BLE001
        logger.exception("Upload Error")
        raise HTTPException(status_code=500, detail=f"上传失败: {error}") from error