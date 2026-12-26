// useChat 组合式函数 (忠实移植自原 hooks/useChat.ts)
import { storeToRefs } from 'pinia';
import { useChatStore } from '@/stores/chat';
import { useSandpackStore } from '@/stores/sandpack';
import { streamChat } from '@/services/api';
import { uuid } from '@/utils/uuid';
import { useProject } from '@/composables/useProject';
import { saveCurrentConversation } from '@/composables/useConversations';
import { MCP_NEXT_STEP_MAP, EDIT_NEXT_STEP_MAP, KNOWLEDGE_NEXT_STEP_MAP, NEXT_STEP_MAP, STEP_DEFINITIONS, getPhaseByNode, looksLikeNewBuild } from '@/constants/chat';
import type { ChatMessage, KnowledgeSelection, MessageAttachment, SkillSelection } from '@/types';

function getThoughtDetails(
  type: string,
  status: 'pending' | 'success' | 'error',
  data?: unknown,
): { title: string; description: string } {
  const config = STEP_DEFINITIONS[type];
  if (!config) return { title: '处理中', description: 'AI 正在思考...' };
  if (status === 'pending') {
    return { title: config.title, description: config.description.pending };
  }
  const successDesc = config.description.success;
  return {
    title: config.title,
    description: typeof successDesc === 'function' ? successDesc(data) : successDesc,
  };
}

