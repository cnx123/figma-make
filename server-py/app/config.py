"""全局配置: 环境变量 + SSE 节点事件映射 (与原版 server/config/chat.ts 对齐)"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # server-py/
load_dotenv(BASE_DIR / ".env")

PORT = int(os.getenv("PORT", "7002"))
TEMPLATE_DIR = BASE_DIR / "templates" / "vue3-ts"
MOCK_DIR = BASE_DIR / "mock"
UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

# 语音识别：主引擎为 DeepSeek ASR 云端大模型（复用 DEEPSEEK_API_KEY）；本机 Whisper 作为兜底缓存目录
WHISPER_CACHE_DIR = Path(os.getenv("WHISPER_CACHE_DIR", str(BASE_DIR / ".cache" / "whisper")))

# 社区 code design MCP server (one-shot-ui): 确定性设计稿解析, 本地 stdio, 无需 API Key
MCP_SERVER_ENTRY = BASE_DIR / "mcp-server" / "node_modules" / "one-shot-ui" / "dist" / "mcp.mjs"
MCP_PARSE_TIMEOUT = int(os.getenv("MCP_PARSE_TIMEOUT", "180"))

# 节点名 -> SSE 事件类型 / 输出字段 Key
# 事件名与原版 Traditional 流程完全一致, 保证前端思维链契约不变
NODE_HANDLERS: dict[str, dict] = {
    "analysisNode": {"type": "analysis", "key": "analysis"},
    "capabilityNode": {"type": "capabilities", "key": "capabilities"},
    "uiNode": {"type": "ui", "key": "ui"},
    "componentNode": {"type": "components", "key": "components"},
    "structureNode": {"type": "structure", "key": "structure"},
    "typeNode": {"type": "types", "key": "types"},
    "utilsNode": {"type": "utils", "key": "utils"},
    "mockDataNode": {"type": "mockData", "key": "mockData"},
    "serviceNode": {"type": "service", "key": "service"},
    "hooksNode": {"type": "hooks", "key": "hooks"},
    "componentSubgraph": {"type": "componentsCode", "key": "componentsCode"},
    "pageSubgraph": {"type": "pagesCode", "key": "pagesCode"},
    "layoutNode": {"type": "layouts", "key": "layouts"},
    "styleGenNode": {"type": "styles", "key": "styles"},
    "appGenNode": {"type": "app", "key": "app"},
    "assembleNode": {"type": "files", "key": "files"},
    "postProcessNode": {"type": "files", "key": "files"},
    # 需求验收: 先推修复后的 files (若有修复), 再推 requirementCheck 摘要
    "requirementCheckNode": {"events": [("files", "files"), ("requirementCheck", "requirementCheck")]},
    # 运行检查: 先推修复后的 files (若有修复), 再推 verify 摘要
    "verifyNode": {"events": [("files", "files"), ("verify", "verify")]},
}

# MCP 工作流 (设计稿图片 -> MCP 解析 -> DeepSeek 生成) 节点事件映射
MCP_NODE_HANDLERS: dict[str, dict] = {
    "designParseNode": {"type": "designParse", "key": "designParse"},
    "codePlanNode": {"type": "codePlan", "key": "codePlan"},
    "codeGenNode": {"type": "codeGen", "key": "codeGen"},
    "assembleNode": {"type": "files", "key": "files"},
    "postProcessNode": {"type": "files", "key": "files"},
    "verifyNode": {"events": [("files", "files"), ("verify", "verify")]},
}

# 对话式修改工作流 (已有代码 -> 意图判断 -> 增量修改 -> 组装 -> 运行检查)
EDIT_NODE_HANDLERS: dict[str, dict] = {
    "editIntentNode": {"events": [("editIntent", "editIntent"), ("reply", "reply")]},
    "editApplyNode": {"type": "editApply", "key": "editApply"},
    "editAssembleNode": {"type": "files", "key": "files"},
    "postProcessNode": {"type": "files", "key": "files"},
    "verifyNode": {"events": [("files", "files"), ("verify", "verify")]},
    "selfCheckNode": {"type": "selfCheck", "key": "selfCheck"},
}

# 知识库问答工作流 (语义扩充 -> 向量化 -> 向量检索 -> TOP3 排序 -> 整合生成回答)
KNOWLEDGE_NODE_HANDLERS: dict[str, dict] = {
    "kbExpandNode": {"type": "kbExpand", "key": "kbExpand"},
    "kbVectorizeNode": {"type": "kbVectorize", "key": "kbVectorize"},
    "kbRetrieveNode": {"type": "kbRetrieve", "key": "kbRetrieve"},
    "kbRankNode": {"type": "kbRank", "key": "kbRank"},
    "kbIntegrateNode": {"events": [("kbAnswer", "kbAnswer"), ("reply", "reply")]},
}