# -*- coding: utf-8 -*-
"""生成约 19MB 的《星云科技集团企业文化知识库》Word 文档。

章节结构包含 Title / Heading1（章）/ Heading2（节），适合知识库章节感知切分；
内容覆盖使命愿景价值观、行为准则、客户与质量文化、人才培养、员工关怀、
文化活动、榜样故事、价值观考核、合规诚信、社会责任与新员工融入等主题。

用法:
    .venv\\Scripts\\python.exe scripts\\gen_culture_kb_doc.py --chapters 450 --out C:\\Users\\w11\\Desktop\\星云科技集团企业文化知识库_19MB.docx
"""
from __future__ import annotations

import argparse
import io
import json
import random
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document

SEED = 20261229

THEMES = [
    ("使命愿景与价值观", "WH"),
    ("企业精神与经营理念", "JY"),
    ("员工共同行为准则", "XW"),
    ("管理者行为准则", "GL"),
    ("客户第一服务文化", "KH"),
    ("创新与质量文化", "CX"),
    ("协作与沟通文化", "XZ"),
    ("学习型组织与人才培养", "PX"),
    ("多元包容与员工关怀", "GH"),
    ("文化活动与仪式", "HD"),
    ("文化故事与榜样案例", "GS"),
    ("价值观考核与荣誉体系", "KH2"),
    ("合规诚信与商业道德", "HG"),
    ("社会责任与可持续发展", "ZR"),
    ("新员工文化融入", "XR"),
    ("文化落地工具与常见问答", "GJ"),
]

DEPTS = [
    "集团办公室", "战略发展部", "财务共享中心", "人力资源部", "法务合规部", "采购供应链中心",
    "品牌市场部", "华东交付一部", "华东交付二部", "华南交付部", "华北交付部", "西南交付部",
    "产品研发中心", "平台架构部", "数据智能部", "终端硬件部", "测试与质量部", "信息安全部",
    "客户成功部", "运维服务部", "行政后勤部", "审计监察部", "星云研究院", "海外业务部",
]
CITIES = [
    "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "重庆", "武汉", "西安", "长沙",
    "郑州", "青岛", "厦门", "福州", "合肥", "济南", "天津", "沈阳", "大连", "昆明", "贵阳", "南宁",
]
SURNAMES = list("王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤")
GIVEN = [
    "伟", "芳", "娜", "敏", "静", "丽", "强", "磊", "洋", "艳", "勇", "军", "杰", "娟", "涛", "明",
    "超", "秀英", "霞", "平", "刚", "桂英", "文博", "梓涵", "子轩", "雨桐", "浩然", "思远", "嘉怡",
    "晓峰", "志远", "海燕", "建国", "雅琴", "天宇", "梦琪", "俊杰", "诗涵", "一鸣", "若曦", "嘉豪",
]
VALUES = [
    "客户第一", "诚信担当", "创新进取", "协作共赢", "追求卓越", "长期主义", "务实高效", "开放包容",
    "敬畏质量", "主动补位", "结果导向", "持续学习",
]
SPIRITS = [
    "奋斗者精神", "工程师精神", "伙伴精神", "主人翁精神", "钉子精神", "创业精神", "工匠精神", "实干精神",
]
SCENARIOS = [
    "客户提出紧急需求", "跨部门项目协作", "线上故障响应", "方案评审与决策", "新人带教与融入",
    "质量与进度冲突", "供应商沟通与采购", "员工意见反馈", "绩效目标设定", "创新试点与复盘",
    "安全与合规检查", "文化活动组织", "客户投诉处理", "版本发布与上线", "知识分享与沉淀",
    "远程与海外协作", "预算与成本控制", "人才招聘与评估", "公益志愿活动", "日常会议与沟通",
]
ACTIVITIES = [
    "文化共识工作坊", "价值观故事分享会", "季度文化之星评选", "新员工文化第一课", "管理者文化圆桌",
    "客户之旅体验", "质量月专项活动", "创新马拉松", "跨部门结对共创", "年度文化庆典",
    "志愿服务日", "读书与学习分享", "文化墙共创", "一线走访与倾听", "复盘与改进会",
]
ASPECTS = [
    "理念解读", "行为指引", "实践案例", "落地方案", "常见问答", "检查清单", "考核办法", "活动记录",
    "制度说明", "培训材料", "复盘报告", "知识卡片",
]
SECTION_TITLES = [
    "理念内涵与核心要求", "岗位行为标准与操作指引", "典型场景与处理方式", "文化案例与经验复盘",
    "检查评估与改进机制", "沟通反馈与申诉渠道", "记录归档与知识沉淀", "常见问题与统一口径",
    "活动组织与参与方式", "价值观考核与激励规则", "管理者示范与责任要求", "协同接口与升级路径",
    "员工关怀与支持资源", "合规底线与风险提示", "学习资源与能力要求", "阶段目标与推进计划",
]

