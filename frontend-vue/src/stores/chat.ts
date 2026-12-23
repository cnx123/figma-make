// Chat Store (Pinia 移植自原 zustand chatStore, 逻辑一致)
import { defineStore } from 'pinia';
import { PHASE_INFO, getPhaseNodes } from '@/constants/chat';
import type {
  ChatMessage, FlowType, Phase, ProjectVersion, ThoughtItem, VersionChanges,
} from '@/types';

const PROJECT_ID_KEY = 'figma-make-project-id';

function loadProjectId(): string {
  const saved = localStorage.getItem(PROJECT_ID_KEY);
  if (saved) return saved;
  const id = `project-${Date.now()}`;
  localStorage.setItem(PROJECT_ID_KEY, id);
  return id;
}

export const useChatStore = defineStore('chat', {
  state: () => ({
    currentProjectId: loadProjectId(),
    projectName: '未命名项目',
    currentVersion: 0,
    versions: [] as ProjectVersion[],
    currentFlow: null as FlowType | null,
    messages: [] as ChatMessage[],
    messageThoughts: {} as Record<string, ThoughtItem[]>,
    isLoading: false,
    phaseCompletion: {} as Record<string, { completed: number; total: number }>,
  }),

  actions: {
    setCurrentFlow(flow: FlowType) {
      this.currentFlow = flow;
    },

    createNewProject(name?: string) {
      const id = `project-${Date.now()}`;
      localStorage.setItem(PROJECT_ID_KEY, id);
      this.currentProjectId = id;
      this.projectName = name ?? '未命名项目';
      this.currentVersion = 0;
      this.versions = [];
      this.messages = [];
      this.messageThoughts = {};
      this.phaseCompletion = {};
      this.currentFlow = null;
    },

    resetProject() {
      this.messages = [];
      this.messageThoughts = {};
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

    setMessageContent(messageId: string, content: string) {
      const message = this.messages.find((m) => m.id === messageId);
      if (message) message.content = content;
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