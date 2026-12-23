"""社区 code design MCP 客户端 (one-shot-ui, stdio)
真实调用 MCP server 的 extract / tokens / plan 工具解析设计稿图片,
并把原始输出压缩为适合 DeepSeek 上下文的设计 IR (保留坐标/颜色/字号/OCR 文本)。

MCP 的 extract 只给 OCR 级 regions, 且会把截图灰色画布外框当成页面底色、把色板打碎,
因此叠加一层确定性像素解析 (design_analyzer) 产出 blueprint, 作为像素级真值优先使用。
"""
import asyncio
import json
import logging
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .config import MCP_PARSE_TIMEOUT, MCP_SERVER_ENTRY
from .design_analyzer import analyze as analyze_pixels

logger = logging.getLogger("server.mcp")


def _condense(extract: dict, tokens: dict, plan: dict) -> dict:
    """压缩 MCP 原始输出 -> 设计 IR (去掉 usedBy/像素统计等冗余, 保留还原所需全部事实)"""
    style_system = tokens.get("styleSystem") or {}
    impl = plan.get("implementationPlan") or {}

    palette = [
        {"hex": c.get("hex"), "ratio": round(c.get("frequency", 0), 4)}
        for c in (extract.get("colors") or [])[:10]
    ]
    font_sizes = sorted(
        extract.get("fontSizes") or [], key=lambda f: f.get("count", 0), reverse=True
    )[:12]
    regions = [
        {
            "role": r.get("role"),
            "x": r.get("x"), "y": r.get("y"),
            "w": r.get("width"), "h": r.get("height"),
        }
        for r in (extract.get("regions") or [])
    ]
    texts = [
        {
            "text": t.get("text"),
            "x": t.get("x"), "y": t.get("y"),
            "w": t.get("width"), "h": t.get("height"),
            "fontSize": t.get("fontSize"), "fontWeight": t.get("fontWeight"),
        }
        for t in (extract.get("text") or [])[:60]
    ]
    radii = [t.get("value") for t in (tokens.get("tokens") or []) if t.get("type") == "radius"][:8]
    shadows = [t.get("value") for t in (tokens.get("tokens") or []) if t.get("type") == "shadow"][:4]
    anchors = [
        {
            "name": n.get("name"), "role": n.get("role"),
            "strategy": n.get("strategy"), "bounds": n.get("bounds"),
        }
        for n in (impl.get("nodes") or [])
        if n.get("role") in {"main", "header", "nav", "footer", "section", "aside", "card", "list"}
    ][:30]

    return {
        "canvas": extract.get("image"),
        "units": extract.get("units", "image-px"),
        "background": extract.get("background"),
        "palette": palette,
        "fontSizes": font_sizes,
        "layoutStrategy": extract.get("layoutStrategy"),
        "regions": regions,
        "ocrTexts": texts,
        "spacingBaseUnit": (style_system.get("spacing") or {}).get("baseUnit"),
        "radii": radii,
        "shadows": shadows,
        "implementationPlan": {
            "page": impl.get("page"),
            "anchors": anchors,
            "repeatedPatterns": (impl.get("repeatedPatterns") or [])[:10],
            "cssPrimitives": impl.get("cssPrimitives"),
        },
    }


