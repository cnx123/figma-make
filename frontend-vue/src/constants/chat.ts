// 思维链阶段/步骤配置 (忠实移植自原 constants/chat.ts, Traditional 流程)
import type { Phase, StepType } from '@/types';

export interface StepContent {
  title: string;
  description: {
    pending: string;
    success: string | ((data: unknown) => string);
  };
}

export const PHASE_INFO: Record<Phase, { title: string; order: number }> = {
  planning: { title: '规划阶段', order: 1 },
  foundation: { title: '基础建设', order: 2 },
  logic: { title: '逻辑构建', order: 3 },
  view: { title: '视图构建', order: 4 },
  assembly: { title: '应用组装', order: 5 },
  mcpPlanning: { title: '设计稿解析', order: 1 },
  mcpView: { title: '代码生成', order: 2 },
  editPlanning: { title: '需求理解', order: 1 },
  editView: { title: '代码修改', order: 2 },
  kbFlow: { title: '知识库问答', order: 1 },
};

export const PHASE_NODES: Partial<Record<Phase, StepType[]>> = {
  planning: ['analysis', 'capabilities', 'ui', 'components', 'structure'],
  foundation: ['types', 'utils', 'mockData'],
  logic: ['service', 'hooks'],
  view: ['componentsCode', 'pagesCode', 'layouts', 'styles'],
  assembly: ['app', 'files', 'requirementCheck', 'verify'],
  mcpPlanning: ['designParse', 'codePlan'],
  mcpView: ['codeGen'],
};

// MCP 工作流的阶段节点 (assembly 含 files + verify)
export const MCP_PHASE_NODES: Partial<Record<Phase, StepType[]>> = {
  mcpPlanning: ['designParse', 'codePlan'],
  mcpView: ['codeGen'],
  assembly: ['files', 'verify'],
};

// 对话式修改工作流的阶段节点
export const EDIT_PHASE_NODES: Partial<Record<Phase, StepType[]>> = {
  editPlanning: ['editIntent'],
  editView: ['editApply'],
  assembly: ['files', 'verify', 'selfCheck'],
};

// 知识库问答工作流的阶段节点
export const KB_PHASE_NODES: Partial<Record<Phase, StepType[]>> = {
  kbFlow: ['kbExpand', 'kbVectorize', 'kbRetrieve', 'kbRank', 'kbAnswer'],
};

export function getPhaseNodes(phase: string, flow?: string): StepType[] {
  if (flow === 'knowledge') return KB_PHASE_NODES[phase as Phase] ?? [];
  if (flow === 'edit') return EDIT_PHASE_NODES[phase as Phase] ?? PHASE_NODES[phase as Phase] ?? [];
  if (flow === 'mcp') return MCP_PHASE_NODES[phase as Phase] ?? PHASE_NODES[phase as Phase] ?? [];
  return PHASE_NODES[phase as Phase] ?? [];
}

export function getPhaseByNode(nodeName: string): Phase | undefined {
  for (const [phase, nodes] of Object.entries(KB_PHASE_NODES)) {
    if ((nodes as string[]).includes(nodeName)) return phase as Phase;
  }
  for (const [phase, nodes] of Object.entries(EDIT_PHASE_NODES)) {
    if ((nodes as string[]).includes(nodeName)) return phase as Phase;
  }
  for (const [phase, nodes] of Object.entries(MCP_PHASE_NODES)) {
    if ((nodes as string[]).includes(nodeName)) return phase as Phase;
  }
  for (const [phase, nodes] of Object.entries(PHASE_NODES)) {
    if ((nodes as string[]).includes(nodeName)) return phase as Phase;
  }
  return undefined;
}

export const NEXT_STEP_MAP: Record<string, string> = {
  analysis: 'capabilities',
  capabilities: 'ui',
  ui: 'components',
  components: 'structure',
  structure: 'types',
  types: 'utils',
  utils: 'mockData',
  mockData: 'service',
  service: 'hooks',
  hooks: 'componentsCode',
  componentsCode: 'pagesCode',
  pagesCode: 'layouts',
  layouts: 'styles',
  styles: 'app',
  app: 'files',
  files: 'requirementCheck',
  requirementCheck: 'verify',
  verify: 'done',
};

