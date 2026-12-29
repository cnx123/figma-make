# -*- coding: utf-8 -*-
"""生成约 10MB 的《星云科技集团 2026 年度公司资料汇编》Word 文档, 用于大文件 RAG 检索效率测试。

特点:
- 章节结构完整 (Title / Heading 1 第X章 / Heading 2 X.Y 小节), 走知识库的章节感知切分链路
- 内容为程序化生成的企业资料 (制度条款、流程说明、会议纪要、台账记录、项目档案等), 随机种子固定可复现
- 在正文中埋入 14 条唯一事实 (needles) 并输出 rag_needles.json, 供检索评测核对命中与排名

用法:
    .venv\\Scripts\\python.exe scripts\\gen_large_company_doc.py --chapters 240 --out-dir ..\\test-data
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

DEPTS = [
    ("集团办公室", "ZB"), ("战略发展部", "ZL"), ("财务共享中心", "CW"), ("人力资源部", "RL"),
    ("法务合规部", "FW"), ("采购供应链中心", "CG"), ("品牌市场部", "PP"), ("华东交付一部", "HD1"),
    ("华东交付二部", "HD2"), ("华南交付部", "HN"), ("华北交付部", "HB"), ("西南交付部", "XN"),
    ("产品研发中心", "YC"), ("平台架构部", "PT"), ("数据智能部", "SJ"), ("终端硬件部", "YD"),
    ("测试与质量部", "CS"), ("信息安全部", "AQ"), ("客户成功部", "KH"), ("运维服务部", "YW"),
    ("行政后勤部", "XZ"), ("审计监察部", "SJ2"), ("星云研究院", "YJ"), ("海外业务部", "HW"),
]
CITIES = [
    "北京", "上海", "广州", "深圳", "杭州", "南京", "苏州", "成都", "重庆", "武汉", "西安", "长沙",
    "郑州", "青岛", "厦门", "福州", "合肥", "济南", "天津", "沈阳", "大连", "昆明", "贵阳", "南宁",
    "海口", "兰州", "太原", "石家庄", "南昌", "无锡", "佛山", "东莞", "珠海", "宁波",
]
SURNAMES = list("王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤")
GIVEN = [
    "伟", "芳", "娜", "敏", "静", "丽", "强", "磊", "洋", "艳", "勇", "军", "杰", "娟", "涛", "明",
    "超", "秀英", "霞", "平", "刚", "桂英", "文博", "梓涵", "子轩", "雨桐", "浩然", "思远", "嘉怡",
    "晓峰", "志远", "海燕", "建国", "雅琴", "天宇", "梦琪", "俊杰", "诗涵", "一鸣", "若曦", "嘉豪",
]
PRODUCTS = [
    "星云智脑 Pro 2", "星云智脑 X1", "星云数据中台", "星云物联网平台", "星云巡检宝", "星云边缘网关 EG-300",
    "星云云桌面", "星云 BI 分析平台", "星云低代码平台", "星云知识库引擎", "星云视频会商系统", "星云能耗管理平台",
    "星云视觉质检一体机", "星云设备卫士", "星云流程自动化引擎",
]
MODULES = [
    "数据接入模块", "指标计算引擎", "权限中心", "告警通知服务", "设备接入网关", "任务调度器", "日志审计模块",
    "报表渲染组件", "模型推理服务", "消息推送中心", "文件存储服务", "多租户管理模块", "计费结算模块",
    "工作流编排引擎", "检索服务", "监控大盘",
]
PROJECTS = [
    "星辰计划", "凤凰计划", "鲲鹏计划", "北斗升级工程", "启航计划", "天枢平台", "凌云计划", "海燕计划",
    "青松计划", "磐石工程", "星河项目", "远航计划", "旭日工程", "春雨计划", "金桥项目", "灯塔工程",
    "长风计划", "泰山工程", "飞虹项目", "灵犀计划",
]
CUSTOMERS = [
    "华南城投集团", "江海能源股份", "华东轨道集团", "北方重工集团", "苏州工业园区管委会", "粤海水务集团",
    "云岭矿业", "鹏城机场集团", "钱塘江港务", "川渝高速集团", "海西电子科技", "湘江新区城运中心",
    "齐鲁医药集团", "赣江新区管委会", "渤海石化", "鹭岛港务集团",
]
SUPPLIERS = [
    "恒通电子", "蓝海智造", "中科光电", "广联精密", "华岳半导体", "瑞丰新材料", "东升模组", "宏图机柜",
    "同创电源", "英泰传感器", "博远线缆", "精诚模具", "海川包装", "鼎信物流", "润泽散热",
]
STATUS = ["已完成", "进行中", "待评审", "已归档", "已验收", "待复核", "已关闭", "已上线"]
ACTIVITIES = [
    "需求评审", "版本发布", "设备巡检", "合同评审", "供应商准入", "预算调整", "安全审计", "客户回访",
    "培训交付", "故障复盘", "资产盘点", "文档归档", "接口联调", "压力测试", "数据迁移", "验收会议",
    "风险评估", "代码评审", "现场实施", "值班交接",
]
ASPECTS = [
    "管理规范", "操作指引", "实施细则", "检查清单", "考核办法", "应急手册", "数据口径说明", "项目档案",
    "复盘报告", "技术方案", "服务标准", "工作流程",
]
SECTION_TITLES = [
    "适用范围与职责分工", "业务流程与操作规范", "检查要点与考核标准", "风险控制与应急预案",
    "数据记录与档案管理", "常见问题与处理口径", "资源配置与进度安排", "术语说明与参考依据",
    "权限矩阵与审批要求", "质量指标与验收标准", "沟通机制与升级路径", "成本控制与预算约束",
]

NARRATIVE_TEMPLATES = [
    "{dept}负责{city}区域{product}相关项目的整体统筹，{person}担任本期项目负责人，牵头制定里程碑计划并跟踪执行偏差。",
    "截至{date}，{dept}累计完成{num}项{activity}工作，覆盖{n2}家单位，整体完成率达到{pct}，较上季度提升{n3}个百分点。",
    "在本期{activity}过程中，{dept}与{dept2}共同梳理了{num}个关键节点，对{module}的输入输出口径进行了统一，减少重复录入约{n2}小时/周。",
    "{person}在{month}的例会上提出，{product}在{city}区域部署时应优先评估现网带宽与机房承重条件，避免上线后出现性能瓶颈。",
    "根据《{code}》文件要求，{dept}需在{month}前完成{project}的阶段验收材料准备，并将评审记录同步归档至集团知识库。",
    "针对{customer}反馈的{module}响应偏慢问题，{dept}组织{num}名工程师开展专项排查，定位为索引未及时重建，修复后平均耗时下降{pct}。",
    "{dept}在{date}组织的{activity}中，抽查了{n2}份记录，其中{n3}份存在签字不完整的情况，已要求责任人在{num}个工作日内完成整改。",
    "{project}当前处于{substatus}阶段，预算执行率为{pct}，{person}要求各小组严格控制差旅与外协支出，确保年度成本目标不突破。",
    "{dept}联合{dept2}对{supplier}提供的{module}开展到货检验，共抽检{n2}批次，合格率为{kpi}，不合格批次已按合同约定退换。",
    "为保障{customer}系统稳定运行，{dept}在{city}现场部署了{num}套{product}设备，并建立了每日巡检与每周健康度报告机制。",
    "在{activity}会议上，{person}强调{dept}与{dept2}之间的接口人必须保持信息同步，重大变更须提前{n2}个工作日发起变更申请。",
    "{month}期间，{dept}共受理{customer}提交的服务工单{n2}单，其中咨询类占比{pct}，平均首次响应时间为{n3}分钟，满意度为{kpi}。",
    "{product}在本次版本迭代中新增了{module}的批量导入能力，单次最多支持{n2}条记录，导入任务失败时支持断点续传与错误明细导出。",
    "根据集团统一部署，{dept}于{date}启动了{project}的二期建设，重点围绕{module}的数据治理与权限隔离展开，预计投入{num}人月。",
    "{person}在审阅{dept}提交的{activity}报告后指出，部分台账记录缺少编号与责任人信息，要求按照《{code}》的格式在{num}日内补充完整。",
    "{dept}对{city}办公区的网络与终端设备进行了全面盘点，共登记资产{n2}台，发现闲置设备{n3}台，已统一调剂至{dept2}使用。",
    "在本次{activity}中，{dept}采用了{product}的自动化巡检能力，将原本需要{n2}人天的检查工作压缩到{n3}小时完成，显著降低了人工投入。",
    "{customer}的{project}已完成{module}的联调测试，测试用例执行{n2}条，通过率{kpi}，剩余{n3}条问题已录入缺陷跟踪系统并明确修复计划。",
    "按照年度培训计划，{dept}于{month}组织开展了{n2}场{product}专题培训，参训人员覆盖{dept2}等{n3}个部门，考核合格率为{kpi}。",
    "{dept}在{activity}中发现，部分历史文档的命名缺少统一规则，容易造成版本混淆，后续将统一采用“编号+日期+版本号”的命名规范。",
    "{person}负责的{module}优化方案已于{date}通过评审，方案将原有的同步调用改为异步消息队列处理，预计可降低高峰期超时率{pct}。",
    "结合{project}的实际进度，{dept}建议将{module}的交付节点调整至{date}，并在调整后补充{n2}轮回归测试，以降低上线风险。",
    "{dept}本季度围绕{city}区域的{product}交付目标，累计派出工程师{n2}人次，现场支持时长{n3}小时，客户书面表扬{num}次。",
    "在{activity}过程中，{dept}与{supplier}就{module}的关键参数进行了多轮确认，最终明确了接口协议、数据格式与验收边界。",
    "{month}的经营分析显示，{dept}承接的{project}回款进度为{pct}，较计划滞后{n3}天，主要受{customer}内部审批周期影响。",
    "{person}在对{dept}的{activity}记录进行复核时，重点关注了审批链是否完整、附件是否齐全以及金额口径是否与财务系统一致。",
    "为配合{project}上线，{dept2}在{date}前完成了{n2}台服务器的资源扩容与网络策略开通，并通过了{dept}组织的压力测试。",
    "{dept}针对{module}梳理出{n2}类典型故障场景，逐项编写了处置手册与回退方案，确保出现异常时能够在{n3}分钟内恢复业务。",
    "在{customer}的{project}中，{dept}通过引入{product}的{module}能力，实现了对{n2}类设备的统一纳管，巡检覆盖率提升至{kpi}。",
    "{dept}在{month}完成了{num}份历史合同的电子化归档工作，并对合同要素进行了结构化抽取，便于后续按客户与金额快速检索。",
    "{person}指出，{project}的验收材料应当体现可量化的业务价值，例如{activity}工时下降{pct}、异常发现及时率提升{n3}个百分点等。",
    "{dept}牵头制定的《{code}》已于{date}正式发布，文件明确了各岗位在{activity}中的职责边界以及违规情形的处理方式。",
    "经过{n2}轮修改，{dept}提交的{project}实施方案获得评审组一致通过，方案对{module}的部署架构、容量规划与安全策略做了详细说明。",
    "{dept}在{activity}中发现的{n3}项问题已全部录入问题清单，其中{n2}项已完成闭环，剩余事项由{person}负责跟进并每周汇报进展。",
    "为提升{product}在{city}区域的服务质量，{dept}建立了区域备件库，常备备件{n2}种，确保常用故障件在{n3}小时内送达现场。",
    "{month}，{dept}参与了{customer}组织的{activity}，现场演示了{module}的完整操作流程，并就数据迁移方案达成一致意见。",
    "{dept}对{dept2}提交的{activity}申请进行了合规性审查，重点核对预算科目、采购方式与合同条款，提出修改意见{n2}条。",
    "{person}介绍，{product}下一阶段将重点优化{module}在弱网环境下的稳定性，目前已在内测环境完成{n2}天的连续运行验证。",
    "{dept}按照集团要求开展了年度{activity}自查，共覆盖{n2}个业务单元、{n3}个关键流程，自查结果将作为年度考核的重要依据。",
    "在{project}的推进过程中，{dept}建立了周例会与月度复盘机制，累计输出会议纪要{num}份，明确了{n2}项重点督办事项。",
    "{customer}对{project}的阶段成果表示认可，特别是{module}上线后问题处理效率明显提升，希望双方在{month}前完成二期规划。",
    "{dept}在{date}完成了{num}个试点站点的部署工作，现场收集用户反馈{n2}条，其中{n3}条已纳入下一版本的需求池。",
    "{person}要求，涉及{dept}的{activity}材料必须经过两级审核，原始记录保存期限不少于{n2}年，电子档案需在集团文档平台同步备份。",
    "{dept}与{dept2}共同评估了{supplier}的交付能力，从质量体系、产能规模、响应速度等{num}个维度打分，综合得分为{kpi}分。",
    "{month}，{dept}在{city}组织开展了{project}的应急演练，模拟核心节点宕机场景，验证了主备切换流程可在{n3}分钟内完成。",
    "{dept}开发的{module}已接入{n2}套业务系统，日均处理消息{n3}万条，运行期间未发生数据丢失与重复消费问题。",
    "围绕{customer}提出的降本诉求，{dept}对{project}的资源配置进行了重新测算，预计通过优化{n2}项流程可节约成本{pct}。",
    "{person}在审阅{dept}的{activity}方案时建议，先选取{n2}个站点开展小范围试点，待验证稳定后再逐步推广至{city}全域。",
    "{dept}针对新入职员工开展了岗位技能摸底，根据评估结果制定个性化带教计划，平均培养周期由{n2}周缩短至{n3}周。",
    "{project}的技术方案评审会于{date}召开，评审组认为{module}的容器化部署方案可行，但需补充容量压测数据与回滚预案。",
    "在{activity}中，{dept}发现部分报表指标口径不一致，经与{dept2}确认后统一了统计规则，并更新了《{code}》中的相关定义。",
    "{dept}在{month}配合完成了{customer}全站的等保测评，整改风险项{n2}项，整改完成率{kpi}，测评结论为符合要求。",
    "{person}表示，{dept}将继续完善{module}的监控指标，新增延迟、错误率与饱和度三类告警，确保问题能够在{n3}分钟内被发现。",
    "{dept}对{project}近{n2}个月的运行数据进行了分析，识别出三个高耗能环节，通过调整调度策略使整体能耗下降{pct}。",
    "{supplier}于{date}向{dept}交付了{n2}批{module}物料，经抽检外观与性能指标均符合技术要求，相关合格证明已随货归档。",
    "{dept}组织{dept2}、{dept3}召开了{project}专题协调会，就{activity}的分工、时间节点与验收标准达成一致，并形成了督办清单。",
]

CLAUSE_TEMPLATES = [
    "第{n3}条 各部门在开展{activity}前，应填写《{code}》申请表并附相关说明材料，经部门负责人审批后提交{dept}备案。",
    "第{n3}条 涉及金额超过{amount}的{activity}事项，须由{dept}与财务共享中心联合审核，并报分管领导审批后方可执行。",
    "第{n3}条 {dept}应当建立完整的{activity}台账，记录编号、日期、责任人、办理结果等信息，留存期限不得少于{n2}年。",
    "第{n3}条 未经批准不得擅自变更{project}的范围、进度或预算；确需变更的，应重新履行评审程序并更新风险评估记录。",
    "第{n3}条 {product}的{module}发生重大变更时，须提前{n2}个工作日通知{dept2}及客户接口人，并提供回退方案。",
    "第{n3}条 {dept}每季度至少组织一次{activity}专项检查，对发现的问题下发整改通知单，整改完成率应达到{kpi}以上。",
    "第{n3}条 任何人员不得将涉及客户的数据复制到个人设备或用于非工作用途，违反规定的按集团信息安全管理制度处理。",
    "第{n3}条 供应商{supplier}的年度绩效评价由{dept}牵头，从交付及时率、质量合格率、服务响应速度等方面综合评定。",
    "第{n3}条 {project}的里程碑评审应形成书面结论，明确通过、有条件通过或不通过；有条件通过的须列明整改项与关闭时限。",
    "第{n3}条 各岗位人员离岗或调岗时，应在{n2}个工作日内完成工作交接，交接清单需经直接上级与{dept}共同确认。",
]

LEDGER_TEMPLATES = [
    "台账记录 {code} | 日期 {date} | 责任部门 {dept} | 责任人 {person} | 事项 {activity} | 关联项目 {project} | 状态 {status}",
    "工单编号 {code} | 提交时间 {date} {clock} | 客户 {customer} | 涉及产品 {product} | 设备序列号 SN-{h4}-{h8}-{h8} | 处理模块 {module} | 处理人 {person} | 状态 {status}",
    "资产条目 {code} | 资产序列号 SN-{h8}-{h4}-{h8} | 固件版本 v{n2}.{n3}.{num} | MAC {mac} | 校验码 {h16} | 存放地点 {city} | 所属部门 {dept} | 盘点日期 {date} | 状态 {status}",
    "审计流水 {ts} | 事件编号 EV-{h8}{h8}{h8} | 终端指纹 {guid} | 账号 {account} | 来源地址 {ip} | 操作 {activity} | 对象 {module} | 结果 {status} | 追踪码 {ulid}",
    "会议纪要 {code} | 时间 {date} {clock} | 主持 {person} | 参会部门 {dept}、{dept2} | 议题 {activity} | 决议 {num} 项 | 状态 {status} | 文档指纹 {h16}",
    "巡检记录 {code} | 采集时间 {ts} | 站点 {city} | 设备序列号 EG300-{h8}{h8} | 温度 {temp}℃ | 电压 {volt}V | 在线时长 {uptime} 小时 | 采集端 {ip} | 状态 {status}",
]

HEX_CHARS = "0123456789ABCDEF"
B32_CHARS = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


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


NEEDLES = [
    {"id": "N01", "frac": 0.05,
     "text": "根据《XN-CW-2026-017 差旅费管理办法》，集团员工因公出差至一线城市，住宿费报销上限为每晚 680 元，须在出差结束后 15 个工作日内提交报销申请，逾期需由部门负责人书面说明原因。",
     "question": "一线城市出差住宿费每晚报销上限是多少？", "expected": [["680 元", "680元"]], "answer": "每晚 680 元"},
    {"id": "N02", "frac": 0.12,
     "text": "员工入职满 3 年后，可享受每年 12 天带薪年假；当年未休完的年假最多可结转 5 天至次年 3 月 31 日，逾期自动作废。",
     "question": "入职满 3 年的员工每年有几天带薪年假？", "expected": [["12 天", "12天"]], "answer": "12 天"},
    {"id": "N03", "frac": 0.19,
     "text": "星云智脑 Pro 2 边缘推理网关的峰值算力为 128 TOPS，典型功耗 38 瓦，支持 -20℃ 至 60℃ 宽温运行，整机防护等级达到 IP65。",
     "question": "星云智脑 Pro 2 边缘推理网关的峰值算力和典型功耗是多少？", "expected": [["128 TOPS", "128TOPS"], ["38 瓦", "38瓦"]], "answer": "128 TOPS，典型功耗 38 瓦"},
    {"id": "N04", "frac": 0.26,
     "text": "「凤凰计划」由华东交付二部牵头实施，项目总预算 1280 万元，计划于 2026 年 10 月 18 日完成终验，项目经理为顾思远。",
     "question": "凤凰计划的总预算和终验日期是什么？", "expected": [["1280 万元", "1280万元"], ["2026 年 10 月 18 日"]], "answer": "总预算 1280 万元，2026 年 10 月 18 日完成终验"},
    {"id": "N05", "frac": 0.33,
     "text": "集团客服热线 95100 提供 7×24 小时服务，VIP 客户享有专属快速通道，人工平均响应时间不超过 30 秒，工单首次解决率考核目标为 92%。",
     "question": "客服热线 95100 的人工平均响应时间是多少？", "expected": [["30 秒", "30秒"]], "answer": "不超过 30 秒"},
    {"id": "N06", "frac": 0.40,
     "text": "集团 VPN 双因子认证令牌每 90 天强制更换一次，登录密码长度不得少于 12 位，且必须同时包含大写字母、小写字母、数字和特殊字符。",
     "question": "VPN 双因子认证令牌多久必须更换一次？", "expected": [["90 天", "90天"]], "answer": "每 90 天"},
    {"id": "N07", "frac": 0.47,
     "text": "加班餐补标准为每人每次 45 元；工作日晚间 21:00 后加班可报销打车费用，单次上限 80 元，每月累计不超过 600 元。",
     "question": "工作日晚间加班打车费用单次上限是多少？", "expected": [["80 元", "80元"]], "answer": "单次上限 80 元"},
    {"id": "N08", "frac": 0.54,
     "text": "星云数据中台标准版年订阅费为 18.8 万元，专业版年订阅费为 36.6 万元，两个版本均包含 5×8 小时远程技术支持，旗舰版需单独报价。",
     "question": "星云数据中台专业版的年订阅费是多少？", "expected": [["36.6 万元", "36.6万元"]], "answer": "36.6 万元/年"},
    {"id": "N09", "frac": 0.61,
     "text": "新员工入职培训为期 10 天，课程涵盖企业文化、产品知识、信息安全与安全生产四个模块，结业考核成绩达到 80 分以上方可办理转正。",
     "question": "新员工入职培训为期几天，结业考核多少分以上可以转正？", "expected": [["10 天", "10天"], ["80 分", "80分"]], "answer": "为期 10 天，考核 80 分以上"},
    {"id": "N10", "frac": 0.68,
     "text": "广州南沙数据中心一期可容纳 3200 个标准机柜，设计 PUE 为 1.28，采用双路市电加柴油发电机备电，全年可用性目标为 99.99%。",
     "question": "广州南沙数据中心一期可容纳多少个标准机柜？", "expected": [["3200 个", "3200个", "3200"]], "answer": "3200 个标准机柜"},
    {"id": "N11", "frac": 0.75,
     "text": "华南城投集团上线星云巡检宝后，设备巡检效率提升 47%，年度运维成本节约 216 万元，巡检漏检率由 6.3% 下降至 0.8%。",
     "question": "华南城投集团上线星云巡检宝后巡检效率提升了多少？", "expected": [["47%"]], "answer": "提升 47%"},
    {"id": "N12", "frac": 0.82,
     "text": "单笔采购金额超过 50 万元的项目须进行三家以上供应商比价，并提交集团采购委员会审批；单笔超过 200 万元的还必须开展公开招标。",
     "question": "单笔采购金额超过多少万元必须进行三家以上供应商比价？", "expected": [["50 万元", "50万元"]], "answer": "超过 50 万元"},
    {"id": "N13", "frac": 0.90,
     "text": "星云科技集团 2026 年度研发投入预算为 2.36 亿元，占预计营业收入的 14.5%，其中人工智能与边缘计算方向投入占比不低于 40%。",
     "question": "2026 年度研发投入预算是多少？", "expected": [["2.36 亿元", "2.36亿元"]], "answer": "2.36 亿元"},
    {"id": "N14", "frac": 0.97,
     "text": "《员工保密协议》约定，核心技术人员离职后的竞业限制期限最长为 24 个月，竞业限制补偿金按离职前 12 个月平均工资的 30% 按月发放。",
     "question": "核心技术人员离职后的竞业限制期限最长多久？", "expected": [["24 个月", "24个月"]], "answer": "最长 24 个月"},
]


class Slots:
    def __init__(self, rnd: random.Random) -> None:
        self.rnd = rnd

    def gen(self) -> dict:
        r = self.rnd
        dept = r.choice(DEPTS)
        dept2 = r.choice(DEPTS)
        dept3 = r.choice(DEPTS)
        year = 2026
        m1 = r.randint(1, 12)
        d1 = r.randint(1, 28)
        m2 = r.randint(1, 12)
        d2 = r.randint(1, 28)
        code = f"XN-{dept[1]}-{year}-{r.randint(1, 9999):04d}"
        return {
            "dept": dept[0], "dept2": dept2[0], "dept3": dept3[0],
            "person": r.choice(SURNAMES) + r.choice(GIVEN),
            "city": r.choice(CITIES), "city2": r.choice(CITIES),
            "date": f"{year} 年 {m1} 月 {d1} 日", "date2": f"{year} 年 {m2} 月 {d2} 日",
            "month": f"{year} 年 {m1} 月",
            "amount": f"{r.uniform(2, 480):.1f} 万元",
            "money": f"¥{r.randint(2000, 950000):,}.00",
            "pct": f"{r.uniform(60, 99.5):.1f}%",
            "kpi": f"{r.uniform(82, 99.9):.2f}%",
            "code": code,
            "product": r.choice(PRODUCTS), "module": r.choice(MODULES),
            "project": r.choice(PROJECTS), "customer": r.choice(CUSTOMERS),
            "supplier": r.choice(SUPPLIERS), "activity": r.choice(ACTIVITIES),
            "status": r.choice(STATUS),
            "substatus": r.choice(["需求调研", "方案设计", "开发联调", "试运行", "验收交付", "推广复制"]),
            "h4": _rand_chars(r, HEX_CHARS, 4), "h8": _rand_chars(r, HEX_CHARS, 8),
            "h16": _rand_chars(r, HEX_CHARS, 16), "h24": _rand_chars(r, HEX_CHARS, 24),
            "mac": ":".join(_rand_chars(r, HEX_CHARS, 2) for _ in range(6)),
            "guid": f"{_rand_chars(r, HEX_CHARS, 8)}-{_rand_chars(r, HEX_CHARS, 4)}-{_rand_chars(r, HEX_CHARS, 4)}-{_rand_chars(r, HEX_CHARS, 4)}-{_rand_chars(r, HEX_CHARS, 12)}",
            "ulid": _rand_chars(r, B32_CHARS, 20),
            "account": f"{r.choice(SURNAMES)}.{r.randint(1001, 9899)}@nebula-tech.com",
            "ip": f"10.{r.randint(0, 255)}.{r.randint(0, 255)}.{r.randint(1, 254)}",
            "clock": f"{r.randint(0, 23):02d}:{r.randint(0, 59):02d}:{r.randint(0, 59):02d}",
            "ts": f"2026-{r.randint(1, 12):02d}-{r.randint(1, 28):02d} {r.randint(0, 23):02d}:{r.randint(0, 59):02d}:{r.randint(0, 59):02d}.{r.randint(0, 999):03d}",
            "temp": f"{r.uniform(18, 58):.1f}", "volt": f"{r.uniform(220, 238):.1f}",
            "uptime": f"{r.randint(100, 9999)}.{r.randint(0, 9)}",
            "num": r.randint(2, 9), "n2": r.randint(6, 48), "n3": r.randint(3, 29),
        }


TITLE_HEADS = [
    "{dept}{aspect}", "{project}项目档案（{city}）", "{year} 年 {month_num} 月{dept}工作纪要",
    "{product}{aspect}", "{customer}交付{aspect}", "{dept}与{dept2}协同{aspect}", "{supplier}合作{aspect}",
    "{city}区域{dept}{aspect}", "{year} 年度{dept}{aspect}", "{product}在{city}的{aspect}",
]


def chapter_title(rnd: random.Random, used: set[str]) -> str:
    while True:
        s = SlotProxy(rnd).gen()
        tpl = rnd.choice(TITLE_HEADS)
        title = tpl.format(**s, year=2026, month_num=rnd.randint(1, 12))
        if title not in used:
            used.add(title)
            return title


class SlotProxy:
    """按模板需求即时生成字段 (章节标题不需要全部字段)."""

    def __init__(self, rnd: random.Random) -> None:
        self.rnd = rnd
        self.dept = rnd.choice(DEPTS)[0]
        self.dept2 = rnd.choice(DEPTS)[0]
        self.product = rnd.choice(PRODUCTS)
        self.project = rnd.choice(PROJECTS)
        self.customer = rnd.choice(CUSTOMERS)
        self.supplier = rnd.choice(SUPPLIERS)
        self.city = rnd.choice(CITIES)

    def gen(self) -> dict:
        return {
            "dept": self.dept, "dept2": self.dept2, "dept3": self.dept2,
            "product": self.product, "project": self.project, "customer": self.customer,
            "supplier": self.supplier, "city": self.city, "aspect": self.rnd.choice(ASPECTS),
        }


def para_xml(text: str, style: str | None = None) -> str:
    text = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    if style:
        return (
            f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>'
            f'<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'
        )
    return f'<w:p><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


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
    new_xml = xml[:body_open] + "".join(body_parts) + xml[sect_idx:]
    items["word/document.xml"] = new_xml.encode("utf-8")
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zout:
        for name, data in items.items():
            zout.writestr(name, data)


def generate(n_chapters: int, out_path: Path, needles_out: Path) -> dict:
    rnd = random.Random(SEED)
    slots = Slots(rnd)
    used_titles: set[str] = set()
    body: list[str] = []

    # 映射 needle -> 章节号 (保证落在不同章节)
    needle_map: dict[int, list[dict]] = {}
    used_chapters: set[int] = set()
    for needle in NEEDLES:
        base = max(2, min(n_chapters - 1, int(round(n_chapters * needle["frac"]))))
        candidates = [base + k for k in (0, 1, -1, 2, -2)] if n_chapters > 8 else [base]
        ch = next((c for c in candidates if 2 <= c <= n_chapters - 1 and c not in used_chapters), base)
        used_chapters.add(ch)
        needle_map.setdefault(ch, []).append(needle)

    title = "星云科技集团 2026 年度公司资料汇编"
    body.append(para_xml(title, "Title"))
    body.append(para_xml(
        "本文档为星云科技集团 2026 年度内部资料汇编，涵盖集团治理、人力资源、财务报销、采购合同、产品技术、研发质量、"
        "信息安全、运维服务、市场营销、项目交付、行政后勤与企业文化等各业务领域的制度规范、流程说明、台账记录与项目档案，"
        "供集团及各区域分支机构员工查阅使用。"
    ))

    clause_no = 1
    for ch_idx in range(1, n_chapters + 1):
        ctitle = chapter_title(rnd, used_titles)
        body.append(para_xml(f"第{int_to_cn(ch_idx)}章 {ctitle}", "Heading1"))
        intro = rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen())
        intro2 = rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen())
        body.append(para_xml(f"本章围绕{ctitle}进行系统说明。{intro}{intro2}"))

        n_sections = rnd.randint(6, 9)
        pending = list(needle_map.get(ch_idx, []))
        for sec_idx in range(1, n_sections + 1):
            stitle = rnd.choice(SECTION_TITLES)
            body.append(para_xml(f"{ch_idx}.{sec_idx} {stitle}", "Heading2"))
            n_paras = rnd.randint(18, 26)
            insert_at = 3 if pending else -1
            for p_idx in range(n_paras):
                if pending and p_idx == insert_at:
                    needle = pending.pop(0)
                    body.append(para_xml(needle["text"]))
                roll = rnd.random()
                if roll < 0.58:
                    n_sent = rnd.randint(2, 3)
                    text = "".join(rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen()) for _ in range(n_sent))
                elif roll < 0.78:
                    clause_no += 1
                    s = slots.gen()
                    s["n3"] = clause_no
                    text = rnd.choice(CLAUSE_TEMPLATES).format(**s)
                    tail = rnd.choice(NARRATIVE_TEMPLATES).format(**slots.gen())
                    text = text + tail
                else:
                    lines = [rnd.choice(LEDGER_TEMPLATES).format(**slots.gen()) for _ in range(rnd.randint(2, 4))]
                    text = "\n".join(lines)
                body.append(para_xml(text))
            for needle in pending:  # 兜底: 章节段落不足时补在节尾
                body.append(para_xml(needle["text"]))
            pending.clear()

    build_docx(body, out_path)

    qa = [{
        "id": n["id"], "question": n["question"], "answer": n["answer"],
        "expected": n["expected"], "needle_text": n["text"],
    } for n in NEEDLES]
    needles_out.write_text(json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"path": str(out_path), "chapters": n_chapters, "sizeBytes": out_path.stat().st_size,
            "sizeMB": round(out_path.stat().st_size / 1024 / 1024, 2), "needles": len(qa)}


def main() -> int:
    here = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser()
    parser.add_argument("--chapters", type=int, default=240)
    parser.add_argument("--out-dir", type=Path, default=here / "test-data")
    parser.add_argument("--name", default="星云科技集团2026年度公司资料汇编_10MB.docx")
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    info = generate(args.chapters, args.out_dir / args.name, args.out_dir / "rag_needles.json")
    info["generateSeconds"] = round(time.time() - t0, 2)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
