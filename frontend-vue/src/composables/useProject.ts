// 项目级操作: 删除整个项目 (全部代码文件 / 版本记录 / 对话 / 项目记忆)
import { toast } from 'vue-sonner';
import { useChatStore } from '@/stores/chat';
import { useSandpackStore } from '@/stores/sandpack';
import { deleteProject } from '@/services/api';
import { removeConversationFromHistory } from '@/composables/useConversations';

export function useProject() {
  const chatStore = useChatStore();
  const sandpackStore = useSandpackStore();

  /**
   * 删除当前项目的全部内容:
   * - 前端: 生成文件/预览、版本快照、对话记录、思维链、项目名, 并切换到全新的 projectId
   * - 后端: 项目长期记忆、LangGraph 线程状态、上传的设计稿图片
   * @param options.silent 为 true 时不弹 toast (用于发送消息时自动清理旧项目)
   */
  async function deleteCurrentProject(options: { silent?: boolean } = {}): Promise<boolean> {
    if (chatStore.isLoading) {
      if (!options.silent) toast.warning('正在生成中，请等待当前任务结束后再删除项目');
      return false;
    }

    const oldProjectId = chatStore.currentProjectId;
    const uploadUrls = chatStore.messages.flatMap(
      (m) => m.attachments?.map((a) => a.url) ?? [],
    );

    // 先清前端状态: 预览立即回到模板, 旧文件/版本/对话全部消失
    sandpackStore.clearGeneratedFiles();
    sandpackStore.setIsAssembling(false);
    sandpackStore.requestRemount();
    chatStore.createNewProject();

    // 再清后端: 失败不影响前端已清空的项目
    try {
      await deleteProject(oldProjectId, uploadUrls);
    } catch (error) {
      console.warn('清理后端项目数据失败:', error);
    }
    // 同时删掉后端的这条历史对话 (对话 ID 与项目 ID 一致)
    await removeConversationFromHistory(oldProjectId);

    if (!options.silent) toast.success('已删除整个项目');
    return true;
  }

  return { deleteCurrentProject };
}