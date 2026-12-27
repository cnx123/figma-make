// Chat Store (Pinia 移植自原 zustand chatStore, 逻辑一致)
import { defineStore } from 'pinia';
import { PHASE_INFO, getPhaseNodes } from '@/constants/chat';
import type {
  ChatMessage, ConversationRecord, FlowType, Phase, ProjectVersion, SkillSelection, ThoughtItem, VersionChanges,
} from '@/types';

const TITLE_MAX_LENGTH = 30;

/** 每次页面加载 / 新建对话 / 删除项目都生成全新的对话 ID (浏览器刷新 = 新建对话) */
function newConversationId(): string {
  const rand = Math.random().toString(36).slice(2, 8);
  return `conv-${Date.now()}-${rand}`;
}

export const useChatStore = defineStore('chat', {
  state: () => ({
    currentProjectId: newConversationId(),
    projectName: '未命名项目',
    conversationTitle: '新对话',
    currentVersion: 0,
    versions: [] as ProjectVersion[],
    currentFlow: null as FlowType | null,
    messages: [] as ChatMessage[],
    messageThoughts: {} as Record<string, ThoughtItem[]>,
    /** 本轮新到达、需要用流式打字效果展示的 AI 回复消息 id */
    typingMessageIds: [] as string[],
    isLoading: false,
    phaseCompletion: {} as Record<string, { completed: number; total: number }>,
    /**
     * 发送消息时自动新开对话(如选中技能后描述需求创建新项目)标记:
     * 为 true 时 ChatPanel 切换对话后保留已选技能, 让新建的技能项目继续沿用该技能;
     * 手动「新建对话」/ 切换历史对话 / 删除对话时为 false, 正常清空已选。
     */
    keepSelectionOnProjectSwitch: false,
    /** 当前对话持久化的技能选择 (保存历史对话时写入 selectedSkills, 打开历史对话时恢复) */
    conversationSkills: [] as SkillSelection[],
    /** loadConversation 从历史记录恢复出的技能, 由 ChatPanel 在项目切换监听里消费并写回输入框 */
    restoredSkills: null as SkillSelection[] | null,
  }),

  actions: {
    setCurrentFlow(flow: FlowType) {
      this.currentFlow = flow;
    },

    createNewProject(name?: string) {
      // 注意: 不再写 localStorage, 刷新页面就会生成新 ID -> 相当于新建对话
      this.currentProjectId = newConversationId();
      this.projectName = name ?? '未命名项目';
      this.conversationTitle = '新对话';
      this.currentVersion = 0;
      this.versions = [];
      this.messages = [];
      this.messageThoughts = {};
      this.typingMessageIds = [];
      this.phaseCompletion = {};
      this.currentFlow = null;
      this.conversationSkills = [];
      this.restoredSkills = null;
    },

    /** 载入一条历史对话: 恢复消息、思维链、版本记录, 并沿用原对话 ID (继续修改时能命中项目记忆/线程) */
    loadConversation(record: ConversationRecord) {
      const historySkills = Array.isArray(record.selectedSkills)
        ? record.selectedSkills.filter((item) => item && item.skillId)
        : [];
      this.restoredSkills = historySkills.map((item) => ({ ...item }));
      this.conversationSkills = historySkills.map((item) => ({ ...item }));
      this.currentProjectId = record.projectId || record.id;
      this.conversationTitle = record.title || '新对话';
      this.projectName = record.projectName || '未命名项目';
      this.currentVersion = record.currentVersion || 0;
      this.versions = record.versions || [];
      this.messages = record.messages || [];
      this.messageThoughts = record.messageThoughts || {};
      this.typingMessageIds = [];
      this.phaseCompletion = {};
      this.currentFlow = record.currentFlow ?? null;
      // 历史记录里残留的 pending 步骤不能继续转圈 (上次流中断/未收到结果)
      for (const messageId of Object.keys(this.messageThoughts)) {
        this.settlePendingThoughts(messageId, '该步骤未返回结果，已结束');
      }
    },

    /** 流结束/中断/加载历史时, 把仍然处于 pending 的步骤收敛为 error, 避免一直转圈 */
    settlePendingThoughts(messageId: string, note = '流程已结束，未收到该步骤结果') {
      const thoughts = this.messageThoughts[messageId];
      if (!thoughts?.length) return;
      for (const thought of thoughts) {
        if (thought.type === 'phase' && thought.nodeDetails?.length) {
          thought.nodeDetails = thought.nodeDetails.map((node) =>
            node.status === 'pending'
              ? { ...node, status: 'error' as const, description: note }
              : node,
          );
        } else if (thought.status === 'pending') {
          thought.status = 'error';
          thought.description = note;
        }
      }
    },

    /** 用第一条用户消息生成对话标题 */
    deriveConversationTitle(): string {
      const firstUser = this.messages.find((m) => m.role === 'user');
      if (firstUser) {
        const text = (firstUser.content || '').trim().replace(/\s+/g, ' ');
        if (text) {
          return text.length > TITLE_MAX_LENGTH
            ? `${text.slice(0, TITLE_MAX_LENGTH)}…`
            : text;
        }
        if (firstUser.attachments?.length) return '设计稿生成';
      }
      return '新对话';
    },

    resetProject() {
      this.messages = [];
      this.messageThoughts = {};
      this.typingMessageIds = [];
      this.phaseCompletion = {};
      this.currentVersion = 0;
      this.versions = [];
      this.currentFlow = null;
    },

    /** 重跑标准流程前清空旧项目的代码数据 (保留聊天记录与项目记忆) */
    clearCodeData() {
      this.versions = [];
      this.currentVersion = 0;
      this.currentFlow = null;
      this.projectName = '未命名项目';
    },

    updateProjectName(name: string) {
      this.projectName = name;
    },

    saveVersion(version: Omit<ProjectVersion, 'versionId'>) {
      const versionId = `v${version.versionNumber}`;
      const prev = this.versions[this.versions.length - 1];
      let changes: VersionChanges | undefined;
      if (prev?.files && version.files) {
        const prevPaths = new Set(Object.keys(prev.files));
        const newPaths = new Set(Object.keys(version.files));
        changes = {
          added: [...newPaths].filter((p) => !prevPaths.has(p)),
          modified: [...newPaths].filter(
            (p) => prevPaths.has(p) && prev.files![p] !== version.files![p],
          ),
          deleted: [...prevPaths].filter((p) => !newPaths.has(p)),
        };
      }
      this.versions.push({ ...version, versionId, changes });
    },

    incrementVersion(): number {
      this.currentVersion += 1;
      return this.currentVersion;
    },

    getCurrentThreadId(): string {
      return `${this.currentProjectId}-v${this.currentVersion}`;
    },

    addMessage(message: ChatMessage) {
      this.messages.push(message);
    },

    setMessageContent(messageId: string, content: string, animate = false) {
      const message = this.messages.find((m) => m.id === messageId);
      if (!message) return;
      const changed = message.content !== content;
      message.content = content;
      if (animate && content && changed && !this.typingMessageIds.includes(messageId)) {
        this.typingMessageIds.push(messageId);
      }
    },

    finishTyping(messageId: string) {
      this.typingMessageIds = this.typingMessageIds.filter((id) => id !== messageId);
    },

    setLoading(loading: boolean) {
      this.isLoading = loading;
    },

    addThought(messageId: string, thought: ThoughtItem) {
      if (!this.messageThoughts[messageId]) this.messageThoughts[messageId] = [];
      const thoughts = this.messageThoughts[messageId];

      // 节点级 thought 聚合进所属阶段
      if (thought.type === 'node' && thought.phase) {
        const phase = thought.phase as Phase;
        let phaseItem = thoughts.find((t) => t.type === 'phase' && t.phase === phase);
        if (!phaseItem) {
          phaseItem = {
            key: `phase-${phase}-${messageId}`,
            type: 'phase',
            phase,
            title: PHASE_INFO[phase]?.title ?? phase,
            description: `${getPhaseNodes(phase, this.currentFlow ?? undefined).length} 个步骤`,
            nodeCount: 0,
            completedNodes: [],
            expanded: true,
            nodeDetails: [],
          };
          thoughts.push(phaseItem);
        }
        const details = phaseItem.nodeDetails!;
        const idx = details.findIndex((n) => n.key === thought.key);
        if (idx >= 0) details[idx] = { ...details[idx], ...thought };
        else details.push(thought);
        phaseItem.nodeCount = details.length;
        return;
      }

      thoughts.push(thought);
    },

    updateThought(messageId: string, key: string, updates: Partial<ThoughtItem>) {
      const thoughts = this.messageThoughts[messageId];
      if (!thoughts) return;
      const idx = thoughts.findIndex((t) => t.key === key);
      if (idx >= 0) {
        thoughts[idx] = { ...thoughts[idx], ...updates };
        return;
      }
      // 深入阶段内部更新节点
      for (const t of thoughts) {
        if (t.type === 'phase' && t.nodeDetails) {
          const nodeIdx = t.nodeDetails.findIndex((n) => n.key === key);
          if (nodeIdx >= 0) {
            t.nodeDetails[nodeIdx] = { ...t.nodeDetails[nodeIdx], ...updates };
            if (updates.status === 'success') {
              t.completedNodes = [...(t.completedNodes ?? []), key];
            }
            return;
          }
        }
      }
    },

    archiveThoughts(messageId: string) {
      const thoughts = this.messageThoughts[messageId];
      if (!thoughts?.length) return;
      const history: ThoughtItem = {
        key: `history-${messageId}`,
        type: 'history',
        title: '历史生成记录',
        description: `共 ${thoughts.length} 项`,
        expanded: false,
        historyThoughts: thoughts,
        timestamp: Date.now(),
      };
      this.messageThoughts[messageId] = [history];
    },

    updatePhaseProgress(phase: string) {
      const total = getPhaseNodes(phase, this.currentFlow ?? undefined).length || 1;
      const current = this.phaseCompletion[phase]?.completed ?? 0;
      this.phaseCompletion[phase] = { completed: Math.min(current + 1, total), total };
    },

    collapsePhase(messageId: string, phase: string) {
      const thoughts = this.messageThoughts[messageId];
      if (!thoughts) return;
      const idx = thoughts.findIndex((t) => t.type === 'phase' && t.phase === phase);
      if (idx >= 0) thoughts[idx] = { ...thoughts[idx], expanded: false };
    },

    togglePhaseExpansion(phaseKey: string) {
      for (const thoughts of Object.values(this.messageThoughts)) {
        const idx = thoughts.findIndex((t) => t.key === phaseKey);
        if (idx >= 0) thoughts[idx] = { ...thoughts[idx], expanded: !thoughts[idx].expanded };
      }
    },

    toggleHistoryExpansion(historyKey: string) {
      for (const thoughts of Object.values(this.messageThoughts)) {
        const idx = thoughts.findIndex((t) => t.key === historyKey);
        if (idx >= 0) thoughts[idx] = { ...thoughts[idx], expanded: !thoughts[idx].expanded };
      }
    },
  },
});