NARRATIVE_TEMPLATES = [
    "{dept}围绕「{value}」开展{activity}，由{person}牵头制定行动计划，并在{quarter}完成阶段复盘，参与员工覆盖{n2}人次。",
    "在{scenario}场景中，{dept}坚持「{value}」，{person}组织团队梳理关键节点{n2}个，将平均处理时长缩短{pct}。",
    "在{quarter}的{activity}上，{person}分享了{city}团队的实践：把「{value}」拆解为{n2}条可观察的行为标准，纳入日常例会检查。",
    "{dept}将「{value}」纳入{month}的团队例会，针对{scenario}形成{n2}条改进措施，目前已完成{n3}条，剩余事项明确了责任人和关闭日期。",
    "{person}在{activity}中提出，践行「{value}」不能停留在口号，要在{scenario}中明确先做什么、做到什么程度、由谁验收。",
    "{dept}在{quarter}组织了{n2}场{activity}，收集员工建议{n3}条，其中关于{scenario}的建议已纳入下阶段文化落地清单。",
    "面向{city}区域的新员工，{dept}安排{person}担任文化导师，通过{n2}次一对一交流帮助新人理解「{value}」在岗位中的具体做法。",
    "{dept}与{dept2}围绕{scenario}开展联合复盘，双方确认以「{value}」作为协作共识，减少跨部门等待时间{pct}。",
    "在{scenario}中，{person}主动补位协调资源，确保客户问题在{n3}小时内得到响应，并同步形成可复用的处理经验{n2}条。",
    "{dept}把「{value}」写进{quarter}的团队目标，采用周跟踪、月复盘的方式检查进展，当前整体达成率为{pct}。",
    "针对{scenario}中暴露出的沟通问题，{dept}邀请{dept2}共同梳理接口人和升级路径，明确重大事项须在{n2}小时内同步进展。",
    "{person}在{activity}上强调，管理者要以身作则，在{scenario}中先承担责任、再复盘流程，避免简单把问题归因于个人。",
    "{dept}在{city}办公区布置了「{value}」主题文化墙，展示团队在{scenario}中的真实做法，累计获得{n2}次员工点赞。",
    "{month}，{dept}面向{dept3}等{n3}个部门开放{activity}名额，报名人数达到{n2}人，反馈满意度为{kpi}。",
    "在{scenario}的复盘会上，{person}要求把有效做法沉淀为清单和模板，并在{n2}个工作日内同步到团队知识库。",
    "{dept}在{quarter}评选出{n2}位「{value}」践行榜样，{person}入选并分享了在{scenario}中的具体处理过程。",
    "{dept}将{activity}与业务例会结合，会议开始前用{n3}分钟分享一个「{value}」小故事，帮助团队对齐判断标准。",
    "在{scenario}中，{dept}主动听取客户和一线员工意见{n2}条，形成改进项{n3}条，并在{month}完成首轮验证。",
    "{person}在带教新人时强调，遇到{scenario}要先弄清事实和客户影响，再讨论方案，做到有依据、有记录、有反馈。",
    "{dept}在{quarter}开展文化落地自查，抽查记录{n2}份，发现待改进项{n3}条，均已明确整改责任人和完成时限。",
    "为支持{city}团队践行「{value}」，{dept}整理并发布了{n2}个典型案例，供员工在{scenario}中参考使用。",
    "在{activity}中，{dept2}与{dept}通过分组讨论形成共识{n3}条，重点明确了{scenario}中的协作边界与交付标准。",
    "{person}在{month}的员工座谈会上表示，文化落地要与日常流程结合，减少不必要的汇报材料，把时间用在解决实际问题上。",
    "{dept}对{quarter}的{activity}进行满意度回访，回收问卷{n2}份，整体满意度为{kpi}，员工建议已转交{dept2}跟进。",
]

