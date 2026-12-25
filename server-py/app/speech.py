"""语音识别 (主引擎：DeepSeek ASR 云端大模型，复用 DEEPSEEK_API_KEY)

- 主引擎：DeepSeek 语音识别接口 POST /v1/tools/asr，单次上传完整 WAV，自动识别语种，返回简体带标点文本，
  实测 0.4~0.7 秒/次；接口不支持流式，不需要额外 Key（复用 .env 的 DEEPSEEK_API_KEY）
- 兜底 1：CrispASR (whisper.cpp 衍生) Vulkan 常驻服务 + ggml-large-v3-turbo-q5_0 大模型（本机离线，约 0.1~0.2 秒）
- 兜底 2：faster-whisper large-v3-turbo (CTranslate2 int8, CPU)，约 3 秒
- 兜底 3：whisper.cpp 预编译包 + ggml-large-v3-turbo-q5_0.bin / ggml-small-q5_1.bin
- 识别前对 WAV 做基础预处理（转单声道/16k、峰值归一化、去除首尾静音），提升麦克风录音准确度
- 结果统一经 OpenCC 转为简体中文，避免繁体输出
- 支持自动检测中英文 (auto)、中文 (zh)、英文 (en)
"""
from __future__ import annotations

import atexit
import io
import logging
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import uuid
import wave
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import requests
from scipy.signal import resample_poly

from opencc import OpenCC

try:
    # tw2sp: 繁体（含台湾用语，如 滑鼠/螢幕/檔案）-> 大陆简体中文，统一字符与用词
    _opencc = OpenCC("tw2sp")
except Exception:  # noqa: BLE001
    try:
        _opencc = OpenCC("t2s")
    except Exception:  # noqa: BLE001
        _opencc = None

from .config import WHISPER_CACHE_DIR

logger = logging.getLogger("speech")

BIN_ZIP_URLS = [
    "https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip",
]
MODEL_URL_TEMPLATES = [
    "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/{filename}",
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{filename}",
]
# 按准确度优先级排列：优先 large-v3-turbo q5_0，缺失时回退 small q5_1
MODEL_CANDIDATES = [
    {
        "filename": "ggml-large-v3-turbo-q5_0.bin",
        "size": 574_041_195,
        "min_size": 500_000_000,
        "label": "large-v3-turbo",
    },
    {
        "filename": "ggml-small-q5_1.bin",
        "size": 190_085_487,
        "min_size": 150_000_000,
        "label": "small",
    },
]
MAX_AUDIO_BYTES = 30 * 1024 * 1024
MAX_AUDIO_SECONDS = 180

BIN_DIR = WHISPER_CACHE_DIR / "bin"
DOWNLOADS_DIR = WHISPER_CACHE_DIR / "downloads"
MODEL_DIR = WHISPER_CACHE_DIR / "models"
MODEL_PARTS_DIR = DOWNLOADS_DIR / "model_parts"
TMP_DIR = WHISPER_CACHE_DIR / "tmp"

# 高速引擎：faster-whisper (CTranslate2) + 同一个 large-v3-turbo 模型，CPU int8 推理速度明显快于 whisper.cpp
FASTER_MODEL_DIR = WHISPER_CACHE_DIR / "faster-whisper-large-v3-turbo"
FASTER_MODEL_FILE = FASTER_MODEL_DIR / "model.bin"
FASTER_MODEL_MIN_BYTES = 1_500_000_000
FASTER_TINY_DIR = WHISPER_CACHE_DIR / "faster-whisper-tiny"
FASTER_TINY_FILE = FASTER_TINY_DIR / "model.bin"
FASTER_TINY_MIN_BYTES = 70_000_000
# 极速小模型：约 1 秒完成转写，负责默认语音输入；大模型保留作为缺失/异常时兜底
FASTER_SMALL_DIR = WHISPER_CACHE_DIR / "faster-whisper-small"
FASTER_SMALL_FILE = FASTER_SMALL_DIR / "model.bin"
FASTER_SMALL_MIN_BYTES = 450_000_000
FASTER_SMALL_LABEL = "small-int8"
FASTER_ENGINE_LABEL = "faster-whisper (本机离线)"
FASTER_MODEL_LABEL = "large-v3-turbo-int8"
# 用 faster-whisper 的 hotwords 机制做轻量同音词提示（不要用 initial_prompt 拼接整句，
# 否则小模型会把提示词里的“商品/电商”等词带进用户没说过的内容里）
FASTER_ZH_HOTWORDS = "轮播图, 登录页面, 登录按钮, 用户名, 密码输入框, 导航栏, 搜索框, 分类筛选, 分页"
LOW_CONFIDENCE_LOGPROB = -0.5
_faster_model = None
_faster_small_model = None
_faster_tiny_model = None
_faster_load_failed = False
_faster_load_lock = threading.Lock()
_faster_warm_thread: threading.Thread | None = None

# ------------------------------ CrispASR Vulkan 常驻服务（本机兜底引擎） ------------------------------
# CrispASR 是 whisper.cpp 的衍生引擎，Vulkan 构建可把大模型完整放到 GPU 上常驻，
# 用 /inference 直接上传 WAV 即可转写；首次推理会编译 Vulkan 管线，启动后先发一段静音预热。
# 二进制来源: https://github.com/CrispStrobe/CrispASR/releases/download/v0.8.61/crispasr-windows-x86_64-vulkan.zip
CRISP_DIR = WHISPER_CACHE_DIR / "crispasr-vulkan"
CRISP_ENGINE_LABEL = "Whisper Vulkan 大模型 (本机离线)"
CRISP_MODEL_LABEL = "large-v3-turbo-q5_0"
CRISP_HOST = "127.0.0.1"
CRISP_PID_FILE = CRISP_DIR / "server.pid"
CRISP_LOG_FILE = CRISP_DIR / "server.log"
_crisp_proc: subprocess.Popen | None = None
_crisp_port: int | None = None
_crisp_log_file = None
_crisp_warmed = False
_crisp_disabled = False
_crisp_last_error = ""
_crisp_warm_thread: threading.Thread | None = None
_crisp_lock = threading.RLock()
_local_http = requests.Session()
_local_http.trust_env = False  # 本机回环请求绕过系统代理，否则会被代理额外拖慢约 2 秒

# ------------------------------ DeepSeek ASR 云端大模型（主引擎） ------------------------------
# 接口: POST https://api.deepseek.com/v1/tools/asr，multipart 上传整段音频，返回完整文本
# 直接复用 .env 中已配置的 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL，不需要额外 Key
DEEPSEEK_ENGINE_LABEL = "DeepSeek ASR 大模型（云端）"
DEEPSEEK_MODEL_LABEL = "deepseek-asr"
DEEPSEEK_ASR_TIMEOUT = (3, 20)
_deepseek_http = requests.Session()
_deepseek_http_lock = threading.Lock()


