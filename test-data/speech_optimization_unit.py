# -*- coding: utf-8 -*-
import io, os, sys, wave, time
import numpy as np
sys.path.insert(0, r"C:\Users\w11\Desktop\figma-make\server-py")
from app import speech as sp

passed = failed = 0
def check(name, cond, detail=""):
    global passed, failed
    if cond: passed += 1; print("PASS ", name)
    else: failed += 1; print("FAIL ", name, "->", detail)

def make_wav(samples, rate=16000):
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(rate); wf.writeframes(pcm.tobytes())
    return buf.getvalue()

rate = 48000
t = np.arange(int(rate * 1.5)) / rate
speech = 0.25 * np.sin(2 * np.pi * 300 * t) + 0.1 * np.sin(2 * np.pi * 900 * t)
sig = np.zeros_like(t)
sig[int(rate*0.3):int(rate*1.2)] = speech[int(rate*0.3):int(rate*1.2)]
sig += 0.05  # DC offset
sig += 0.003 * np.random.default_rng(0).standard_normal(len(t))  # noise floor
wav = make_wav(sig, rate)
out, dur = sp._normalize_audio(wav)
with wave.open(io.BytesIO(out), "rb") as wf:
    check("normalize -> 24k mono pcm16 (preserve high-frequency detail)", wf.getframerate() == 24000 and wf.getnchannels() == 1 and wf.getsampwidth() == 2, f"{wf.getframerate()} {wf.getnchannels()}")
    data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
check("normalize trims leading/trailing silence with 250ms buffer + 80ms edge silence", 1.45 <= len(data)/24000 <= 1.68, f"dur={len(data)/24000:.2f}s")
check("DC removed", abs(float(np.mean(data))) < 0.01, float(np.mean(data)))
check("edge fade avoids click", abs(float(data[0])) < 0.01, float(data[0]))

# 16k 输入保持 16k；24k 可无损转回 16k 供本机引擎兜底
out16, _ = sp._normalize_audio(make_wav(np.zeros(16000, dtype=np.float32) + 0.2 * np.sin(2*np.pi*300*np.arange(16000)/16000.0), 16000))
with wave.open(io.BytesIO(out16), "rb") as wf:
    check("16k input stays 16k", wf.getframerate() == 16000, wf.getframerate())
local16 = sp._ensure_16k_wav(out)
with wave.open(io.BytesIO(local16), "rb") as wf:
    check("ensure_16k_wav -> 16k mono pcm16", wf.getframerate() == 16000 and wf.getnchannels() == 1, f"{wf.getframerate()}")
    check("ensure_16k_wav keeps duration", abs(wf.getnframes()/16000 - len(data)/24000) < 0.05, round(wf.getnframes()/16000, 3))

# 超长 24k 音频分段
long_sig = np.zeros(24000 * 245, dtype=np.float32)
for i in range(0, len(long_sig), 24000):
    long_sig[i:i+12000] = 0.2 * np.sin(2*np.pi*300*np.arange(min(12000, len(long_sig)-i))/24000.0)
long_wav = make_wav(long_sig, 24000)
chunks = sp._split_wav_for_asr(long_wav, max_seconds=115)
chunk_info = []
for c in chunks:
    with wave.open(io.BytesIO(c), "rb") as wf:
        chunk_info.append((wf.getframerate(), wf.getnframes()/wf.getframerate(), len(c)))
check("long 24k wav split into <=115s chunks under 8MiB", len(chunks) == 3 and all(r == 24000 and d <= 115 and sz <= 8 * 1024 * 1024 for r, d, sz in chunk_info), [(r, round(d,1), sz) for r,d,sz in chunk_info])

# 确定性清洗与术语归一化
check("轮播途径/用不明 修正", sp._clean_text("做个登录页，用不明输入框和轮播途径") == "做个登录页，用户名输入框和轮播图", sp._clean_text("做个登录页，用不明输入框和轮播途径"))
check("技术术语大小写归一化", sp._clean_text("用view3加tailwind做页面") == "用Vue3加Tailwind做页面", sp._clean_text("用view3加tailwind做页面"))

# 纠错守卫
raw = "帮我做一个登录页面，包含用不明输入框和轮播途径"
check("guard 接受合理纠错", sp._proofread_guard(raw, "帮我做一个登录页面，包含用户名输入框和轮播图") == "帮我做一个登录页面，包含用户名输入框和轮播图")
check("guard 拒绝大幅扩写", sp._proofread_guard("帮我做个登录页", "好的，下面我为你详细说明如何实现一个完整的登录页面...") is None)
check("guard 拒绝拒答文本", sp._proofread_guard("你好", "抱歉，我无法处理") is None)
check("guard 拒绝丢失数字", sp._proofread_guard("端口是7002", "端口是七千零二") is None)
check("guard 保留数字纠错", sp._proofread_guard("端口七千零二", "端口7002") == "端口7002")
check("guard 去掉包裹引号", sp._proofread_guard("用不明输入框", "“用户名输入框”") == "用户名输入框")

# 真实上下文纠错与延迟
os.environ.setdefault("DEEPSEEK_API_KEY", "")
from pathlib import Path
for line in Path(r"C:\Users\w11\Desktop\figma-make\server-py\.env").read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.strip().startswith("#"):
        k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip())
t0 = time.time()
fixed, ms = sp._proofread_text(raw, context="最近对话：\n用户：这个项目用的是 Vue3 和 Tailwind 组件库\n助手：好的")
elapsed = time.time() - t0
print(f"proofread result ({ms}ms / wall {elapsed:.2f}s): {fixed}")
check("真实上下文纠错修正同音字与术语", "用户名输入框" in fixed and "轮播图" in fixed and "用不明" not in fixed, fixed)
check("真实纠错延迟 <= 1.5s", elapsed <= 1.5, round(elapsed, 2))
print(f"\n总计: {passed} 通过, {failed} 失败")
sys.exit(0 if failed == 0 else 1)
