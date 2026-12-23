"""验证 DeepSeek flash 的图像理解能力: 能否准确读出设计稿里的卡片文案与数值。"""
import base64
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

key = os.getenv("DEEPSEEK_API_KEY")
base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
img = ROOT / "uploads" / "test-design.png"
print("key:", (key or "")[:8] + "..." if key else "MISSING", "base:", base, "img:", img.stat().st_size, "bytes")

b64 = base64.b64encode(img.read_bytes()).decode()
client = OpenAI(api_key=key, base_url=base)

PROMPT = """这是一张 SaaS 数据分析仪表盘的设计稿。请严格按图中的实际文字回答，不要编造：
1) 左侧导航栏有哪几个菜单项（从上到下，含当前选中的那个）？
2) 顶部右侧两个按钮分别写的是什么？哪个是实心蓝色？
3) 中间一排 4 个指标卡，从左到右每个卡的「标题」「主数值」「右上角涨幅」分别是什么？
4) 右下角那张卡片的标题是什么？里面是表格还是活动列表？列出前两行的文字。
只输出结构化清单，不要解释。"""

t0 = time.time()
resp = client.chat.completions.create(
    model="deepseek-flash",
    messages=[{
        "role": "user",
        "content": [
            {"type": "text", "text": PROMPT},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}", "detail": "original"}},
        ],
    }],
)
print(f"\n[耗时 {time.time()-t0:.1f}s]")
print("usage:", resp.usage)
print("\n---\n" + resp.choices[0].message.content)