def _deepseek_api_key() -> str:
    key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if not key or key == "sk-xxxxxxxx":
        return ""
    return key


def _deepseek_asr_configured() -> bool:
    return bool(_deepseek_api_key())


def _deepseek_asr_url() -> str:
    base = (os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip().rstrip("/")
    if base.endswith("/v1"):
        base = base[:-3]
    return f"{base}/v1/tools/asr"


def _run_deepseek_transcribe(wav_bytes: bytes, lang: str, duration_sec: float) -> dict:
    """调用 DeepSeek 语音识别接口（云端大模型，单次上传整段 WAV，支持自动识别语种）。"""
    if not (wav_bytes[:4] == b"RIFF" or wav_bytes[:4] == b"OggS"):
        raise RuntimeError("DeepSeek ASR 仅支持 WAV 或 Ogg Opus 音频")
    key = _deepseek_api_key()
    if not key:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY")
    started = time.time()
    filename = "audio.wav" if wav_bytes[:4] == b"RIFF" else "audio.ogg"
    mime = "audio/wav" if filename.endswith(".wav") else "audio/ogg"
    try:
        with _deepseek_http_lock:
            resp = _deepseek_http.post(
                _deepseek_asr_url(),
                headers={"Authorization": f"Bearer {key}"},
                files={"file": (filename, wav_bytes, mime)},
                timeout=DEEPSEEK_ASR_TIMEOUT,
            )
    except requests.Timeout as exc:
        raise RuntimeError("DeepSeek ASR 请求超时") from exc
    if not resp.ok:
        detail = ""
        try:
            body = resp.json()
            detail = str((body.get("error") or {}).get("message") or body.get("message") or "")[:200]
        except Exception:  # noqa: BLE001
            detail = (resp.text or "")[:200]
        raise RuntimeError(f"DeepSeek ASR HTTP {resp.status_code}: {detail}".strip())
    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"DeepSeek ASR 返回内容无法解析: {(resp.text or '')[:200]}") from exc

    raw_text = str(payload.get("text") or "")
    cleaned = _clean_text(raw_text)
    elapsed_ms = int((time.time() - started) * 1000)
    api_duration_ms = payload.get("duration_ms")
    if isinstance(api_duration_ms, (int, float)) and api_duration_ms > 0:
        duration_ms = int(round(api_duration_ms))
    else:
        duration_ms = int(round(duration_sec * 1000))
    detected_lang = _guess_lang_from_text(cleaned, lang)
    logger.info(
        "语音识别完成 engine=deepseek-asr model=%s lang=%s elapsed=%dms chars=%d",
        DEEPSEEK_MODEL_LABEL, detected_lang, elapsed_ms, len(cleaned),
    )
    return {
        "text": cleaned,
        "language": detected_lang,
        "durationMs": duration_ms,
        "elapsedMs": elapsed_ms,
        "engine": "deepseek-asr",
        "model": DEEPSEEK_MODEL_LABEL,
    }

_state_lock = threading.Lock()
_transcribe_lock = threading.Lock()
_opencc_lock = threading.Lock()
_download_thread: threading.Thread | None = None
_state: dict = {
    "stage": "idle",  # idle | downloading | extracting | ready | error
    "progress": 0.0,
    "message": "",
    "error": "",
}


class SpeechError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _find_cli() -> Path | None:
    """查找已解压的 whisper-cli.exe（不同版本 zip 目录结构可能不同）。"""
    if not BIN_DIR.exists():
        return None
    direct = BIN_DIR / "whisper-cli.exe"
    if direct.exists():
        return direct
    matches = sorted(BIN_DIR.rglob("whisper-cli.exe"))
    return matches[0] if matches else None


def _model_path() -> Path | None:
    """选择当前可用且准确度最高的模型：large-v3-turbo 优先，缺失时回退 small。"""
    for cand in MODEL_CANDIDATES:
        p = MODEL_DIR / cand["filename"]
        if p.exists() and p.stat().st_size >= cand["min_size"]:
            return p
    return None


def _model_ready() -> bool:
    return _model_path() is not None


def _active_model_name() -> str:
    path = _model_path()
    return path.name if path is not None else MODEL_CANDIDATES[0]["filename"]


def _update_state(**kwargs) -> None:
    with _state_lock:
        _state.update(kwargs)


def _faster_model_ready() -> bool:
    """faster-whisper 依赖与本地 CT2 模型文件是否齐全。"""
    try:
        import importlib.util

        if importlib.util.find_spec("faster_whisper") is None or importlib.util.find_spec("ctranslate2") is None:
            return False
    except Exception:  # noqa: BLE001
        return False
    required = ("config.json", "model.bin", "tokenizer.json", "vocabulary.json")
    if not all((FASTER_MODEL_DIR / name).exists() and (FASTER_MODEL_DIR / name).stat().st_size > 0 for name in required):
        return False
    return FASTER_MODEL_FILE.stat().st_size >= FASTER_MODEL_MIN_BYTES


def _faster_small_ready() -> bool:
    required = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
    if not all((FASTER_SMALL_DIR / name).exists() and (FASTER_SMALL_DIR / name).stat().st_size > 0 for name in required):
        return False
    return FASTER_SMALL_FILE.stat().st_size >= FASTER_SMALL_MIN_BYTES


def _faster_ready() -> bool:
    return _faster_small_ready() or _faster_model_ready()


def _faster_tiny_ready() -> bool:
    required = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")
    if not all((FASTER_TINY_DIR / name).exists() and (FASTER_TINY_DIR / name).stat().st_size > 0 for name in required):
        return False
    return FASTER_TINY_FILE.stat().st_size >= FASTER_TINY_MIN_BYTES


def _load_faster_model(model_dir: Path, label: str):
    try:
        from faster_whisper import WhisperModel

        threads = max(4, min(8, os.cpu_count() or 8))
        started = time.time()
        model = WhisperModel(
            str(model_dir),
            device="cpu",
            compute_type="int8",
            cpu_threads=threads,
            num_workers=1,
            local_files_only=True,
        )
        logger.info("faster-whisper 模型加载完成: %s threads=%d 耗时=%.2fs", label, threads, time.time() - started)
        return model
    except Exception as exc:  # noqa: BLE001
        logger.exception("加载 faster-whisper 模型失败 (%s): %s", label, exc)
        return None