CLAUSE_TEMPLATES = [
    "第{n3}条 在{scenario}中，员工应主动践行「{value}」，及时同步事实、影响与处理进展，不得隐瞒或延误关键信息。",
    "第{n3}条 管理者在{scenario}中承担示范责任，应以身作则遵守「{value}」行为标准，并在{month}前完成一次团队复盘。",
    "第{n3}条 {dept}每年至少组织{n2}次{activity}，活动记录、参与名单与改进事项应在活动结束后{n3}个工作日内归档。",
    "第{n3}条 涉及{scenario}的重大决策，应充分听取相关方意见，形成书面记录；对不同意见应如实记录并说明采纳情况。",
    "第{n3}条 员工在{scenario}中发现违反「{value}」或合规底线的行为，可通过直接上级、HRBP或文化邮箱如实反馈。",
    "第{n3}条 {dept}应将「{value}」纳入{quarter}团队例会与复盘议题，形成可执行的改进项，避免只做形式化宣贯。",
    "第{n3}条 在{scenario}中，跨部门协作应以客户价值和整体目标为先，接口人变更须提前{n2}个工作日同步相关团队。",
    "第{n3}条 {dept}开展{activity}应坚持务实节约原则，优先使用内部场地与线上资源，不得借活动名义安排无关支出。",
    "第{n3}条 新员工入职后{n2}周内应完成企业文化基础课程与岗位文化带教，带教记录由直接上级确认后归档。",
    "第{n3}条 对在{scenario}中主动担当、创造客户价值的团队和个人，{dept}可按集团荣誉体系提名季度文化之星。",
]

LEDGER_TEMPLATES = [
    "文化践行记录 {code} | 日期 {date} | 部门 {dept} | 记录人 {person} | 价值观 {value} | 场景 {scenario} | 行动 {activity} | 结果 已完成",
    "文化活动台账 {code} | 时间 {date} {clock} | 组织部门 {dept} | 活动 {activity} | 参与人数 {n2} | 满意度 {kpi} | 负责人 {person} | 状态 {status}",
    "榜样故事卡片 {code} | 主人公 {person} | 部门 {dept} | 主题 {value} | 场景 {scenario} | 关键行为 {activity} | 影响人数 {n2} | 收录日期 {date}",
    "价值观考核记录 {code} | 考核周期 {quarter} | 部门 {dept} | 被考核人 {person} | 评价等级 {grade} | 关键事例 {scenario} | 复核人 {person2} | 状态 {status}",
    "员工关怀回访 {code} | 日期 {date} | 员工 {person} | 部门 {dept} | 事项 {scenario} | 处理方式 {activity} | 满意度 {kpi} | 跟进人 {person2}",
    "文化改进清单 {code} | 提出日期 {date} | 提出部门 {dept} | 问题场景 {scenario} | 改进措施 {activity} | 责任人 {person} | 计划完成 {date2} | 状态 {status}",
]
HEX_CHARS = "0123456789ABCDEF"
GRADES = ["优秀", "良好", "合格", "待改进", "卓越"]
STATUSES = ["已完成", "进行中", "待评审", "已归档", "已验收", "待复核", "已关闭"]


def _rand_chars(rnd: random.Random, chars: str, n: int) -> str:
    return "".join(rnd.choice(chars) for _ in range(n))


def int_to_cn(n: int) -> str:
    digits = "零一二三四五六七八九"
    if n < 10:
        return digits[n]
    if n < 20:
        return "十" + (digits[n - 10] if n > 10 else "")
    if n < 100:
        t, u = divmod(n, 10)
        return digits[t] + "十" + (digits[u] if u else "")
    h, rest = divmod(n, 100)
    s = digits[h] + "百"
    if rest == 0:
        return s
    if rest < 10:
        return s + "零" + digits[rest]
    return s + int_to_cn(rest)


class Slots:
    def __init__(self, rnd: random.Random) -> None:
        self.rnd = rnd

    def gen(self) -> dict:
        r = self.rnd
        dept = r.choice(DEPTS)
        dept2 = r.choice(DEPTS)
        dept3 = r.choice(DEPTS)
        theme = r.choice(THEMES)
        year = 2026
        month_num = r.randint(1, 12)
        day = r.randint(1, 28)
        quarter_num = r.randint(1, 4)
        return {
            "dept": dept, "dept2": dept2, "dept3": dept3,
            "person": r.choice(SURNAMES) + r.choice(GIVEN),
            "person2": r.choice(SURNAMES) + r.choice(GIVEN),
            "city": r.choice(CITIES),
            "date": f"{year} 年 {month_num} 月 {day} 日",
            "date2": f"{year} 年 {r.randint(1, 12)} 月 {r.randint(1, 28)} 日",
            "month": f"{year} 年 {month_num} 月",
            "quarter": f"{year} 年第{int_to_cn(quarter_num)}季度",
            "theme": theme[0],
            "value": r.choice(VALUES),
            "spirit": r.choice(SPIRITS),
            "scenario": r.choice(SCENARIOS),
            "activity": r.choice(ACTIVITIES),
            "status": r.choice(STATUSES),
            "grade": r.choice(GRADES),
            "code": f"XN-{theme[1]}-{year}-{r.randint(1, 9999):04d}",
            "pct": f"{r.uniform(12, 68):.1f}%",
            "kpi": f"{r.uniform(88, 99.9):.1f}%",
            "num": r.randint(2, 9), "n2": r.randint(5, 48), "n3": r.randint(3, 29),
            "clock": f"{r.randint(0, 23):02d}:{r.randint(0, 59):02d}",
        }


