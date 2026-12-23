"""探测可用模型名 (deepseek-chat 是否仍有效 / flash 纯文本表现)。"""
import os
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
from openai import OpenAI  # noqa: E402

client = OpenAI(api_key=os.getenv("DEEPSEEK_API_KEY"), base_url=os.getenv("DEEPSEEK_BASE_URL"))

for model in ["deepseek-chat", "deepseek-flash", "deepseek-v4-pro"]:
    try:
        t0 = time.time()
        r = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "只输出两个字：可用"}],
            max_tokens=20,
            extra_body={"thinking": {"type": "disabled"}},
        )
        print(f"{model:16s} OK  {time.time()-t0:.1f}s  -> {r.choices[0].message.content!r}  usage={r.usage.total_tokens}")
    except Exception as exc:  # noqa: BLE001
        print(f"{model:16s} FAIL {type(exc).__name__}: {str(exc)[:160]}")