def _get_faster_small_model():
    """懒加载 faster-whisper small 模型（默认高速引擎，进程内常驻）。"""
    global _faster_small_model
    if _faster_small_model is not None or not _faster_small_ready():
        return _faster_small_model
    with _faster_load_lock:
        if _faster_small_model is not None:
            return _faster_small_model
        _faster_small_model = _load_faster_model(FASTER_SMALL_DIR, FASTER_SMALL_LABEL)
    return _faster_small_model


def _get_faster_model():
    """懒加载 faster-whisper 大模型（兜底高精度引擎，进程内常驻）。"""
    global _faster_model, _faster_load_failed
    if _faster_model is not None or _faster_load_failed or not _faster_model_ready():
        return _faster_model
    with _faster_load_lock:
        if _faster_model is not None or _faster_load_failed:
            return _faster_model
        _faster_model = _load_faster_model(FASTER_MODEL_DIR, FASTER_MODEL_LABEL)
        if _faster_model is None:
            _faster_load_failed = True
    return _faster_model


def _get_faster_tiny_model():
    """懒加载 tiny 模型，仅用于快速语种检测（约 0.1s，避免大模型 auto 再跑一次编码器）。"""
    global _faster_tiny_model
    if _faster_tiny_model is not None or not _faster_tiny_ready():
        return _faster_tiny_model
    with _faster_load_lock:
        if _faster_tiny_model is not None:
            return _faster_tiny_model
        try:
            from faster_whisper import WhisperModel

            threads = max(4, min(8, os.cpu_count() or 8))
            _faster_tiny_model = WhisperModel(
                str(FASTER_TINY_DIR),
                device="cpu",
                compute_type="int8",
                cpu_threads=threads,
                num_workers=1,
                local_files_only=True,
            )
            logger.info("faster-whisper 语种检测模型加载完成: tiny int8")
        except Exception as exc:  # noqa: BLE001
            logger.warning("加载 faster-whisper tiny 语种检测模型失败: %s", exc)
            _faster_tiny_model = None
    return _faster_tiny_model


def _warm_faster_models() -> None:
    # 兜底引擎只预热高精度大模型（不再加载 small，避免占用内存与误用低精度结果）
    if _faster_model_ready():
        _get_faster_model()
    else:
        _get_faster_small_model()


def warmup_faster_whisper_async() -> None:
    """兜底引擎：页面加载/查询状态时在后台预加载高精度模型，避免首次语音输入额外等待。"""
    global _faster_warm_thread
    if not _faster_ready():
        return
    if _faster_model_ready():
        if _faster_model is not None or _faster_load_failed:
            return
    elif _faster_small_model is not None:
        return
    with _faster_load_lock:
        if _faster_warm_thread is not None and _faster_warm_thread.is_alive():
            return
        _faster_warm_thread = threading.Thread(target=_warm_faster_models, name="faster-whisper-warmup", daemon=True)
        _faster_warm_thread.start()


# ------------------------------ CrispASR Vulkan 服务管理 ------------------------------

def _find_crisp_exe() -> Path | None:
    """查找 CrispASR Vulkan 预编译包里的 crispasr.exe（不同解压层级均可）。"""
    if not CRISP_DIR.exists():
        return None
    direct = CRISP_DIR / "crispasr.exe"
    if direct.exists():
        return direct
    matches = sorted(CRISP_DIR.rglob("crispasr.exe"))
    return matches[0] if matches else None


def _crisp_model_path() -> Path | None:
    """CrispASR 复用 ggml 模型：优先 large-v3-turbo-q5_0，缺失时回退 small-q5_1。"""
    return _model_path()


def _crisp_assets_ready() -> bool:
    return _find_crisp_exe() is not None and _crisp_model_path() is not None


def _crisp_active() -> bool:
    return _crisp_assets_ready() and not _crisp_disabled


def _crisp_model_label() -> str:
    path = _crisp_model_path()
    if path is not None and "small" in path.name:
        return "small-q5_1"
    return CRISP_MODEL_LABEL


def _crisp_health(port: int, timeout: float = 1.0) -> bool:
    try:
        resp = _local_http.get(f"http://{CRISP_HOST}:{port}/health", timeout=timeout)
        return resp.ok
    except Exception:  # noqa: BLE001
        return False


def _kill_pid_tree(pid: int) -> None:
    """仅用于清理本项目自己写入 pid 文件的 crispasr.exe，防止 dev 热重载留下孤儿进程。"""
    try:
        if pid <= 0 or pid == os.getpid():
            return
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            listing = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, timeout=5, creationflags=flags,
            )
            text = ((listing.stdout or b"") + b" " + (listing.stderr or b"")).decode("mbcs", errors="ignore").lower()
            if "crispasr.exe" not in text:
                return
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, timeout=8, creationflags=flags,
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except Exception:  # noqa: BLE001
        pass


def _cleanup_stale_crisp_pid() -> None:
    try:
        if not CRISP_PID_FILE.exists():
            return
        raw = CRISP_PID_FILE.read_text(encoding="utf-8", errors="ignore").strip()
        if raw.isdigit():
            _kill_pid_tree(int(raw))
    except Exception:  # noqa: BLE001
        pass
    finally:
        try:
            CRISP_PID_FILE.unlink()
        except OSError:
            pass


