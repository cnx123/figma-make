// SSE 流式聊天服务 (移植自原 services/api.ts)
import { API_BASE_URL, SSE_CONFIG } from '@/constants/config';
import type {
  ChatMessage, ConversationRecord, ConversationSummary,
  KnowledgeDocumentsResponse, KnowledgeSelection, KnowledgeUploadJob, ProjectVersion, Skill,
  SkillPayload, SkillSelection, StreamEvent,
} from '@/types';

export async function streamChat(
  messages: ChatMessage[],
  threadId: string,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
  files?: Record<string, string>,
  knowledge?: KnowledgeSelection[],
  skills?: SkillSelection[],
): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      messages,
      threadId,
      ...(files && Object.keys(files).length ? { files } : {}),
      ...(knowledge?.length
        ? {
            knowledgeDocIds: knowledge.map((item) => item.docId),
            knowledgeDocNames: knowledge.map((item) => item.docName),
          }
        : {}),
      ...(skills?.length
        ? {
            skillIds: skills.map((item) => item.skillId),
            skillNames: skills.map((item) => item.skillName),
          }
        : {}),
    }),
    signal,
  });

  if (!response.ok || !response.body) {
    throw new Error(`Chat request failed: ${response.status}`);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const parts = buffer.split(SSE_CONFIG.eventSeparator);
    buffer = parts.pop() ?? '';

    for (const part of parts) {
      const line = part.trim();
      if (!line || line.startsWith(SSE_CONFIG.keepAlivePrefix)) continue;
      if (line.startsWith(SSE_CONFIG.dataPrefix)) {
        const json = line.slice(SSE_CONFIG.dataPrefix.length).trim();
        try {
          onEvent(JSON.parse(json) as StreamEvent);
        } catch {
          // 忽略不完整 JSON
        }
      }
    }
  }
}

export async function fetchTemplateFiles(): Promise<Record<string, { code: string }>> {
  const response = await fetch(`${API_BASE_URL}/api/template/vue3-ts`);
  if (!response.ok) throw new Error(`Template request failed: ${response.status}`);
  return response.json();
}

/** 删除整个项目: 后端清掉项目记忆、LangGraph 线程状态与该项目的上传图片 */
export async function deleteProject(
  projectId: string,
  uploadUrls: string[] = [],
): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/projects/delete`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ projectId, uploadUrls }),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `删除项目失败: ${response.status}`);
  }
}

export interface SaveConversationPayload {
  title?: string;
  projectId?: string;
  projectName?: string;
  currentVersion?: number;
  currentFlow?: string | null;
  messages: ChatMessage[];
  messageThoughts: Record<string, unknown>;
  versions: ProjectVersion[];
  files: Record<string, string> | null;
  selectedSkills?: SkillSelection[];
}

/** 历史对话列表 (按最近更新时间倒序) */
export async function fetchConversations(): Promise<ConversationSummary[]> {
  const response = await fetch(`${API_BASE_URL}/api/conversations`);
  if (!response.ok) throw new Error(`获取历史对话失败: ${response.status}`);
  const data = await response.json();
  return Array.isArray(data.conversations) ? data.conversations : [];
}

/** 单个历史对话完整内容 (消息、思维链、版本、生成文件) */
export async function fetchConversation(id: string): Promise<ConversationRecord> {
  const response = await fetch(`${API_BASE_URL}/api/conversations/${encodeURIComponent(id)}`);
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `加载历史对话失败: ${response.status}`);
  }
  return response.json();
}

/** 保存/更新当前对话快照到后端 */
export async function saveConversation(
  id: string,
  payload: SaveConversationPayload,
): Promise<ConversationSummary | null> {
  const response = await fetch(`${API_BASE_URL}/api/conversations/${encodeURIComponent(id)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error(`保存对话历史失败: ${response.status}`);
  const data = await response.json();
  return data.conversation ?? null;
}

/** 删除后端某条历史对话 */
export async function deleteConversation(id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/conversations/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!response.ok) throw new Error(`删除历史对话失败: ${response.status}`);
}

export async function uploadImage(file: File): Promise<{ url: string }> {
  const formData = new FormData();
  formData.append('file', file);
  const response = await fetch(`${API_BASE_URL}/api/upload/image`, {
    method: 'POST',
    body: formData,
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `上传失败: ${response.status}`);
  }
  return response.json();
}

/** 知识库文档列表 */
export async function fetchKnowledgeDocuments(): Promise<KnowledgeDocumentsResponse> {
  const response = await fetch(`${API_BASE_URL}/api/knowledge/documents`);
  if (!response.ok) throw new Error(`获取知识库列表失败: ${response.status}`);
  const data = await response.json();
  return {
    documents: Array.isArray(data.documents) ? data.documents : [],
    total: data.total ?? 0,
    totalChunks: data.totalChunks ?? 0,
    embeddingModel: data.embeddingModel ?? '',
    chunkSize: data.chunkSize ?? 500,
    chunkOverlap: data.chunkOverlap ?? 80,
  };
}

