// 类型定义 (移植自原 frontend/src/types/*)

export type MessageRole = 'user' | 'assistant';

export interface MessageAttachment {
  type: 'image';
  url: string;
  id?: string;
  name?: string;
}

export interface ChatMessage {
  id: string;
  role: MessageRole;
  content: string;
  attachments?: MessageAttachment[];
}

export type ViewMode = 'preview' | 'code';
export type SandpackFiles = Record<string, { code: string }>;

export type TraditionalStepType =
  | 'analysis' | 'capabilities' | 'ui' | 'components' | 'structure'
  | 'types' | 'utils' | 'mockData'
  | 'service' | 'hooks' | 'componentsCode' | 'pagesCode'
  | 'layouts' | 'styles' | 'app' | 'files' | 'requirementCheck' | 'verify';

// MCP 工作流 (设计稿图片 -> 社区 code design MCP 解析 -> DeepSeek 生成)
export type McpStepType = 'designParse' | 'codePlan' | 'codeGen' | 'verify';

// 对话式修改工作流 (已有代码 -> 意图判断 -> 增量修改 -> 运行检查)
export type EditStepType = 'editIntent' | 'editApply' | 'verify' | 'selfCheck';

// 知识库问答工作流 (问题语义扩充 -> 向量化 -> 向量检索 -> TOP3 排序 -> 整合回答)
export type KnowledgeStepType =
  | 'kbExpand' | 'kbVectorize' | 'kbRetrieve' | 'kbRank' | 'kbAnswer';

export type StepType = TraditionalStepType | McpStepType | EditStepType | KnowledgeStepType;
export type Phase =
  | 'planning' | 'foundation' | 'logic' | 'view' | 'assembly'
  | 'mcpPlanning' | 'mcpView' | 'editPlanning' | 'editView' | 'kbFlow';
export type FlowType = 'traditional' | 'mcp' | 'edit' | 'knowledge';

export interface VersionChanges {
  added: string[];
  modified: string[];
  deleted: string[];
}

export interface ProjectVersion {
  versionId: string;
  versionNumber: number;
  threadId: string;
  operation: 'create' | 'edit';
  prompt: string;
  timestamp: number;
  files: Record<string, string> | null;
  fileCount: number;
  changes?: VersionChanges;
}

export interface ThoughtItem {
  key: string;
  title: string;
  status?: 'pending' | 'success' | 'error';
  description?: string;
  type?: 'node' | 'phase' | 'history';
  phase?: string;
  nodeCount?: number;
  completedNodes?: string[];
  expanded?: boolean;
  nodeDetails?: ThoughtItem[];
  historyThoughts?: ThoughtItem[];
  timestamp?: number;
}

export interface StreamEvent {
  type: string;
  [key: string]: unknown;
}

export interface ConversationSummary {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  messageCount: number;
  preview: string;
  projectName?: string;
  hasFiles?: boolean;
}

export interface ConversationRecord {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  projectId: string;
  projectName: string;
  currentVersion: number;
  currentFlow: FlowType | null;
  messages: ChatMessage[];
  messageThoughts: Record<string, ThoughtItem[]>;
  versions: ProjectVersion[];
  files: Record<string, string> | null;
  /** 该对话选中的技能 (打开历史对话时恢复到输入框并继续随消息发送) */
  selectedSkills?: SkillSelection[];
}

export const FIGMA_URL_REGEX =
  /https?:\/\/([\w.-]+\.)?figma\.com\/(file|design|proto|board)\/[\w-]+/i;

export type UserRole = 'admin' | 'user';

/** 登录用户 (由后端账号体系统一管理) */
export interface AuthUser {
  username: string;
  displayName: string;
  role: UserRole;
  enabled?: boolean;
  createdAt?: number;
  updatedAt?: number;
}

/** 知识库文档访问权限: restricted=仅管理员+授权用户, public=所有登录用户 */
export interface KnowledgeAccess {
  mode: 'restricted' | 'public';
  allowedUsers?: string[];
  owner?: string;
  granted?: boolean;
}

export interface KnowledgeDocument {
  id: string;
  name: string;
  size: number;
  charCount: number;
  chunkCount: number;
  chunkSize?: number;
  chunkOverlap?: number;
  embeddingModel?: string;
  vectorDim?: number;
  createdAt: number;
  updatedAt: number;
  /** 上传者用户名 */
  ownerUsername?: string;
  /** 权限配置 (管理员可见完整授权名单; 普通用户仅能看到 mode) */
  access?: KnowledgeAccess;
}

/** 聊天框选中的单个知识库 (可多选, 发给后端走知识库问答工作流) */
export interface KnowledgeSelection {
  docId: string;
  docName: string;
}

/** 技能: 提前封装好的专业流程提示词, 选中后由后端注入各工作流提示词反复复用 */
export interface Skill {
  id: string;
  name: string;
  description: string;
  icon: string;
  prompt: string;
  builtin: boolean;
  createdAt: number;
  updatedAt: number;
}

/** 聊天框选中的单个技能 (可多选, 随消息发给后端) */
export interface SkillSelection {
  skillId: string;
  skillName: string;
}

export interface SkillPayload {
  name: string;
  description: string;
  prompt: string;
  icon?: string;
}

export interface KnowledgeDocumentsResponse {
  documents: KnowledgeDocument[];
  total: number;
  totalChunks: number;
  embeddingModel: string;
  chunkSize: number;
  chunkOverlap: number;
}

/** 知识库后台入库任务状态: 排队 -> 解析 -> 向量化并写入 -> 完成/失败 */
export type KnowledgeJobStatus = 'queued' | 'parsing' | 'embedding' | 'completed' | 'failed';

export interface KnowledgeUploadJob {
  jobId: string;
  documentId?: string | null;
  documentName: string;
  size: number;
  status: KnowledgeJobStatus;
  progress: number;
  message: string;
  embeddedChunks: number;
  storedChunks: number;
  processedChunks: number;
  totalChunks: number;
  etaSeconds?: number | null;
  throughput?: number | null;
  error?: string | null;
  document?: KnowledgeDocument | null;
  /** 相同内容文档已存在知识库时后端会直接复用已有索引, 不会重复入库 */
  duplicate?: boolean;
  queuePosition?: number;
  createdAt: number;
  startedAt?: number | null;
  updatedAt?: number;
  finishedAt?: number | null;
  elapsedMs?: number;
}

export function isFigmaUrl(content: string): boolean {
  return FIGMA_URL_REGEX.test(content);
}