def _warmup_crisp_http(port: int) -> float:
    """发一段低音量提示音触发 Vulkan 管线编译；完成后单次转写可稳定在 0.1~0.2 秒。"""
    started = time.time()
    samples = (np.sin(np.linspace(0, math.pi * 2 * 440, 6400)) * 0.03 * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(samples.tobytes())
    resp = _local_http.post(
        f"http://{CRISP_HOST}:{port}/inference",
        files={"file": ("warmup.wav", buf.getvalue(), "audio/wav")},
        data={"language": "zh", "response_format": "json"},
        timeout=(5, 90),
    )
    if not resp.ok:
        raise RuntimeError(f"warmup HTTP {resp.status_code}: {resp.text[:200]}")
    return time.time() - started


def _stop_crisp_locked() -> None:
    global _crisp_proc, _crisp_port, _crisp_warmed, _crisp_log_file
    proc = _crisp_proc
    _crisp_proc = None
    _crisp_port = None
    _crisp_warmed = False
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    try:
        if _crisp_log_file is not None:
            _crisp_log_file.close()
    except Exception:  # noqa: BLE001
        pass
    _crisp_log_file = None
    # 只有确实结束了本模块拉起的进程才清理 pid 文件；否则保留给 _cleanup_stale_crisp_pid 清理热重载遗留进程
    if proc is not None:
        try:
            CRISP_PID_FILE.unlink()
        except OSError:
            pass


def _spawn_crisp_locked() -> bool:
    """在锁内启动 CrispASR Vulkan 服务并完成预热；失败则标记禁用，自动走大模型兜底。"""
    global _crisp_proc, _crisp_port, _crisp_warmed, _crisp_disabled, _crisp_last_error, _crisp_log_file
    if _crisp_disabled:
        return False
    if _crisp_proc is not None and _crisp_proc.poll() is None and _crisp_port and _crisp_health(_crisp_port):
        return True
    _stop_crisp_locked()
    exe = _find_crisp_exe()
    model = _crisp_model_path()
    if exe is None or model is None:
        _crisp_last_error = "CrispASR Vulkan 引擎或 ggml 模型缺失"
        return False

    _cleanup_stale_crisp_pid()
    CRISP_DIR.mkdir(parents=True, exist_ok=True)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((CRISP_HOST, 0))
    port = int(sock.getsockname()[1])
    sock.close()

    threads = max(4, min(8, os.cpu_count() or 8))
    args = [
        str(exe),
        "--server",
        "--host", CRISP_HOST,
        "--port", str(port),
        "-m", str(model),
        "--gpu-backend", "vulkan",
        "-l", "auto",
        "-t", str(threads),
        "-np",
    ]
    started = time.time()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        _crisp_log_file = open(CRISP_LOG_FILE, "ab", buffering=0)
        proc = subprocess.Popen(
            args,
            cwd=str(exe.parent),
            stdin=subprocess.DEVNULL,
            stdout=_crisp_log_file,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
        _crisp_proc = proc
        _crisp_port = port
        _crisp_warmed = False
        try:
            CRISP_PID_FILE.write_text(str(proc.pid), encoding="utf-8")
        except OSError:
            pass

        deadline = time.time() + 30.0
        healthy = False
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if _crisp_health(port, timeout=0.8):
                healthy = True
                break
            time.sleep(0.15)
        if not healthy:
            tail = ""
            try:
                tail = CRISP_LOG_FILE.read_text(encoding="utf-8", errors="ignore")[-600:]
            except OSError:
                pass
            raise RuntimeError(f"CrispASR 服务启动失败 (exit={proc.poll()}): {tail}")

        warm_sec = _warmup_crisp_http(port)
        _crisp_warmed = True
        logger.info(
            "CrispASR Vulkan 服务就绪: model=%s port=%d 启动+预热=%.2fs",
            model.name, port, time.time() - started,
        )
        logger.info("CrispASR Vulkan 首轮预热推理耗时 %.2fs", warm_sec)
        _crisp_last_error = ""
        return True
    except Exception as exc:  # noqa: BLE001
        _crisp_last_error = str(exc)
        logger.exception("启动 CrispASR Vulkan 服务失败，后续改用 faster-whisper 大模型兜底: %s", exc)
        with _crisp_lock:
            _stop_crisp_locked()
        _crisp_disabled = True
        return False


def _ensure_crisp_running() -> bool:
    """确保 Vulkan 常驻服务在跑；首次调用阻塞等待启动+预热完成。"""
    global _crisp_disabled
    if not _crisp_assets_ready() or _crisp_disabled:
        return False
    proc = _crisp_proc
    port = _crisp_port
    if proc is not None and proc.poll() is None and port and _crisp_warmed and _crisp_health(port):
        return True
    with _crisp_lock:
        # 运行中服务可能因偶发异常退出：允许重新拉起一次（仅在尚未被标记禁用时）
        if _crisp_proc is not None and _crisp_proc.poll() is not None:
            _stop_crisp_locked()
        return _spawn_crisp_locked()


def _warm_crisp_worker() -> None:
    with _crisp_lock:
        _ensure_crisp_running()


def warmup_crisp_async() -> None:
    """页面加载/查询状态时后台启动 Vulkan 常驻服务并预热，避免首次语音输入等待。"""
    global _crisp_warm_thread
    if not _crisp_active():
        return
    proc = _crisp_proc
    port = _crisp_port
    if proc is not None and proc.poll() is None and port and _crisp_warmed:
        return
    with _crisp_lock:
        if _crisp_warm_thread is not None and _crisp_warm_thread.is_alive():
            return
        _crisp_warm_thread = threading.Thread(target=_warm_crisp_worker, name="crispasr-warmup", daemon=True)
        _crisp_warm_thread.start()


def _shutdown_crisp_server() -> None:
    with _crisp_lock:
        _stop_crisp_locked()


atexit.register(_shutdown_crisp_server)


def get_assets_status() -> dict:
    # 已配置 DeepSeek Key 时，主引擎为云端大模型 ASR，无需准备/预热任何本地模型
    if _deepseek_asr_configured():
        return {
            "ready": True,
            "binReady": True,
            "modelReady": True,
            "engine": DEEPSEEK_ENGINE_LABEL,
            "model": DEEPSEEK_MODEL_LABEL,
            "stage": "ready",
            "progress": 1.0,
            "message": "语音识别已就绪",
            "error": "",
        }
    crisp_ok = _crisp_active()
    fw_ready = _faster_ready()
    cli = _find_cli()
    model_ok = _model_ready()
    with _state_lock:
        state = dict(_state)
    ready = crisp_ok or fw_ready or (cli is not None and model_ok)
    if crisp_ok:
        warmup_crisp_async()
        engine = CRISP_ENGINE_LABEL
        model_name = _crisp_model_label()
    elif fw_ready:
        warmup_faster_whisper_async()
        engine = FASTER_ENGINE_LABEL
        model_name = FASTER_MODEL_LABEL if _faster_model_ready() else FASTER_SMALL_LABEL
    else:
        engine = "whisper.cpp (本机离线)"
        model_name = _active_model_name()
    if ready:
        state.update(stage="ready", progress=1.0, message="语音识别已就绪", error="")
    return {
        "ready": ready,
        "binReady": crisp_ok or cli is not None or fw_ready,
        "modelReady": crisp_ok or fw_ready or model_ok,
        "engine": engine,
        "model": model_name,
        "stage": state["stage"],
        "progress": round(float(state["progress"]), 4),
        "message": state["message"],
        "error": state["error"],
    }


def _download_file(urls: list[str], target: Path, on_chunk=None, timeout=(20, 120)) -> None:
    """顺序下载（带断点续传与多地址回退）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    last_err = ""
    for url in urls:
        try:
            existing = tmp.stat().st_size if tmp.exists() else 0
            headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}
            with requests.get(url, headers=headers, stream=True, timeout=timeout) as resp:
                if resp.status_code not in (200, 206):
                    last_err = f"HTTP {resp.status_code}"
                    continue
                if existing > 0 and resp.status_code == 200:
                    existing = 0  # 服务端不支持续传，重头下载
                total = int(resp.headers.get("Content-Length") or 0) + existing
                mode = "ab" if existing > 0 else "wb"
                done = existing
                with open(tmp, mode) as f:
                    for block in resp.iter_content(1024 * 256):
                        if not block:
                            continue
                        f.write(block)
                        done += len(block)
                        if on_chunk:
                            on_chunk(done, total)
            if tmp.exists() and tmp.stat().st_size > 0:
                os.replace(tmp, target)
                return
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            continue
    raise RuntimeError(f"下载失败: {last_err or '未知错误'}")


def _download_model_parallel(candidate: dict) -> None:
    """模型文件较大，用多连接 Range 分片下载（hf 镜像单连接限速时明显更快）。"""
    filename = candidate["filename"]
    total_bytes = int(candidate["size"])
    model_path = MODEL_DIR / filename
    parts_dir = MODEL_PARTS_DIR / filename.replace(".", "_")
    parts_dir.mkdir(parents=True, exist_ok=True)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    chunk_size = 8 * 1024 * 1024
    ranges = []
    start = 0
    idx = 0
    while start < total_bytes:
        end = min(total_bytes - 1, start + chunk_size - 1)
        ranges.append((idx, start, end))
        start = end + 1
        idx += 1

    completed = 0
    total_chunks = len(ranges)
    last_err = ""

    def fetch(url: str, item):
        i, s, e = item
        part = parts_dir / f"part_{i:03d}"
        expected = e - s + 1
        if part.exists() and part.stat().st_size == expected:
            return expected
        for attempt in range(4):
            try:
                with requests.get(url, headers={"Range": f"bytes={s}-{e}"}, stream=True, timeout=(20, 180)) as resp:
                    if resp.status_code != 206:
                        raise RuntimeError(f"HTTP {resp.status_code}")
                    tmp = part.with_suffix(".tmp")
                    got = 0
                    with open(tmp, "wb") as f:
                        for block in resp.iter_content(1024 * 256):
                            if block:
                                f.write(block)
                                got += len(block)
                    if got != expected:
                        raise RuntimeError(f"分片大小异常 {got}/{expected}")
                    tmp.replace(part)
                    return expected
            except Exception as exc:  # noqa: BLE001
                if attempt == 3:
                    raise exc
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError("分片下载失败")

    for url_tpl in MODEL_URL_TEMPLATES:
        url = url_tpl.format(filename=filename)
        try:
            with ThreadPoolExecutor(max_workers=12) as pool:
                futures = [pool.submit(fetch, url, item) for item in ranges]
                for fut in as_completed(futures):
                    fut.result()
                    completed += 1
                    _update_state(
                        stage="downloading",
                        progress=0.15 + 0.8 * completed / total_chunks,
                        message=f"正在下载高精度语音模型 {filename}（{completed}/{total_chunks}）",
                    )
            last_err = ""
            break
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
            logger.warning("模型分片下载失败 (%s): %s", url, exc)
            continue

    if last_err:
        raise RuntimeError(f"语音模型下载失败: {last_err}")

    out = DOWNLOADS_DIR / f"{filename}.part"
    with open(out, "wb") as w:
        for i, _, _ in ranges:
            part = parts_dir / f"part_{i:03d}"
            with open(part, "rb") as f:
                shutil.copyfileobj(f, w, length=1024 * 1024)
    if not out.exists() or out.stat().st_size != total_bytes:
        raise RuntimeError("语音模型合并后大小校验失败")
    os.replace(out, model_path)
    for p in parts_dir.glob("part_*"):
        try:
            p.unlink()
        except OSError:
            pass


def _download_binary() -> None:
    _update_state(stage="downloading", progress=0.02, message="正在下载语音识别引擎 whisper.cpp")
    zip_path = DOWNLOADS_DIR / "whisper-bin-x64.zip"
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)

    def on_chunk(done: int, total: int) -> None:
        pct = (done / total) if total else 0
        _update_state(progress=0.02 + 0.13 * pct, message=f"正在下载语音识别引擎 {done / 1e6:.1f}/{total / 1e6:.1f} MB")

    _download_file(BIN_ZIP_URLS, zip_path, on_chunk=on_chunk)
    _update_state(stage="extracting", progress=0.16, message="正在解压语音识别引擎")
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(BIN_DIR)
    if _find_cli() is None:
        raise RuntimeError("whisper.cpp 预编译包中未找到 whisper-cli.exe")


def _prepare_worker() -> None:
    try:
        if _find_cli() is None:
            _download_binary()
        if not _model_ready():
            last_err = ""
            for candidate in MODEL_CANDIDATES:
                try:
                    _download_model_parallel(candidate)
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
                    logger.warning("下载模型 %s 失败，尝试下一个模型: %s", candidate["filename"], exc)
            if not _model_ready():
                raise RuntimeError(last_err or "语音模型下载失败")
        _update_state(stage="ready", progress=1.0, message="语音识别已就绪", error="")
        logger.info("Whisper 离线语音识别资源已就绪: %s (%s)", _find_cli(), _active_model_name())
    except Exception as exc:  # noqa: BLE001
        logger.exception("准备 Whisper 资源失败")
        _update_state(stage="error", error=str(exc), message="语音识别资源准备失败")


def ensure_assets_async() -> None:
    """资源缺失时在后台自动下载（幂等，不阻塞请求）。DeepSeek ASR 模式下无需本地资源。"""
    global _download_thread
    if _deepseek_asr_configured():
        return
    if _crisp_assets_ready() or _faster_ready() or (_find_cli() is not None and _model_ready()):
        return
    with _state_lock:
        if _download_thread is not None and _download_thread.is_alive():
            return
        if _state["stage"] == "error":
            _state.update(stage="idle", error="")
        _state.update(stage="downloading", progress=0.01, message="正在准备语音识别资源")
        _download_thread = threading.Thread(target=_prepare_worker, name="whisper-assets", daemon=True)
        _download_thread.start()


def ensure_assets(required: bool = False) -> Path:
    """返回 whisper-cli 路径；资源缺失时启动后台下载，required 时抛错提示正在准备。"""
    cli = _find_cli()
    if cli is not None and _model_ready():
        return cli
    ensure_assets_async()
    if required:
        with _state_lock:
            msg = _state.get("message") or "语音识别资源正在准备中"
            err = _state.get("error")
            stage = _state.get("stage")
        if stage == "error":
            raise SpeechError(f"语音识别资源准备失败：{err}", 503)
        raise SpeechError(f"{msg}，请稍后再试", 503)
    raise SpeechError("语音识别资源尚未就绪", 503)


# ------------------------------ 音频预处理 ------------------------------

def _parse_wav_bytes(data: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(data), "rb") as wf:
        channels = wf.getnchannels()
        rate = wf.getframerate()
        width = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError("仅支持 16-bit PCM WAV")
    samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples, rate


def _resample(samples: np.ndarray, src_rate: int, target_rate: int = 16000) -> np.ndarray:
    if src_rate == target_rate or len(samples) == 0:
        return samples
    try:
        g = math.gcd(int(src_rate), int(target_rate))
        return resample_poly(samples, target_rate // g, src_rate // g).astype(np.float32)
    except Exception as exc:  # noqa: BLE001
        logger.warning("高质量重采样失败，退回线性插值: %s", exc)
        duration = len(samples) / float(src_rate)
        target_len = max(1, int(round(duration * target_rate)))
        x_old = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
        return np.interp(x_new, x_old, samples).astype(np.float32)


def _normalize_audio(data: bytes) -> tuple[bytes, float]:
    """把 WAV 统一为 16k 单声道、音量归一、去掉首尾静音。失败时原样返回。"""
    try:
        samples, rate = _parse_wav_bytes(data)
        if len(samples) == 0:
            raise SpeechError("录音内容为空，请重新录制", 400)
        samples = _resample(samples, rate, 16000)
        duration_sec = len(samples) / 16000.0
        if duration_sec > MAX_AUDIO_SECONDS + 1:
            raise SpeechError(f"录音过长（最长 {MAX_AUDIO_SECONDS} 秒），请分段录制", 400)

        peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
        if peak < 0.004:
            raise SpeechError("没有检测到有效的语音，请靠近麦克风重试", 400)
        if peak < 0.85:
            samples = samples * min(0.95 / peak, 8.0)

        # 去掉首尾静音，保留 120ms 缓冲，避免静音段诱发模型幻觉
        hop = 160  # 10ms
        frame = 320
        if len(samples) > frame * 4:
            abs_s = np.abs(samples)
            n_frames = len(samples) // hop
            energy = np.array([abs_s[i * hop : i * hop + frame].max() for i in range(n_frames)])
            active = np.where(energy > 0.012)[0]
            if len(active) > 0:
                start = max(0, active[0] * hop - 1600)
                end = min(len(samples), active[-1] * hop + frame + 1600)
                if end - start >= 16000 * 0.2:
                    samples = samples[start:end]

        pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(pcm.tobytes())
        return buf.getvalue(), len(pcm) / 16000.0
    except SpeechError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("WAV 预处理失败，使用原始音频: %s", exc)
        return data, 0.0


def _convert_with_ffmpeg(data: bytes, suffix: str) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SpeechError("当前音频格式不受支持，请使用 WAV 录音", 400)
    with tempfile.TemporaryDirectory(prefix="whisper-in-") as td:
        src = Path(td) / f"input{suffix}"
        dst = Path(td) / "input.wav"
        src.write_bytes(data)
        proc = subprocess.run(
            [ffmpeg, "-y", "-i", str(src), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(dst)],
            capture_output=True,
            timeout=60,
        )
        if proc.returncode != 0 or not dst.exists():
            raise SpeechError("音频转码失败，请重试或使用 WAV 录音", 400)
        return dst.read_bytes()


def _to_simplified(text: str) -> str:
    """无论模型输出简体还是繁体，统一转成简体中文（保留英文与数字）。"""
    if not text or _opencc is None:
        return text
    with _opencc_lock:
        return _opencc.convert(text)


def _clean_text(text: str) -> str:
    # 先做确定性的繁体 -> 简体转换，避免模型偶发输出繁体/繁体用词
    text = _to_simplified(text)
    text = text.replace("\u3000", " ").replace("\ufeff", "")
    # 去掉 whisper 对静音/背景音的标记
    text = re.sub(r"\[(BLANK_AUDIO|SILENCE|MUSIC|NOISE|SOUND|INAUDIBLE|Pause|Music)[^\]]*\]", " ", text, flags=re.I)
    text = re.sub(r"\((音乐|环境音|背景音|静音|无声)\)", " ", text)
    # 前端生成场景里高频词的同音误写修正（确定性兜底，不依赖提示词强偏置）
    for wrong, right in (
        ("轮波图", "轮播图"),
        ("轮拨图", "轮播图"),
        ("轮播途", "轮播图"),
        ("登陆", "登录"),
        ("导航蓝", "导航栏"),
        ("用不明", "用户名"),
    ):
        text = text.replace(wrong, right)
    # “密码框/密码疏雾框”等噪声误识别统一修正为“密码输入框”
    text = re.sub(r"密码(?:[\u4e00-\u9fa5]{1,2})?框", "密码输入框", text)
    # 中文内容：去汉字间多余空格，并将紧邻汉字的英文标点转为全角中文标点
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", text))
    if cjk_count >= 2 and cjk_count >= len(re.findall(r"[A-Za-z]", text)):
        text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
        text = re.sub(r"(?<=[\u4e00-\u9fff]),\s*", "，", text)
        text = re.sub(r"(?<=[\u4e00-\u9fff])!\s*", "！", text)
        text = re.sub(r"(?<=[\u4e00-\u9fff])\?\s*", "？", text)
        text = re.sub(r"(?<=[\u4e00-\u9fff]);\s*", "；", text)
        text = re.sub(r"(?<=[\u4e00-\u9fff]):\s*", "：", text)
        text = re.sub(r"，\s*(?=[A-Za-z0-9])", "，", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return text.strip()


def _detect_language_name(lang: str) -> str:
    lang = (lang or "auto").strip().lower()
    if lang in ("zh", "zh-cn", "chinese", "中文"):
        return "zh"
    if lang in ("en", "en-us", "english", "英文"):
        return "en"
    return "auto"


def _detect_language_fast(wav_path: Path, cli: Path, threads: int) -> str | None:
    """自动模式先用 small 模型快速检测语种（约 1 秒），再用高精度模型按语种转写。
    避免 large 模型在 -l auto 时额外做一次完整编码，整体耗时约减少一半。
    """
    for cand in MODEL_CANDIDATES:
        if cand["filename"] != "ggml-small-q5_1.bin":
            continue
        small_path = MODEL_DIR / cand["filename"]
        if not small_path.exists() or small_path.stat().st_size < cand["min_size"]:
            continue
        try:
            proc = subprocess.run(
                [str(cli), "-m", str(small_path), "-f", str(wav_path), "-l", "auto", "-dl", "-t", str(threads)],
                capture_output=True,
                timeout=60,
                cwd=str(cli.parent),
            )
            output = (proc.stdout or b"") + b"\n" + (proc.stderr or b"")
            match = re.search(r"auto-detected language:\s*([a-zA-Z]+)", output.decode("utf-8", errors="replace"))
            if match:
                return match.group(1).lower()
        except Exception as exc:  # noqa: BLE001
            logger.warning("快速语种检测失败，回退自动检测: %s", exc)
    return None


def _pcm_wav_to_float32(wav_bytes: bytes) -> np.ndarray:
    """把已归一化的 16k 单声道 PCM16 WAV 转为 float32 [-1,1] 数组，直接送入 faster-whisper，避免 PyAV 解码开销/兼容问题。"""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.readframes(wf.getnframes())
    if width != 2:
        raise ValueError(f"unsupported sample width {width}")
    audio = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != 16000:
        divisor = math.gcd(16000, rate)
        audio = resample_poly(audio, 16000 // divisor, rate // divisor).astype(np.float32)
    return np.ascontiguousarray(audio, dtype=np.float32)


def _run_faster_transcribe(
    model,
    wav_path: Path,
    lang: str,
    prompt: str,
    duration_sec: float,
    is_wav: bool,
    wav_bytes: bytes,
    model_label: str = FASTER_MODEL_LABEL,
    beam_size: int = 5,
    hotwords: str | None = None,
) -> tuple[dict, float]:
    """使用 faster-whisper (CTranslate2 int8) 转写，返回 (结果, 最低片段置信度)。
    中文热词通过 hotwords 参数注入（而非 initial_prompt），避免小模型把提示词内容泄漏进结果。"""
    if not (len(wav_bytes) > 12 and wav_bytes[:4] == b"RIFF" and wav_bytes[8:12] == b"WAVE"):
        raise ValueError("faster-whisper 仅接收归一化后的 WAV 输入")
    audio = _pcm_wav_to_float32(wav_bytes)
    started = time.time()
    decode_lang = None if lang == "auto" else lang
    # 自动模式：用 tiny 模型快速判定中/英文（约 0.1s），再按指定语种直接转写，避免主模型再跑一次编码器
    if lang == "auto":
        tiny = _get_faster_tiny_model()
        if tiny is not None:
            try:
                detected_lang, prob, _ = tiny.detect_language(audio)
                if detected_lang in ("zh", "en") and float(prob) >= 0.5:
                    decode_lang = detected_lang
            except Exception as exc:  # noqa: BLE001
                logger.warning("tiny 语种检测失败，使用主模型自动检测: %s", exc)
    explicit_prompt = (prompt or "").strip() or None
    use_hotwords = hotwords if (hotwords and not explicit_prompt and decode_lang == "zh") else None
    segments, info = model.transcribe(
        audio,
        language=decode_lang,
        beam_size=beam_size,
        best_of=beam_size,
        temperature=0.0,
        condition_on_previous_text=False,
        vad_filter=False,
        without_timestamps=True,
        initial_prompt=explicit_prompt,
        hotwords=use_hotwords,
    )
    pieces: list[str] = []
    logprobs: list[float] = []
    for segment in segments:
        piece = (segment.text or "").strip()
        if piece:
            pieces.append(piece)
        seg_logprob = getattr(segment, "avg_logprob", None)
        if seg_logprob is not None:
            logprobs.append(float(seg_logprob))
    cleaned = _clean_text("\n".join(pieces))
    confidence = min(logprobs) if logprobs else 0.0
    elapsed_ms = int((time.time() - started) * 1000)
    detected_lang = getattr(info, "language", None) or (lang if lang != "auto" else "auto")
    if not duration_sec and is_wav:
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                duration_sec = wf.getnframes() / float(wf.getframerate())
        except Exception:  # noqa: BLE001
            duration_sec = float(getattr(info, "duration", 0.0) or 0.0)
    logger.info(
        "语音识别完成 engine=faster-whisper model=%s lang=%s beam=%d elapsed=%dms logprob=%.3f chars=%d",
        model_label, detected_lang, beam_size, elapsed_ms, confidence, len(cleaned),
    )
    result = {
        "text": cleaned,
        "language": detected_lang,
        "durationMs": int(round(duration_sec * 1000)),
        "elapsedMs": elapsed_ms,
        "engine": "faster-whisper",
        "model": model_label,
    }
    return result, confidence


def _guess_lang_from_text(text: str, requested: str) -> str:
    if requested in ("zh", "en"):
        return requested
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return "auto"


def _run_crisp_transcribe(wav_bytes: bytes, lang: str, prompt: str, duration_sec: float) -> dict:
    """调用本机 CrispASR Vulkan 常驻服务转写（大模型常驻 GPU，约 0.1~0.2 秒/次）。"""
    global _crisp_disabled
    started = time.time()
    if not _ensure_crisp_running() or not _crisp_port:
        raise RuntimeError(_crisp_last_error or "CrispASR Vulkan 服务不可用")
    port = _crisp_port
    data = {
        "language": lang if lang in ("zh", "en") else "auto",
        "response_format": "json",
    }
    explicit_prompt = (prompt or "").strip()
    if explicit_prompt:
        data["prompt"] = explicit_prompt
    try:
        resp = _local_http.post(
            f"http://{CRISP_HOST}:{port}/inference",
            files={"file": ("audio.wav", wav_bytes, "audio/wav")},
            data=data,
            timeout=(5, 120),
        )
        if not resp.ok:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
    except Exception:
        # 服务异常/崩溃后不再反复重试，标记禁用并交给 faster-whisper 大模型兜底
        with _crisp_lock:
            if _crisp_port == port:
                _crisp_disabled = True
                _stop_crisp_locked()
        raise

    raw_text = str(payload.get("text") or "")
    cleaned = _clean_text(raw_text)
    elapsed_ms = int((time.time() - started) * 1000)
    if not duration_sec:
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                duration_sec = wf.getnframes() / float(wf.getframerate())
        except Exception:  # noqa: BLE001
            duration_sec = float(payload.get("duration") or 0.0)
    detected_lang = _guess_lang_from_text(cleaned, lang)
    model_label = _crisp_model_label()
    logger.info(
        "语音识别完成 engine=crispasr-vulkan model=%s lang=%s elapsed=%dms chars=%d",
        model_label, detected_lang, elapsed_ms, len(cleaned),
    )
    return {
        "text": cleaned,
        "language": detected_lang,
        "durationMs": int(round(duration_sec * 1000)),
        "elapsedMs": elapsed_ms,
        "engine": "crispasr-vulkan",
        "model": model_label,
    }


def transcribe_bytes(data: bytes, language: str = "auto", prompt: str = "") -> dict:
    """语音识别：优先 DeepSeek ASR 云端大模型；异常时回退本机大模型（CrispASR Vulkan / faster-whisper）。"""
    if not data:
        raise SpeechError("音频内容为空", 400)
    if len(data) > MAX_AUDIO_BYTES:
        raise SpeechError("音频文件过大（最大 30MB）", 400)

    lang = _detect_language_name(language)

    # 非 WAV：优先用本地 ffmpeg 转 WAV；whisper-cli 原生支持的格式也可直接交给它
    is_wav = len(data) > 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    if is_wav:
        wav_bytes, duration_sec = _normalize_audio(data)
    elif data[:4] == b"fLaC" or data[:3] == b"ID3" or data[:4] == b"OggS":
        wav_bytes, duration_sec = data, 0.0
    else:
        wav_bytes = _convert_with_ffmpeg(data, ".webm")
        wav_bytes, duration_sec = _normalize_audio(wav_bytes)

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex
    wav_path = TMP_DIR / f"{job_id}.wav"
    out_base = TMP_DIR / job_id
    out_txt = out_base.with_suffix(".txt")
    wav_path.write_bytes(wav_bytes)

    try:
        # 1) 主引擎：DeepSeek ASR 云端大模型（复用已配置的 DEEPSEEK_API_KEY，实测约 0.4~0.7 秒）
        if _deepseek_asr_configured():
            try:
                return _run_deepseek_transcribe(wav_bytes, lang, duration_sec)
            except Exception as exc:  # noqa: BLE001
                logger.warning("DeepSeek ASR 转写失败，自动回退本机大模型引擎: %s", exc)

        # 2) 兜底 1：CrispASR Vulkan 常驻服务 + large-v3-turbo-q5_0 大模型（GPU，约 0.1~0.2s）
        if _ensure_crisp_running():
            try:
                return _run_crisp_transcribe(wav_bytes, lang, prompt, duration_sec)
            except Exception as exc:  # noqa: BLE001
                logger.exception("CrispASR Vulkan 转写失败，回退 faster-whisper 大模型: %s", exc)

        # 2) 兜底 1：faster-whisper large-v3-turbo（CPU int8，约 3 秒，准确度与大模型一致，不再用 small）
        fw_model = _get_faster_model()
        if fw_model is not None:
            try:
                large_result, _ = _run_faster_transcribe(
                    fw_model, wav_path, lang, prompt, duration_sec, is_wav, wav_bytes,
                    model_label=FASTER_MODEL_LABEL,
                    beam_size=5,
                )
                return large_result
            except Exception as exc:  # noqa: BLE001
                logger.exception("faster-whisper 大模型转写失败，回退其它引擎: %s", exc)

        # 2b) 大模型不可用时才用 faster-whisper small 临时兜底
        small_result: dict | None = None
        small_model = _get_faster_small_model()
        if small_model is not None:
            try:
                small_result, _ = _run_faster_transcribe(
                    small_model, wav_path, lang, prompt, duration_sec, is_wav, wav_bytes,
                    model_label=FASTER_SMALL_LABEL,
                    beam_size=5,
                    hotwords=FASTER_ZH_HOTWORDS,
                )
                if small_result["text"].strip():
                    return small_result
            except Exception as exc:  # noqa: BLE001
                logger.exception("faster-whisper small 兜底转写失败，回退 whisper.cpp: %s", exc)

        # 3) 兜底 2：whisper.cpp CLI（large-v3-turbo + small 语种检测）
        cli = ensure_assets(required=True)
        model_path = _model_path()
        if model_path is None:
            raise SpeechError("语音模型尚未就绪，请稍后再试", 503)

        threads = max(4, min(16, os.cpu_count() or 8))
        # 自动模式：先用 small 模型快速检测语种，再用高准确度模型按语种转写
        decode_lang = lang
        if decode_lang == "auto":
            detected = _detect_language_fast(wav_path, cli, threads)
            if detected:
                decode_lang = detected
        args = [
            str(cli),
            "-m", str(model_path),
            "-f", str(wav_path),
            "-l", decode_lang,
            "-t", str(threads),
            "-bs", "5",
            "-bo", "5",
            "-nt",
            "-sns",
            "-otxt",
            "-of", str(out_base),
            "-np",
        ]
        # 中文/自动模式附带简体提示词，提高中文标点与用词准确度（OpenCC 再做确定性简体转换）
        final_prompt = (prompt or "").strip()
        if not final_prompt and decode_lang in ("zh", "auto"):
            final_prompt = "以下是普通话的句子，请使用简体中文转写。"
        if final_prompt:
            args.extend(["--prompt", final_prompt])

        started = time.time()
        with _transcribe_lock:
            try:
                proc = subprocess.run(
                    args,
                    capture_output=True,
                    timeout=240,
                    cwd=str(cli.parent),
                )
            except subprocess.TimeoutExpired as exc:
                raise SpeechError("语音识别超时，请缩短录音后重试", 504) from exc
        if proc.returncode != 0:
            stderr = (proc.stderr or b"").decode("utf-8", errors="replace")[-800:]
            stdout = (proc.stdout or b"").decode("utf-8", errors="replace")[-400:]
            logger.error("whisper-cli 失败 rc=%s stderr=%s stdout=%s", proc.returncode, stderr, stdout)
            raise SpeechError("语音识别失败，请重试", 500)

        text = ""
        if out_txt.exists():
            text = out_txt.read_text(encoding="utf-8", errors="replace")
        if not text.strip():
            text = (proc.stdout or b"").decode("utf-8", errors="replace")
        # 若 txt 不可用，从输出中去除可能带的时间戳行
        lines = []
        for line in text.splitlines():
            line = re.sub(r"^\[\d\d:\d\d[:.]\d\d[^\]]*\]\s*", "", line.strip())
            if line:
                lines.append(line)
        cleaned = _clean_text("\n".join(lines))
        elapsed_ms = int((time.time() - started) * 1000)
        logger.info(
            "语音识别完成 model=%s lang=%s elapsed=%dms chars=%d",
            model_path.name, decode_lang, elapsed_ms, len(cleaned),
        )
        if not duration_sec and is_wav:
            try:
                with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
                    duration_sec = wf.getnframes() / float(wf.getframerate())
            except Exception:  # noqa: BLE001
                duration_sec = 0.0
        return {
            "text": cleaned,
            "language": decode_lang,
            "durationMs": int(round(duration_sec * 1000)),
            "elapsedMs": elapsed_ms,
            "engine": "whisper.cpp",
            "model": model_path.name,
        }
    finally:
        for p in (wav_path, out_txt, out_base.with_suffix(".json"), out_base.with_suffix(".srt")):
            try:
                p.unlink()
            except OSError:
                pass