/** 上传 Word 文档到知识库：后端立即返回后台入库任务，通过 fetchKnowledgeUploadJob 轮询进度 */
export async function uploadKnowledgeDocument(file: File): Promise<KnowledgeUploadJob> {
  const formData = new FormData();
  formData.append('file', file);
  const response = await fetch(`${API_BASE_URL}/api/knowledge/documents`, {
    method: 'POST',
    body: formData,
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `文档入库失败: ${response.status}`);
  }
  const data = await response.json();
  if (!data.job?.jobId) throw new Error('文档入库失败：后端未返回任务信息');
  return data.job as KnowledgeUploadJob;
}

/** 查询单个后台入库任务的进度 */
export async function fetchKnowledgeUploadJob(jobId: string): Promise<KnowledgeUploadJob> {
  const response = await fetch(`${API_BASE_URL}/api/knowledge/jobs/${encodeURIComponent(jobId)}`);
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `查询入库进度失败: ${response.status}`);
  }
  const data = await response.json();
  if (!data.job?.jobId) throw new Error('查询入库进度失败：后端未返回任务信息');
  return data.job as KnowledgeUploadJob;
}

/** 进行中的后台入库任务（刷新页面后恢复进度显示） */
export async function fetchActiveKnowledgeJobs(): Promise<KnowledgeUploadJob[]> {
  const response = await fetch(`${API_BASE_URL}/api/knowledge/jobs?active=true`);
  if (!response.ok) throw new Error(`获取入库任务失败: ${response.status}`);
  const data = await response.json();
  return Array.isArray(data.jobs) ? (data.jobs as KnowledgeUploadJob[]) : [];
}

/** 语音识别结果（本机离线 whisper.cpp） */
export interface SpeechTranscriptionResult {
  text: string;
  language: string;
  durationMs: number;
  elapsedMs?: number;
  engine?: string;
  model?: string;
}

export interface SpeechStatus {
  ready: boolean;
  binReady: boolean;
  modelReady: boolean;
  stage: string;
  progress: number;
  message: string;
  error: string;
  engine?: string;
  model?: string;
}

/** 查询本机离线语音识别引擎与模型状态 */
export async function fetchSpeechStatus(): Promise<SpeechStatus> {
  const response = await fetch(`${API_BASE_URL}/api/speech/status`);
  if (!response.ok) throw new Error(`获取语音识别状态失败: ${response.status}`);
  return response.json();
}

/** 上传 WAV 录音到本机后端，由 whisper.cpp 离线转写（支持自动/中文/英文） */
export async function transcribeSpeech(
  audio: Blob,
  language: 'auto' | 'zh' | 'en' = 'auto',
): Promise<SpeechTranscriptionResult> {
  const formData = new FormData();
  formData.append('file', audio, 'speech.wav');
  formData.append('language', language);
  const response = await fetch(`${API_BASE_URL}/api/speech/transcribe`, {
    method: 'POST',
    body: formData,
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `语音识别失败: ${response.status}`);
  }
  return response.json();
}

/** 删除知识库文档 (同时删除其全部向量片段) */
export async function deleteKnowledgeDocument(id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/knowledge/documents/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `删除文档失败: ${response.status}`);
  }
}

/** 技能列表 (内置 + 自定义) */
export async function fetchSkills(): Promise<Skill[]> {
  const response = await fetch(`${API_BASE_URL}/api/skills`);
  if (!response.ok) throw new Error(`获取技能列表失败: ${response.status}`);
  const data = await response.json();
  return Array.isArray(data.skills) ? data.skills : [];
}

/** 新建自定义技能 (保存常用模板步骤, 之后可一键复用) */
export async function createSkill(payload: SkillPayload): Promise<Skill> {
  const response = await fetch(`${API_BASE_URL}/api/skills`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `新建技能失败: ${response.status}`);
  }
  const data = await response.json();
  if (!data.skill) throw new Error('新建技能失败：后端未返回技能信息');
  return data.skill as Skill;
}

/** 更新自定义技能 (内置技能不可修改) */
export async function updateSkill(id: string, payload: SkillPayload): Promise<Skill> {
  const response = await fetch(`${API_BASE_URL}/api/skills/${encodeURIComponent(id)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `保存技能失败: ${response.status}`);
  }
  const data = await response.json();
  if (!data.skill) throw new Error('保存技能失败：后端未返回技能信息');
  return data.skill as Skill;
}

/** 删除自定义技能 (内置技能不可删除) */
export async function deleteSkill(id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/skills/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail ?? `删除技能失败: ${response.status}`);
  }
}