// MCP 工作流步骤链
export const MCP_NEXT_STEP_MAP: Record<string, string> = {
  designParse: 'codePlan',
  codePlan: 'codeGen',
  codeGen: 'files',
  files: 'verify',
  verify: 'done',
};

// 对话式修改步骤链 (answer-only 时前端不会启动 editApply)
export const EDIT_NEXT_STEP_MAP: Record<string, string> = {
  editIntent: 'editApply',
  editApply: 'files',
  files: 'verify',
  verify: 'selfCheck',
  selfCheck: 'done',
};

// 知识库问答步骤链
export const KNOWLEDGE_NEXT_STEP_MAP: Record<string, string> = {
  kbExpand: 'kbVectorize',
  kbVectorize: 'kbRetrieve',
  kbRetrieve: 'kbRank',
  kbRank: 'kbAnswer',
  kbAnswer: 'done',
};

// 「要一个新的」类需求: 说明这轮要从零重跑标准流程, 而不是在旧代码上改
const NEW_BUILD_PATTERNS = [
  /重新(创建|生成|做|搭建|构建|设计|实现|来一|出)/,
  /重新(走|跑|执行|开始)(一遍|流程|标准流程)?/,
  /重做|重来/,
  /再来一(个|版|套)/,
  /再生成一(个|版|套)/,
  /换一(个|款|套)(应用|项目|页面|设计|界面|后台)/,
  /(新建|创建|做一个)(一)?(个|款|套)?(新的)?(应用|项目|页面|网站|后台)/,
  /从零(开始|创建|做|生成)/,
  /清空(后)?(重新|再)?(创建|生成|走|做)/,
  /\b(start over|from scratch|create (a )?new|rebuild it)\b/i,
];

export function looksLikeNewBuild(text: string): boolean {
  const value = (text || '').trim();
  if (!value) return false;
  return NEW_BUILD_PATTERNS.some((re) => re.test(value));
}

