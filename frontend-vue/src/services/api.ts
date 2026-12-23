// SSE 流式聊天服务 (移植自原 services/api.ts)
import { API_BASE_URL, SSE_CONFIG } from '@/constants/config';
import type { ChatMessage, StreamEvent } from '@/types';

export async function streamChat(
  messages: ChatMessage[],
  threadId: string,
  onEvent: (event: StreamEvent) => void,
  signal?: AbortSignal,
  files?: Record<string, string>,
): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/api/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ messages, threadId, ...(files && Object.keys(files).length ? { files } : {}) }),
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