def _merge_blueprint(ir: dict, blueprint: dict) -> dict:
    """把像素蓝图并入 IR: 蓝图字段是像素级真值, MCP 的 background/regions 降级为参考"""
    cards = []
    for i, box in enumerate(blueprint.get("cards") or [], start=1):
        texts = box.get("texts") or []
        cards.append({
            "id": f"card{i}",
            "x": box["x"], "y": box["y"], "w": box["w"], "h": box["h"],
            "bg": box["bg"],
            "shape": box["shape"],
            "layout": box.get("layout"),
            "chartArea": box.get("chartArea"),
            # 表格的列坐标/行分隔线: 不给模型, 它就自己均分列 (实测 6 列会被摊成 4 列)
            "grid": box.get("grid"),
            # 内容到四边的实测距离
            "padding": box.get("padding"),
            "swatches": [
                {"x": s["x"], "y": s["y"], "w": s["w"], "h": s["h"],
                 "hex": s["hex"], "shape": s["shape"]}
                for s in (box.get("swatches") or [])[:4]
            ],
            "bands": [
                {"y": b["y"], "h": b["h"], "x": b["x"], "w": b["w"],
                 "fontSize": b.get("fontSize"), "kind": b.get("kind"),
                 # 行内分段: 同一行里"13px 灰标签 + 11px 绿涨幅"靠它才能区分
                 "segments": [
                     {"x": g["x"], "w": g["w"], "fontSize": g.get("fontSize"),
                      "color": g.get("color"), "bold": g.get("bold")}
                     for g in (b.get("segments") or [])[:10]
                 ]}
                for b in (box.get("bands") or [])[:16]
            ],
            "texts": [{"t": t.get("text"), "size": t.get("size")} for t in texts[:8]],
        })
    # 按 y 聚成行, 让模型看清网格
    rows: dict[int, list[str]] = {}
    for card in cards:
        key = next((k for k in rows if abs(k - card["y"]) <= 8), card["y"])
        rows.setdefault(key, []).append(card["id"])
    merged = dict(ir)
    merged["blueprint"] = {
        "priority": "PIXEL TRUTH — 优先级高于下面 MCP 的 background / palette / regions",
        "canvas": blueprint["canvas"],
        "page": blueprint["page"],
        "sidebar": blueprint["sidebar"],
        "topbar": blueprint["topbar"],
        "content": blueprint["content"],
        "accent": blueprint["accent"],
        "palette": blueprint["palette"][:10],
        "cards": cards,
        "rows": [{"y": y, "cards": ids} for y, ids in sorted(rows.items())],
        "headerBands": blueprint.get("headerBands") or [],
        "sidebarBands": blueprint.get("sidebarBands") or [],
        # 页面留白 / 卡片行列间距 (实测 px)
        "spacing": blueprint.get("spacing") or {},
        "note": blueprint["note"],
    }
    # MCP 的 background 若与蓝图冲突（带灰色画布外框时必然冲突），标注作废
    if ir.get("background") and str(ir["background"]).lower() != blueprint["page"]["bg"].lower():
        merged["background"] = (
            f"{ir['background']} (⚠️ 含截图外框, 作废; 真实页面底色见 blueprint.page.bg="
            f"{blueprint['page']['bg']})"
        )
    return merged


async def _parse_one(image_path: str) -> dict:
    if not Path(MCP_SERVER_ENTRY).exists():
        raise RuntimeError(
            f"社区 MCP server 未安装: {MCP_SERVER_ENTRY}。"
            "请在 server-py/mcp-server 目录执行 npm install one-shot-ui"
        )
    params = StdioServerParameters(command="node", args=[str(MCP_SERVER_ENTRY)])
    logger.info("🔌 [MCP] 连接社区 one-shot-ui MCP server (stdio)...")
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            logger.info("✅ [MCP] 已连接, 开始解析: %s", image_path)
            results: dict[str, dict] = {}
            for tool in ("extract", "tokens", "plan"):
                result = await session.call_tool(tool, {"image_path": image_path})
                if result.is_error:
                    raise RuntimeError(f"MCP 工具 {tool} 返回错误: {result.content}")
                text = "".join(getattr(c, "text", "") for c in result.content)
                results[tool] = json.loads(text)
                logger.info("📞 [MCP] %s 完成 (%d chars)", tool, len(text))
    ir = _condense(results["extract"], results["tokens"], results["plan"])

    # 确定性像素解析: 修正底色/色板/几何, 并把 OCR 文本归属到卡片
    try:
        blueprint = await asyncio.to_thread(
            analyze_pixels, image_path, results["extract"].get("text") or []
        )
        ir = _merge_blueprint(ir, blueprint)
    except Exception as error:  # noqa: BLE001
        logger.warning("[Pixels] 像素解析失败, 退回 MCP 粗解析: %s", error)
    return ir


async def parse_design(image_paths: list[str]) -> dict:
    """解析设计稿图片 (首图为主体, 其余作为附加参考页)"""
    if not image_paths:
        raise ValueError("MCP 工作流需要至少一张设计稿图片")
    primary = await asyncio.wait_for(_parse_one(image_paths[0]), timeout=MCP_PARSE_TIMEOUT)
    extras = []
    for extra_path in image_paths[1:3]:
        try:
            extras.append(await asyncio.wait_for(_parse_one(extra_path), timeout=MCP_PARSE_TIMEOUT))
        except Exception as error:  # noqa: BLE001
            logger.warning("[MCP] 附加图片解析失败 (忽略): %s", error)
    if extras:
        primary["extraDesigns"] = extras
    return primary