export const STEP_DEFINITIONS: Record<string, StepContent> = {
  designParse: {
    title: '设计稿解析',
    description: {
      pending: '正在调用 DeepSeek Flash 识图，精准解析设计稿的布局、颜色与文字...',
      success: (data) => {
        const d = data as {
          regionCount?: number;
          textCount?: number;
          image?: { width?: number; height?: number };
          model?: string;
          cards?: number;
          palette?: string[];
          vision?: { enabled?: boolean; model?: string; nav?: string[]; pageTitle?: string; buttons?: string[] };
        };
        const base = `DeepSeek Flash 解析完成：${d?.image?.width || 0}×${d?.image?.height || 0} 画布，${d?.cards || d?.regionCount || 0} 个区域，${d?.textCount || 0} 段文本。`;
        if (!d?.vision?.enabled) return base;
        const bits: string[] = [];
        if (d.vision.pageTitle) bits.push(`标题「${d.vision.pageTitle}」`);
        if (d.vision.nav?.length) bits.push(`菜单 ${d.vision.nav.join('/')}`);
        if (d.vision.buttons?.length) bits.push(`按钮 ${d.vision.buttons.join(' / ')}`);
        return `${base} ${d.vision.model || 'DeepSeek Flash'} 已精准识别布局、颜色与文案${bits.length ? `：${bits.join('，')}` : ''}。`;
      },
    },
  },
  codePlan: {
    title: '代码规划',
    description: {
      pending: 'DeepSeek 正在规划文件结构...',
      success: (data) => `规划完成：${(data as { files?: unknown[] })?.files?.length || 0} 个页面/组件文件。`,
    },
  },
  codeGen: {
    title: '代码生成',
    description: {
      pending: 'DeepSeek 正在按视觉解析结果像素级还原设计稿...',
      success: (data) => `已生成 ${(data as { fileCount?: number })?.fileCount || 0} 个代码文件。`,
    },
  },
  editIntent: {
    title: '需求理解',
    description: {
      pending: '正在结合项目记忆与历史对话理解你的修改需求...',
      success: (data) => {
        const d = data as { action?: string; targets?: string[]; reply?: string };
        if (d?.action === 'answer') return d.reply || '已理解你的问题，给出建议。';
        const files = (d?.targets || []).map((p) => p.split('/').pop()).join('、');
        return files ? `准备修改：${files}` : (d?.reply || '已确定修改方案。');
      },
    },
  },
  editApply: {
    title: '代码修改',
    description: {
      pending: '正在按修改方案更新代码...',
      success: (data) => {
        const d = data as { changed?: number; files?: string[] };
        return `已修改 ${d?.changed || 0} 个文件：${(d?.files || []).map((p) => p.split('/').pop()).join('、') || '无变化'}`;
      },
    },
  },
  analysis: {
    title: '需求分析',
    description: { pending: '正在分析需求、产品意图并拆解验收标准...', success: '需求拆解完成，核心场景与验收标准已确认。' },
  },
  capabilities: {
    title: '能力检查',
    description: { pending: '规划技术能力...', success: '能力规划完成，数据模型已定义。' },
  },
  ui: {
    title: 'UI 设计',
    description: { pending: '设计页面布局...', success: 'UI 架构设计完成，页面结构已确认。' },
  },
  components: {
    title: '组件设计',
    description: { pending: '生成业务组件规范...', success: '组件契约生成完毕。' },
  },
  structure: {
    title: '结构规划',
    description: { pending: '生成项目文件结构...', success: '项目目录结构规划完成。' },
  },
  types: {
    title: '类型生成',
    description: { pending: '生成业务数据类型...', success: '业务数据类型定义完成。' },
  },
  utils: {
    title: '工具函数',
    description: { pending: '生成常用工具函数...', success: '工具函数文件生成完成。' },
  },
  mockData: {
    title: '模拟数据',
    description: { pending: '生成模拟数据文件...', success: '模拟数据文件生成完成。' },
  },
  service: {
    title: '业务逻辑',
    description: { pending: '生成业务逻辑文件...', success: '业务逻辑文件生成完成。' },
  },
  hooks: {
    title: 'Composables 层',
    description: { pending: '生成 Composables 层文件...', success: 'Composables 层文件生成完成。' },
  },
  componentsCode: {
    title: '组件代码',
    description: { pending: '生成 Vue 组件代码...', success: 'Vue 组件代码生成完成。' },
  },
  pagesCode: {
    title: '页面代码',
    description: { pending: '生成页面代码...', success: '页面代码生成完成。' },
  },
  layouts: {
    title: '布局组件',
    description: { pending: '生成 Layout 组件代码...', success: 'Layout 组件代码生成完成。' },
  },
  styles: {
    title: '全局样式',
    description: { pending: '生成全局样式代码...', success: '全局样式代码生成完成。' },
  },
  app: {
    title: '路由入口',
    description: { pending: '生成 router.ts 入口文件...', success: 'router.ts 入口文件生成完成。' },
  },
  files: {
    title: '项目组装',
    description: {
      pending: '组装所有生成的文件...',
      success: (data) => {
        const stats = (data as { stats?: { totalFiles?: number } })?.stats;
        return `项目组装完成，共 ${stats?.totalFiles || 0} 个文件。`;
      },
    },
  },
  requirementCheck: {
    title: '需求验收',
    description: {
      pending: '正在调用 DeepSeek 逐条核对生成结果是否满足原始需求...',
      success: (data) => {
        const d = data as {
          ok?: boolean;
          skipped?: boolean;
          fixedFiles?: string[];
          issues?: { criterionId?: string; requirement?: string }[];
          message?: string;
        };
        if (d?.skipped) return d.message || '需求验收已跳过。';
        if (d?.ok) return d?.message || '需求验收通过，所有验收项均已落地。';
        if (d?.issues?.length) {
          return `需求验收发现 ${d.issues.length} 个缺口：${d.issues.slice(0, 2).map((i) => i.requirement).filter(Boolean).join('；')}`;
        }
        return d?.message || '需求验收未通过。';
      },
    },
  },
  verify: {
    title: '运行检查',
    description: {
      pending: '正在执行 vite build 校验生成代码，报错会自动修复...',
      success: (data) => {
        const d = data as {
          ok?: boolean;
          skipped?: boolean;
          rounds?: number;
          durationMs?: number;
          fixedFiles?: string[];
          errors?: string[];
          message?: string;
          diagnosis?: { category?: string; reason?: string; files?: string[] };
        };
        if (d?.skipped) return d.message || '运行检查已跳过。';
        const reason = d?.diagnosis?.reason ? `诊断：${d.diagnosis.reason}` : '';
        if (d?.ok) {
          const fixed = d.fixedFiles?.length || 0;
          const cost = d.durationMs ? `${(d.durationMs / 1000).toFixed(1)}s` : '';
          const tail = [reason, cost ? `耗时 ${cost}` : ''].filter(Boolean).join('，');
          return fixed
            ? `${d.message || '构建通过'}：自动修复 ${fixed} 个文件${tail ? `，${tail}` : ''}。`
            : `${d.message || '构建通过'}${tail ? `，${tail}` : ''}。`;
        }
        return d?.message || `构建仍有 ${d?.errors?.length || 0} 处报错。`;
      },
    },
  },
  selfCheck: {
    title: '修改自测',
    description: {
      pending: '正在调用 DeepSeek 检查全部文件，核对修改是否真的生效...',
      success: (data) => {
        const d = data as {
          ok?: boolean;
          changed?: string[];
          missingTargets?: string[];
          expectations?: string[];
          matched?: string[];
          missing?: string[];
          message?: string;
        };
        if (d?.message) return d.message;
        const files = (d?.changed || []).map((p) => p.split('/').pop()).join('、');
        return d?.ok ? `改动已生效：${files || '无文件'}` : '自测未通过。';
      },
    },
  },
  kbExpand: {
    title: '问题理解与语义扩充',
    description: {
      pending: '正在结合上下文理解问题，把模糊语义扩充为更明确的检索问题...',
      success: (data) => {
        const d = data as { expanded?: string; keywords?: string[] };
        const expanded = (d?.expanded || '').trim();
        const keywords = (d?.keywords || []).filter(Boolean);
        const base = expanded ? `已优化为更明确的语义：${expanded}` : '已明确问题语义。';
        return keywords.length ? `${base}（关键词：${keywords.join('、')}）` : base;
      },
    },
  },
  kbVectorize: {
    title: '语义向量化',
    description: {
      pending: '正在使用向量模型将优化后的语义转换为向量...',
      success: (data) => {
        const d = data as { model?: string; dimension?: number };
        return `已生成 ${d?.dimension || 0} 维语义向量${d?.model ? `（${d.model}）` : ''}。`;
      },
    },
  },
  kbRetrieve: {
    title: '关键字 + 向量混合检索',
    description: {
      pending: '正在所选知识库中同时进行向量语义检索与关键字检索...',
      success: (data) => {
        const d = data as { hitCount?: number; docName?: string; docNames?: string[]; keywordCount?: number };
        const names = (d?.docNames || []).filter(Boolean);
        const doc = names.length > 0
          ? names.map((name) => `《${name}》`).join('、')
          : d?.docName
            ? `《${d.docName}》`
            : '所选知识库';
        const kw = d?.keywordCount ? `，结合 ${d.keywordCount} 个关键词` : '';
        return `已在${doc}中通过混合检索召回 ${d?.hitCount || 0} 个候选片段${kw}。`;
      },
    },
  },
  kbRank: {
    title: '排序筛选 TOP3',
    description: {
      pending: '正在按相关度排序，筛选 TOP3 最精确的片段...',
      success: (data) => {
        const d = data as {
          topK?: number;
          items?: Array<{ rankScore?: number; score?: number }>;
        };
        const best = d?.items?.[0];
        const bestScore = best?.rankScore ?? best?.score;
        const scoreText = typeof bestScore === 'number' ? `，最高综合分 ${bestScore}` : '';
        return `已选出 TOP${d?.topK || 0} 最相关片段${scoreText}。`;
      },
    },
  },
  kbAnswer: {
    title: '内容整合与最优片段回答',
    description: {
      pending: '正在整合 TOP3 片段，生成最终回答...',
      success: '已整合最相关片段并生成回答。',
    },
  },
};