class SlotProxy:
    def __init__(self, rnd: random.Random) -> None:
        self.rnd = rnd
        self.theme = rnd.choice(THEMES)[0]
        self.dept = rnd.choice(DEPTS)
        self.aspect = rnd.choice(ASPECTS)
        self.city = rnd.choice(CITIES)
        self.year = 2026
        self.quarter = f"Q{rnd.randint(1, 4)}"

    def gen(self) -> dict:
        return {
            "theme": self.theme, "dept": self.dept, "aspect": self.aspect,
            "city": self.city, "year": self.year, "quarter": self.quarter,
        }


def chapter_title(rnd: random.Random, used: set[str]) -> tuple[str, str]:
    while True:
        proxy = SlotProxy(rnd)
        s = proxy.gen()
        title = f"{s['theme']}·{s['dept']}{s['aspect']}（{s['year']}年{s['quarter']}）"
        if title not in used:
            used.add(title)
            return title, s["theme"]


def para_xml(text: str, style: str | None = None) -> str:
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    xml = escape(text)
    if style:
        return (
            f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
            f'<w:r><w:t xml:space="preserve">{xml}</w:t></w:r></w:p>'
        )
    return f'<w:p><w:r><w:t xml:space="preserve">{xml}</w:t></w:r></w:p>'


def build_docx(body_parts: list[str], out_path: Path) -> None:
    doc = Document()
    doc.add_paragraph("placeholder")
    buf = io.BytesIO()
    doc.save(buf)
    zin = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    items = {name: zin.read(name) for name in zin.namelist()}
    xml = items["word/document.xml"].decode("utf-8")
    body_open = xml.index("<w:body>") + len("<w:body>")
    sect_idx = xml.rindex("<w:sectPr")
    items["word/document.xml"] = (xml[:body_open] + "".join(body_parts) + xml[sect_idx:]).encode("utf-8")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zout:
        for name, data in items.items():
            zout.writestr(name, data)


