// 对话历史: 列表查询 / 加载历史对话 / 新建对话 / 保存当前对话快照到后端
import { toast } from 'vue-sonner';
import { useChatStore } from '@/stores/chat';
import { useHistoryStore } from '@/stores/history';
import { useSandpackStore } from '@/stores/sandpack';
import {
  deleteConversation,
  fetchConversation,
  fetchConversations,
  saveConversation,
} from '@/services/api';

/** 当前预览里的代码文件 { 路径: 代码 } (优先取实际预览文件, 其次取最后一个版本的快照) */
function collectGeneratedFiles(): Record<string, string> | null {
  const chatStore = useChatStore();
  const sandpackStore = useSandpackStore();
  const generated = sandpackStore.generatedFiles;
  if (generated && Object.keys(generated).length > 0) {
    return Object.fromEntries(
      Object.entries(generated).map(([path, file]) => [path, file.code]),
    );
  }
  const lastVersion = [...chatStore.versions]
    .reverse()
    .find((v) => v.files && Object.keys(v.files).length > 0);
  return lastVersion?.files ? { ...lastVersion.files } : null;
}

/** 把当前对话完整快照保存到后端 (无消息时不保存) */
export async function saveCurrentConversation(): Promise<void> {
  const chatStore = useChatStore();
  const historyStore = useHistoryStore();
  if (chatStore.messages.length === 0) return;

  const title = chatStore.deriveConversationTitle();
  chatStore.conversationTitle = title;

  // 深拷贝去掉 Vue 响应式代理, 保证 fetch 序列化稳定
  const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));

  const summary = await saveConversation(chatStore.currentProjectId, {
    title,
    projectId: chatStore.currentProjectId,
    projectName: chatStore.projectName,
    currentVersion: chatStore.currentVersion,
    currentFlow: chatStore.currentFlow,
    messages: clone(chatStore.messages),
    messageThoughts: clone(chatStore.messageThoughts),
    versions: clone(chatStore.versions),
    files: collectGeneratedFiles(),
    // 当前对话选中的技能一并存入历史, 重新打开该对话时恢复到输入框
    selectedSkills: clone(chatStore.conversationSkills),
  });
  if (summary) historyStore.upsert(summary);
}

/** 删除后端某条历史对话 (删除项目 / 清空时调用) */
export async function removeConversationFromHistory(id: string): Promise<void> {
  const historyStore = useHistoryStore();
  try {
    await deleteConversation(id);
    historyStore.items = historyStore.items.filter((item) => item.id !== id);
  } catch (error) {
    console.warn('删除后端历史对话失败:', error);
  }
}

export function useConversations() {
  const chatStore = useChatStore();
  const historyStore = useHistoryStore();
  const sandpackStore = useSandpackStore();

  async function refreshHistory() {
    historyStore.loading = true;
    try {
      historyStore.setItems(await fetchConversations());
    } catch (error) {
      console.warn('获取历史对话失败:', error);
      toast.error('获取历史对话失败，请检查后端服务');
    } finally {
      historyStore.loading = false;
    }
  }

  /** 点击「历史对话」按钮: 打开抽屉并刷新列表 */
  async function openHistory() {
    historyStore.openDrawer();
    await refreshHistory();
  }

  function closeHistory() {
    historyStore.closeDrawer();
  }

  /** 点击「新建对话」: 清空当前界面, 生成全新对话 ID, 旧对话保留在后端历史里; 返回是否已新建 */
  function startNewConversation(): boolean {
    if (chatStore.isLoading) {
      toast.warning('正在生成中，请等待当前任务结束后再新建对话');
      return false;
    }
    sandpackStore.clearGeneratedFiles();
    sandpackStore.setIsAssembling(false);
    sandpackStore.requestRemount();
    chatStore.createNewProject();
    historyStore.closeDrawer();
    return true;
  }

  /** 点击历史列表某一项: 拉取完整对话并展示到聊天面板/预览; 返回是否成功载入 */
  async function loadConversation(id: string): Promise<boolean> {
    if (chatStore.isLoading) {
      toast.warning('正在生成中，请等待当前任务结束后再切换对话');
      return false;
    }
    // 点击的就是当前正在展示的对话: 只关抽屉
    if (id === chatStore.currentProjectId && chatStore.messages.length > 0) {
      historyStore.closeDrawer();
      return true;
    }
    historyStore.loadingId = id;
    try {
      const record = await fetchConversation(id);
      chatStore.loadConversation(record);

      const lastVersionFiles = [...(record.versions || [])]
        .reverse()
        .find((v) => v.files && Object.keys(v.files).length > 0)?.files ?? null;
      const files = record.files ?? lastVersionFiles;
      if (files && Object.keys(files).length > 0) {
        sandpackStore.setGeneratedFiles(files);
      } else {
        sandpackStore.clearGeneratedFiles();
      }
      sandpackStore.setIsAssembling(false);
      sandpackStore.requestRemount();
      historyStore.closeDrawer();
      return true;
    } catch (error) {
      console.error('加载历史对话失败:', error);
      toast.error(error instanceof Error ? error.message : '加载历史对话失败');
      return false;
    } finally {
      historyStore.loadingId = null;
    }
  }

  /** 从历史列表删除某条对话: 删后端记录并移除列表; 若删的是当前展示的对话, 则清空界面切到新对话 */
  async function deleteHistoryItem(id: string): Promise<boolean> {
    if (chatStore.isLoading) {
      toast.warning('正在生成中，请等待当前任务结束后再删除历史对话');
      return false;
    }
    if (historyStore.deletingId !== null) return false;
    historyStore.deletingId = id;
    try {
      await deleteConversation(id);
      historyStore.items = historyStore.items.filter((item) => item.id !== id);
      if (id === chatStore.currentProjectId) {
        sandpackStore.clearGeneratedFiles();
        sandpackStore.setIsAssembling(false);
        sandpackStore.requestRemount();
        chatStore.createNewProject();
      }
      toast.success('已删除对话');
      return true;
    } catch (error) {
      console.error('删除历史对话失败:', error);
      toast.error('删除历史对话失败，请稍后重试');
      return false;
    } finally {
      historyStore.deletingId = null;
    }
  }

  return {
    refreshHistory,
    openHistory,
    closeHistory,
    startNewConversation,
    loadConversation,
    deleteHistoryItem,
  };
}