export function useChat() {
  const chatStore = useChatStore();
  const sandpackStore = useSandpackStore();
  const { deleteCurrentProject } = useProject();
  const { messages, isLoading } = storeToRefs(chatStore);

  async function sendMessage(
    content: string,
    attachments?: MessageAttachment[],
    knowledge?: KnowledgeSelection[],
    skills?: SkillSelection[],
  ) {
    if (chatStore.isLoading) return;

    // 选中一个或多个知识库 -> 知识库问答工作流 (问题语义扩充 -> 向量化 -> 混合检索 -> TOP3 -> 整合回答)
    // 该流程只回答问题, 不会修改/删除已有项目代码
    const isKnowledgeFlow = (knowledge?.length ?? 0) > 0;

    // 版本管理: 判断创建还是编辑
    // 「重新创建一个… / 重新走流程」或上传新的设计稿 = 全新项目:
    // 之前项目的全部内容 (代码文件 / 版本记录 / 对话 / 项目记忆 / 上传图片) 全部删除, 从新项目开始
    const wantsNewBuild = looksLikeNewBuild(content);
    const isMcpFlow = !isKnowledgeFlow && (attachments?.length ?? 0) > 0;
    const isEditing = chatStore.messages.some((m) => m.role === 'assistant');
    const startsNewProject = !isKnowledgeFlow && isEditing && (wantsNewBuild || isMcpFlow);
    const operation: 'create' | 'edit' = isEditing && !startsNewProject ? 'edit' : 'create';
    if (startsNewProject) {
      await deleteCurrentProject({ silent: true });
    }
    const newVersion = isKnowledgeFlow ? chatStore.currentVersion : chatStore.incrementVersion();
    const threadId = chatStore.getCurrentThreadId();

    // 1. 添加用户消息
    const userMessage: ChatMessage = {
      id: uuid(),
      role: 'user',
      content,
      attachments,
    };
    const currentHistory = [...chatStore.messages, userMessage];
    chatStore.addMessage(userMessage);

    // 2. 初始化状态
    chatStore.setLoading(true);

    // 归档上一次的思维链
    const lastAssistantMsg = [...chatStore.messages]
      .reverse()
      .find((m) => m.role === 'assistant' && m.id !== userMessage.id);
    if (lastAssistantMsg) chatStore.archiveThoughts(lastAssistantMsg.id);

    // 创建 assistant 消息承载思维链
    const assistantId = uuid();
    chatStore.addMessage({ id: assistantId, role: 'assistant', content: '' });

    // 带图片附件 -> MCP 工作流; 选中知识库 -> 知识库问答; 说要新建/重新创建 -> 从零跑标准流程;
    // 已有代码且是普通描述 -> 对话式修改; 否则走传统全量生成
    const baseFiles = sandpackStore.generatedFiles;
    const isEditFlow = !isKnowledgeFlow
      && !isMcpFlow
      && !wantsNewBuild
      && !!baseFiles
      && Object.keys(baseFiles).length > 0;
    const nextStepMap = isKnowledgeFlow
      ? KNOWLEDGE_NEXT_STEP_MAP
      : isMcpFlow
        ? MCP_NEXT_STEP_MAP
        : isEditFlow
          ? EDIT_NEXT_STEP_MAP
          : NEXT_STEP_MAP;
    // 修改工作流要把当前代码带给后端, 它基于这些文件做增量修改
    const filesPayload = isEditFlow
      ? Object.fromEntries(Object.entries(baseFiles!).map(([path, file]) => [path, file.code]))
      : undefined;

    // 同一节点可能推多次事件 (如 files: assemble + postProcess + verify),
    // 用集合去重, 避免阶段进度被重复计数而提前折叠
    const countedNodes = new Set<string>();

    // 查找本消息里已存在的步骤 (阶段内节点或顶层节点)
    const findThought = (type: string) => {
      const thoughts = chatStore.messageThoughts[assistantId] ?? [];
      for (const thought of thoughts) {
        if (thought.type === 'node' && thought.key === type) return thought;
        const node = thought.nodeDetails?.find((n) => n.key === type);
        if (node) return node;
      }
      return undefined;
    };

    chatStore.setCurrentFlow(isKnowledgeFlow ? 'knowledge' : isMcpFlow ? 'mcp' : isEditFlow ? 'edit' : 'traditional');

    // 初始步骤 pending (选中知识库 -> 知识库问答; 带图片附件 -> MCP 工作流)
    const initialType = isKnowledgeFlow
      ? 'kbExpand'
      : isMcpFlow
        ? 'designParse'
        : isEditFlow
          ? 'editIntent'
          : 'analysis';
    const initialDetails = getThoughtDetails(initialType, 'pending');
    chatStore.addThought(assistantId, {
      key: initialType,
      type: 'node',
      phase: getPhaseByNode(initialType),
      title: initialDetails.title,
      description: initialDetails.description,
      status: 'pending',
    });

    try {
      await streamChat(currentHistory, threadId, (event) => {
        const type = event.type;
        const data = event.data;

        if (type === 'done') {
          // 流正常结束但仍有节点没回传结果 (如节点被跳过/中断): 立即收敛, 避免步骤一直转圈
          chatStore.settlePendingThoughts(assistantId, '流程已结束，未收到该步骤结果');
          return;
        }

        if (type === 'error') {
          const payload = data as { message?: string };
          const rawMessage = payload?.message || '未知错误';
          const message = /402|insufficient balance/i.test(rawMessage)
            ? `DeepSeek 账户余额不足，请充值或更换 API Key 后重试（${rawMessage}）`
            : rawMessage;
          // 报错时把尚未完成的步骤一并收敛为失败, 避免显示「流程已结束，未收到该步骤结果」
          chatStore.settlePendingThoughts(assistantId, message);
          chatStore.addThought(assistantId, {
            key: `error-${Date.now()}`,
            title: '发生错误',
            description: message,
            status: 'error',
          });
          return;
        }

        // reply 事件: 助手在对话里的自然语言回复 (建议 / 修改说明)
        if (type === 'reply') {
          const reply = (data as { text?: string })?.text;
          // 新到达的 AI 回复用流式打字效果逐字展示
          if (reply) chatStore.setMessageContent(assistantId, reply, true);
          return;
        }

        // files 事件: 更新 Sandpack 并保存版本快照
        if (type === 'files') {
          const filesPayload = data as { files?: Record<string, string> };
          if (filesPayload?.files) {
            sandpackStore.setGeneratedFiles(filesPayload.files);
            const saved = chatStore.versions.find((v) => v.versionNumber === newVersion);
            if (saved) {
              // 同一版本多次推 files (组装/后处理/运行检查修复), 覆盖而不是重复插入
              saved.files = filesPayload.files;
              saved.fileCount = Object.keys(filesPayload.files).length;
            } else {
              chatStore.saveVersion({
                versionNumber: newVersion,
                threadId,
                operation,
                prompt: content,
                timestamp: Date.now(),
                files: filesPayload.files,
                fileCount: Object.keys(filesPayload.files).length,
              });
            }
          }
        }

        // analysis / codePlan 事件: 更新项目名称 (原 intent 节点已合并进 analysis, 产品名在 analysis.intent.product.name)
        if (type === 'analysis' || type === 'codePlan') {
          const payload = data as { intent?: { product?: { name?: string } }; product?: { name?: string } };
          const productName = payload?.intent?.product?.name || payload?.product?.name;
          if (productName) {
            chatStore.updateProjectName(productName);
          }
        }

        // 当前步骤完成 (运行检查没通过 -> 标记 error, 其余标记 success)
        const currentStepDetails = getThoughtDetails(type, 'success', data);
        // 运行检查是最后一步: 此时 generatedFiles 已是最新修复后的最终代码。
        // Sandpack 增量更新只在 bundler status=done 时才会 compile, 生成过程中
        // 多次 files 推送 (组装/后处理/运行检查) 容易在编译中或报错态被丢弃,
        // 导致首次生成后预览仍是旧页面/空白, 必须手动点预览刷新。
        // 这里在验证结束统一强制重挂载一次, 用最终文件重新初始化预览, 保证自动显示最新网站。
        if (type === 'verify' || type === 'selfCheck') {
          sandpackStore.requestRemount();
        }
        const stepFailed = (type === 'verify' || type === 'selfCheck' || type === 'requirementCheck')
          && (data as { ok?: boolean })?.ok === false;
        chatStore.updateThought(assistantId, type, {
          status: stepFailed ? 'error' : 'success',
          description: currentStepDetails.description,
        });

        // 阶段聚合进度 (同一阶段节点只计一次)
        const currentPhase = getPhaseByNode(type);
        if (currentPhase && !countedNodes.has(type)) {
          countedNodes.add(type);
          chatStore.updatePhaseProgress(currentPhase);
          const phaseInfo = chatStore.phaseCompletion[currentPhase];
          // 有失败节点时保持展开, 让报错信息可见
          if (phaseInfo && phaseInfo.completed === phaseInfo.total && !stepFailed) {
            chatStore.collapsePhase(assistantId, currentPhase);
          }
        }

        // 只回答/给建议的轮次: 不启动代码修改步骤
        if (type === 'editIntent' && (data as { action?: string })?.action === 'answer') return;

        // 启动下一个步骤
        const nextType = nextStepMap[type];
        if (nextType && nextType !== 'done') {
          // 该步骤已经跑过 (files 会多次推送), 不重置已完成的状态
          if (findThought(nextType)?.status === 'success') return;
          if (nextType === 'app' || ((isMcpFlow || isEditFlow) && nextType === 'files')) {
            sandpackStore.setIsAssembling(true);
          }
          const nextDetails = getThoughtDetails(nextType, 'pending');
          chatStore.addThought(assistantId, {
            key: nextType,
            type: 'node',
            phase: getPhaseByNode(nextType),
            title: nextDetails.title,
            description: nextDetails.description,
            status: 'pending',
          });
        }
      }, undefined, filesPayload, knowledge, skills);
    } catch (error) {
      // 请求中断 (如隧道超时) 时把当前 pending 步骤收敛掉, 防止停留在转圈状态
      chatStore.settlePendingThoughts(assistantId, '请求中断，未收到该步骤结果');
      chatStore.addThought(assistantId, {
        key: `error-${Date.now()}`,
        title: '发生错误',
        description: error instanceof Error ? error.message : '未知错误',
        status: 'error',
      });
    } finally {
      chatStore.settlePendingThoughts(assistantId, '流程已结束，未收到该步骤结果');
      chatStore.setLoading(false);
      sandpackStore.setIsAssembling(false);
      // 本轮对话结束: 把完整对话快照 (消息/思维链/版本/代码) 保存到后端历史
      try {
        await saveCurrentConversation();
      } catch (saveError) {
        console.warn('保存对话历史失败:', saveError);
      }
    }
  }

  return { messages, isLoading, sendMessage };
}