def _core_chapters(body: list[str]) -> None:
    """开头固定章节：集团文化总纲与知识库使用说明。"""
    body.append(para_xml("星云科技集团企业文化知识库（2026 版）", "Title"))
    body.append(para_xml(
        "本知识库系统收录星云科技集团企业文化理念、员工与管理者行为准则、客户服务文化、创新质量文化、人才培养、"
        "员工关怀、文化活动、榜样案例、价值观考核、合规诚信、社会责任及新员工融入等内容，供集团各区域、各部门员工"
        "日常查阅、培训学习与文化落地参考。"
    ))
    core = [
        ("集团使命、愿景与核心价值观", [
            "集团使命：让先进技术真正走进产业现场，帮助客户提升效率、降低风险、创造可持续价值。",
            "集团愿景：成为客户信赖、员工自豪、社会尊重的产业智能化伙伴。",
            "集团核心价值观：客户第一、诚信担当、创新进取、协作共赢、追求卓越。",
            "核心价值观是所有员工做判断、定优先级和开展协作的共同标准。遇到复杂场景时，先确认客户影响，再确认事实与责任边界，随后讨论方案与时限。",
            "「客户第一」要求在{scenario}中主动了解客户真实问题，及时反馈进展，不以内部流程为由拖延。",
            "「诚信担当」要求如实汇报进展与风险，出现问题主动承担并推动解决，不隐瞒、不推诿。",
            "「创新进取」鼓励员工在{scenario}中提出改进方案，用小范围试点验证效果，再将有效做法沉淀为可复用经验。",
            "「协作共赢」要求跨部门以整体目标为先，接口清晰、信息透明、及时补位，避免各自为战。",
            "「追求卓越」要求把工作做到可验收的标准，关注质量、效率与长期影响，不满足于最低限度完成。",
        ]),
        ("员工共同行为准则", [
            "员工在日常工作中应做到按时守约、信息真实、响应及时、记录完整。承诺客户或同事的事项，应在约定时间内反馈结果或明确延期原因。",
            "面对客户诉求，先确认问题与影响范围，再明确处理人和处理时限；超出个人职责的事项应主动升级并跟进到底。",
            "跨部门协作中，应尊重专业分工，提前同步依赖条件与变更影响；出现分歧时以客户价值和事实数据为依据进行讨论。",
            "员工应持续学习岗位所需知识与技能，主动分享实践经验，把个人能力沉淀为团队可复用的方法与工具。",
            "遇到质量、安全、合规或数据隐私风险，应立即停止相关操作并按流程报告，不得存在侥幸心理。",
            "管理者应以身作则，公平对待团队成员，及时给予反馈与支持，为员工创造安全、开放、务实的沟通环境。",
        ]),
        ("企业文化落地与考核机制", [
            "集团建立“理念宣贯—行为转化—案例沉淀—考核激励—复盘改进”的文化落地机制，由集团办公室统筹，人力资源部、品牌市场部及各部门共同参与。",
            "各部门每季度至少开展一次文化主题活动，围绕实际业务场景讨论价值观行为标准，形成改进清单并跟踪关闭。",
            "员工价值观考核纳入绩效评价，重点考察客户意识、责任担当、协作精神、学习成长与合规表现，不简单以加班时长或材料数量评价。",
            "集团每季度评选文化之星与优秀文化团队，年度评选文化大使；典型案例收录进入企业文化知识库，供全体员工学习。",
            "员工可通过直接上级、HRBP、文化邮箱或员工座谈会反馈文化落地建议与问题，相关部门应在收到反馈后及时回应并保护反馈人隐私。",
        ]),
    ]
    for idx, (title, paragraphs) in enumerate(core, start=1):
        body.append(para_xml(f"第{int_to_cn(idx)}章 {title}", "Heading1"))
        for p_idx, paragraph in enumerate(paragraphs, start=1):
            if p_idx == 1:
                body.append(para_xml(f"{idx}.1 核心理念与要求", "Heading2"))
            elif p_idx == 6 and len(paragraphs) > 8:
                body.append(para_xml(f"{idx}.2 岗位行为与执行标准", "Heading2"))
            body.append(para_xml(paragraph))


def generate(n_chapters: int, out_path: Path) -> dict:
    rnd = random.Random(SEED)
    slots = Slots(rnd)
    used_titles: set[str] = set()
    body: list[str] = []
    _core_chapters(body)
    clause_no = 1

    for ch_idx in range(4, n_chapters + 4):
        title, _theme = chapter_title(rnd, used_titles)
        body.append(para_xml(f"第{ch_idx}章 {title}", "Heading1"))
        intro1 = rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen())
        intro2 = rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen())
        body.append(para_xml(f"本章围绕{title}进行系统说明。{intro1}{intro2}"))

        n_sections = rnd.randint(6, 9)
        for sec_idx in range(1, n_sections + 1):
            stitle = rnd.choice(SECTION_TITLES)
            body.append(para_xml(f"{ch_idx}.{sec_idx} {stitle}", "Heading2"))
            n_paras = rnd.randint(16, 24)
            for _ in range(n_paras):
                roll = rnd.random()
                if roll < 0.56:
                    n_sent = rnd.randint(2, 3)
                    text = "".join(rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen()) for _ in range(n_sent))
                elif roll < 0.78:
                    clause_no += 1
                    s = slots.gen()
                    s["n3"] = clause_no
                    text = rnd.choice(CLAUSE_TEMPLATES).format(**s)
                    text += rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen())
                else:
                    lines = [rnd.choice(LEDGER_TEMPLATES).format(**slots.gen()) for _ in range(rnd.randint(2, 4))]
                    text = "\n".join(lines)
                body.append(para_xml(text))

    build_docx(body, out_path)
    size = out_path.stat().st_size
    return {
        "path": str(out_path),
        "chapters": n_chapters,
        "sizeBytes": size,
        "sizeMB": round(size / 1024 / 1024, 2),
        "paragraphCount": len(body),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chapters", type=int, default=680)
    parser.add_argument("--out", type=Path, default=Path.home() / "Desktop" / "星云科技集团企业文化知识库_19MB.docx")
    args = parser.parse_args()
    t0 = time.time()
    info = generate(args.chapters, args.out)
    info["generateSeconds"] = round(time.time() - t0, 2)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())