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
  | 'analysis' | 'intent' | 'capabilities' | 'ui' | 'components'
  | 'structure' | 'dependency' | 'types' | 'utils' | 'mockData'
  | 'service' | 'hooks' | 'componentsCode' | 'pagesCode'
  | 'layouts' | 'styles' | 'app' | 'files' | 'verify';

// MCP 工作流 (设计稿图片 -> 社区 code design MCP 解析 -> DeepSeek 生成)
export type McpStepType = 'designParse' | 'codePlan' | 'codeGen' | 'verify';

// 对话式修改工作流 (已有代码 -> 意图判断 -> 增量修改 -> 运行检查)
export type EditStepType = 'editIntent' | 'editApply' | 'verify' | 'selfCheck';

export type StepType = TraditionalStepType | McpStepType | EditStepType;
export type Phase =
  | 'planning' | 'foundation' | 'logic' | 'view' | 'assembly'
  | 'mcpPlanning' | 'mcpView' | 'editPlanning' | 'editView';
export type FlowType = 'traditional' | 'mcp' | 'edit';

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

export const FIGMA_URL_REGEX =
  /https?:\/\/([\w.-]+\.)?figma\.com\/(file|design|proto|board)\/[\w-]+/i;

export function isFigmaUrl(content: string): boolean {
  return FIGMA_URL_REGEX.test(content);
}