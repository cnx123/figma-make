<script setup lang="ts">
// 聊天面板 (移植自原 ChatPanel.tsx, antd/x Sender 改为原生实现)
import { ref, watch, nextTick, computed, onMounted, onBeforeUnmount } from 'vue';
import { storeToRefs } from 'pinia';
import {
  Plus, X, ArrowUp, Loader2, History, SquarePen, Sparkles, BookOpen, Check, FileText,
  Mic, Square,
} from 'lucide-vue-next';
import { toast } from 'vue-sonner';
import { useChat } from '@/composables/useChat';
import { useChatStore } from '@/stores/chat';
import { useSandpackStore } from '@/stores/sandpack';
import { useAuthStore } from '@/stores/auth';
import {
  fetchKnowledgeDocuments, fetchSkills, fetchSpeechStatus, transcribeSpeech, uploadImage,
} from '@/services/api';
import { useConversations, saveCurrentConversation } from '@/composables/useConversations';
import { useSpeechRecorder } from '@/composables/useSpeechRecorder';
import { uuid } from '@/utils/uuid';
import { resolveSkillIcon } from '@/constants/skills';
import { classifyGenerationIntent } from '@/constants/chat';
import ThoughtChain from '@/components/ThoughtChain.vue';
import VersionCard from '@/components/VersionCard.vue';
import ChatAvatar from '@/components/ChatAvatar.vue';
import StreamingText from '@/components/StreamingText.vue';
import type {
  KnowledgeDocument, KnowledgeSelection, ProjectVersion, Skill, SkillSelection,
} from '@/types';

const { messages, isLoading, sendMessage } = useChat();
const { openHistory, startNewConversation } = useConversations();
const chatStore = useChatStore();
const sandpackStore = useSandpackStore();
const authStore = useAuthStore();
const isAdmin = computed(() => authStore.isAdmin);
const { messageThoughts, versions, projectName, typingMessageIds } = storeToRefs(chatStore);

const scrollRef = ref<HTMLDivElement | null>(null);
const fileInputRef = ref<HTMLInputElement | null>(null);
const textareaRef = ref<HTMLTextAreaElement | null>(null);
const inputValue = ref('');
const isUploading = ref(false);
const previewImage = ref<string | null>(null);
const attachedFiles = ref<Array<{ id: string; url: string; name: string }>>([]);
const isDragOver = ref(false);
// 意图确认弹框: 已有项目时, 识别不清是「修改当前项目」还是「新建项目」→ 先主动询问用户
const pendingIntentConfirm = ref(false);
const intentDialogRef = ref<HTMLDivElement | null>(null);

// 语音输入: 录音后交给后端 DeepSeek ASR 识别（自动识别语种），识别结果写入输入框
const {
  isRecording,
  isPreparing: isSpeechPreparing,
  durationMs: speechDurationMs,
  startRecording,
  stopRecording,
  cancelRecording,
} = useSpeechRecorder();
const isTranscribing = ref(false);
const speechBusy = computed(() => isTranscribing.value || isSpeechPreparing.value);
// 录音波形柱高度 (px)，通过不同的动画时长/延迟形成起伏效果
const VOICE_BARS = [12, 22, 16, 30, 20, 34, 24, 16, 30, 20, 12];

// 聊天框上方: 技能 / 知识库 弹层 + 选中的知识库 (支持多选)
const openPopover = ref<'skills' | 'knowledge' | null>(null);
const toolbarRef = ref<HTMLDivElement | null>(null);
const knowledgePopoverRef = ref<HTMLDivElement | null>(null);
const skillsPopoverRef = ref<HTMLDivElement | null>(null);
const kbDocuments = ref<KnowledgeDocument[]>([]);
const kbLoading = ref(false);
const kbError = ref('');
// selectedKnowledge = 已点击「完成」生效的选择（展示在输入框内并随消息发送）
// draftKnowledge = 弹框里正在勾选、尚未点「完成」的临时选择（不展示在输入框）
const selectedKnowledge = ref<KnowledgeSelection[]>([]);
const draftKnowledge = ref<KnowledgeSelection[]>([]);

// 技能: 提前封装好的专业流程提示词, 单选; 新建/管理入口在左侧栏「技能」面板
const skillList = ref<Skill[]>([]);
const skillsLoading = ref(false);
const skillsError = ref('');
// selectedSkills = 已点击「完成」生效的选择 (展示在输入框内并随消息发送)
// draftSkills = 弹框里正在勾选、尚未点「完成」的临时选择
const selectedSkills = ref<SkillSelection[]>([]);
const draftSkills = ref<SkillSelection[]>([]);

function normalizeSkills(next: SkillSelection[]): SkillSelection[] {
  return Array.isArray(next) ? next.filter((item) => item && item.skillId).map((item) => ({ ...item })) : [];
}

/** 只更新输入框里的已选技能标签 (对话级持久化由发送消息/切换对话时统一写入 conversationSkills) */
function setSelectedSkills(next: SkillSelection[]) {
  selectedSkills.value = normalizeSkills(next);
}

/** 同时更新输入框已选技能与当前对话持久化的 selectedSkills (切换/恢复历史对话时使用) */
function applySelectedSkills(next: SkillSelection[]) {
  const list = normalizeSkills(next);
  selectedSkills.value = list.map((item) => ({ ...item }));
  chatStore.conversationSkills = list.map((item) => ({ ...item }));
}

const assistantMessages = computed(() => messages.value.filter((m) => m.role === 'assistant'));

function versionForMessage(msgId: string): ProjectVersion | undefined {
  const idx = assistantMessages.value.findIndex((m) => m.id === msgId);
  return idx >= 0 ? versions.value[idx] : undefined;
}

// 自动滚动到底部 (打字机逐字输出时每帧最多滚一次, 避免频繁 smooth 滚动卡顿)
let scrollRaf = 0;
function scrollToBottom(behavior: ScrollBehavior = 'smooth') {
  if (typeof requestAnimationFrame === 'undefined') {
    scrollRef.value?.scrollTo({ top: scrollRef.value.scrollHeight, behavior });
    return;
  }
  if (scrollRaf) return;
  scrollRaf = requestAnimationFrame(() => {
    scrollRaf = 0;
    scrollRef.value?.scrollTo({ top: scrollRef.value.scrollHeight, behavior });
  });
}
watch(
  [messages, isLoading, attachedFiles, messageThoughts],
  async () => {
    await nextTick();
    scrollToBottom();
  },
  { deep: true },
);

// 上传: 先显示本地占位图, 上传完成后替换为已解析图, 不弹提示
async function handleFiles(files: File[]) {
  for (const file of files) {
    if (attachedFiles.value.length >= 3) {
      toast.warning('最多只能上传 3 张图片');
      break;
    }
    if (!file.type.startsWith('image/')) {
      toast.warning('只支持图片文件');
      continue;
    }
    const id = uuid();
    const localUrl = URL.createObjectURL(file);
    attachedFiles.value.push({ id, url: localUrl, name: file.name });

    isUploading.value = true;
    try {
      const data = await uploadImage(file);
      const item = attachedFiles.value.find((f) => f.id === id);
      if (item) item.url = data.url;
      URL.revokeObjectURL(localUrl);
    } catch (err) {
      console.error('Upload error:', err);
      attachedFiles.value = attachedFiles.value.filter((f) => f.id !== id);
      URL.revokeObjectURL(localUrl);
      toast.error(err instanceof Error ? err.message : '文件上传失败，请重试');
    } finally {
      isUploading.value = false;
    }
  }
}

async function handleFileSelect(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  input.value = '';
  await handleFiles([file]);
}

function handleDrop(e: DragEvent) {
  isDragOver.value = false;
  const files = Array.from(e.dataTransfer?.files ?? []);
  if (files.length) void handleFiles(files);
}

function removeAttachment(id: string) {
  attachedFiles.value = attachedFiles.value.filter((f) => f.id !== id);
}

function hasExistingProject(): boolean {
  return chatStore.messages.some((m) => m.role === 'assistant')
    || chatStore.versions.length > 0
    || Object.keys(sandpackStore.generatedFiles ?? {}).length > 0;
}

function submitMessage(mode?: 'new' | 'modify') {
  const value = inputValue.value;
  if (!value.trim() && attachedFiles.value.length === 0) return;
  const msgAttachments = attachedFiles.value.map((f) => ({ type: 'image' as const, url: f.url }));
  pendingIntentConfirm.value = false;
  sendMessage(
    value || ' ',
    msgAttachments.length > 0 ? msgAttachments : undefined,
    selectedKnowledge.value.length > 0
      ? selectedKnowledge.value.map((item) => ({ ...item }))
      : undefined,
    selectedSkills.value.length > 0
      ? selectedSkills.value.map((item) => ({ ...item }))
      : undefined,
    mode ? { mode } : undefined,
  );
  attachedFiles.value = [];
  inputValue.value = '';
}

function handleSend() {
  if (pendingIntentConfirm.value) return;
  const value = inputValue.value;
  if (!value.trim() && attachedFiles.value.length === 0) return;
  if (isLoading.value || isRecording.value || isTranscribing.value) return;

  // 已有项目时: 先识别这条消息是修改当前项目还是新建项目;
  // 识别不清(uncertain)就主动弹框询问用户, 不擅自新建对话
  const isKnowledge = selectedKnowledge.value.length > 0;
  if (
    !isKnowledge
    && attachedFiles.value.length === 0
    && hasExistingProject()
    && classifyGenerationIntent(value) === 'uncertain'
  ) {
    closePopover();
    pendingIntentConfirm.value = true;
    return;
  }
  submitMessage();
}

function confirmIntentMode(mode: 'new' | 'modify') {
  if (isLoading.value) return;
  submitMessage(mode);
}

function cancelIntentConfirm() {
  pendingIntentConfirm.value = false;
}

function formatSpeechDuration(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

function speechErrorMessage(error: unknown): string {
  if (error instanceof DOMException) {
    if (error.name === 'NotAllowedError' || error.name === 'SecurityError') {
      return '麦克风权限被拒绝，请在浏览器允许访问麦克风后重试';
    }
    if (error.name === 'NotFoundError' || error.name === 'DevicesNotFoundError') {
      return '未检测到麦克风设备，请检查麦克风连接';
    }
    if (error.name === 'NotReadableError') {
      return '麦克风被其他应用占用，请关闭后重试';
    }
  }
  return error instanceof Error ? error.message : '语音识别失败，请重试';
}

// 语音识别上下文: 已输入内容、最近对话、已选知识库/技能，用于纠正同音字与技术术语
function buildSpeechContext(): string {
  const parts: string[] = [];
  const typed = inputValue.value.trim();
  if (typed) parts.push(`用户输入框已输入：${typed.slice(-200)}`);
  const recent = messages.value
    .filter((m) => typeof m.content === 'string' && m.content.trim())
    .slice(-4)
    .map((m) => `${m.role === 'user' ? '用户' : '助手'}：${String(m.content).replace(/\s+/g, ' ').slice(0, 220)}`);
  if (recent.length > 0) parts.push(`最近对话：\n${recent.join('\n')}`);
  if (selectedKnowledge.value.length > 0) {
    parts.push(`已选知识库：${selectedKnowledge.value.map((k) => k.docName).join('、')}`);
  }
  if (selectedSkills.value.length > 0) {
    parts.push(`已选技能：${selectedSkills.value.map((s) => s.skillName).join('、')}`);
  }
  return parts.join('\n').slice(-1200);
}

async function finishSpeechRecording() {
  if (!isRecording.value || isTranscribing.value) return;
  // 先置为识别中，避免等待尾音期间重复点击触发再次录音
  isTranscribing.value = true;
  try {
    const recorded = await stopRecording();
    const result = await transcribeSpeech(recorded.blob, 'auto', buildSpeechContext());
    const text = (result.text || '').trim();
    if (!text) {
      toast.error('未识别到语音内容，请靠近麦克风后重试');
      return;
    }
    const current = inputValue.value.replace(/\s+$/, '');
    // 中英文之间留空格，中文直接拼接
    const needsSpace = current.length > 0 && /[A-Za-z0-9]$/.test(current) && /^[A-Za-z0-9]/.test(text);
    inputValue.value = current ? `${current}${needsSpace ? ' ' : ''}${text}` : text;
    await nextTick();
    textareaRef.value?.focus();
  } catch (error) {
    toast.error(speechErrorMessage(error));
  } finally {
    isTranscribing.value = false;
  }
}

async function handleSpeechButton() {
  if (speechBusy.value) return;
  if (isRecording.value) {
    await finishSpeechRecording();
    return;
  }
  if (isLoading.value) {
    toast.warning('正在生成回答，请稍后再使用语音输入');
    return;
  }
  closePopover();
  try {
    await startRecording();
  } catch (error) {
    toast.error(speechErrorMessage(error));
  }
}

async function cancelSpeechRecording() {
  if (isSpeechPreparing.value) return;
  await cancelRecording();
}

function handleNewConversation() {
  if (isRecording.value) void cancelSpeechRecording();
  if (isTranscribing.value) return;
  if (startNewConversation()) {
    selectedKnowledge.value = [];
    setSelectedSkills([]);
    closePopover();
  }
}

// 技能 / 知识库两个弹框互相切换时, 必须彻底清掉上一个弹框的残留内容(列表、加载态、错误、临时勾选);
// 只清弹框内部状态, 输入框里的「已选标签」不清除
let kbRequestSeq = 0;
let skillsRequestSeq = 0;

function resetKnowledgePopoverState() {
  // 序号递增让仍在途的旧请求结果作废, 避免晚到的响应把旧文档写回弹框
  kbRequestSeq += 1;
  kbDocuments.value = [];
  kbLoading.value = false;
  kbError.value = '';
  draftKnowledge.value = [];
}

function resetSkillsPopoverState() {
  skillsRequestSeq += 1;
  skillList.value = [];
  skillsLoading.value = false;
  skillsError.value = '';
  draftSkills.value = [];
}

async function loadKbDocuments() {
  const seq = ++kbRequestSeq;
  kbLoading.value = true;
  kbError.value = '';
  try {
    const data = await fetchKnowledgeDocuments();
    if (seq !== kbRequestSeq) return;
    kbDocuments.value = data.documents;
    // 已选中的文档被删除了 -> 只移除失效的选中项, 保留仍然存在的
    const validIds = new Set(data.documents.map((d) => d.id));
    selectedKnowledge.value = selectedKnowledge.value.filter((item) => validIds.has(item.docId));
    draftKnowledge.value = draftKnowledge.value.filter((item) => validIds.has(item.docId));
  } catch (error) {
    if (seq !== kbRequestSeq) return;
    kbError.value = error instanceof Error ? error.message : '获取知识库列表失败';
  } finally {
    if (seq === kbRequestSeq) kbLoading.value = false;
  }
}

function closePopover() {
  openPopover.value = null;
  resetKnowledgePopoverState();
  resetSkillsPopoverState();
}

async function loadSkills() {
  const seq = ++skillsRequestSeq;
  skillsLoading.value = true;
  skillsError.value = '';
  try {
    const list = await fetchSkills();
    if (seq !== skillsRequestSeq) return;
    skillList.value = list;
    // 已选中的技能被删除了 -> 只移除失效的选中项, 保留仍然存在的
    const validIds = new Set(list.map((s) => s.id));
    setSelectedSkills(selectedSkills.value.filter((item) => validIds.has(item.skillId)));
    draftSkills.value = draftSkills.value.filter((item) => validIds.has(item.skillId));
  } catch (error) {
    if (seq !== skillsRequestSeq) return;
    skillsError.value = error instanceof Error ? error.message : '获取技能列表失败';
  } finally {
    if (seq === skillsRequestSeq) skillsLoading.value = false;
  }
}

async function toggleSkillsPopover() {
  if (openPopover.value === 'skills') {
    closePopover();
    return;
  }
  // 切换弹框: 先清空知识库弹框残留内容, 再打开技能弹框
  resetKnowledgePopoverState();
  resetSkillsPopoverState();
  openPopover.value = 'skills';
  // 打开弹框时用「已生效的选择」初始化草稿，未点完成前不改动输入框展示
  draftSkills.value = selectedSkills.value.map((item) => ({ ...item }));
  await loadSkills();
}

async function toggleKnowledgePopover() {
  if (openPopover.value === 'knowledge') {
    closePopover();
    return;
  }
  // 切换弹框: 先清空技能弹框残留内容, 再打开知识库弹框
  resetSkillsPopoverState();
  resetKnowledgePopoverState();
  openPopover.value = 'knowledge';
  // 打开弹框时用「已生效的选择」初始化草稿，未点完成前不改动输入框展示
  draftKnowledge.value = selectedKnowledge.value.map((item) => ({ ...item }));
  await loadKbDocuments();
}

function isDraftSkillSelected(skillId: string): boolean {
  return draftSkills.value.some((item) => item.skillId === skillId);
}

function toggleSkill(skill: Skill) {
  // 技能只能单选: 再次点击已选中的技能取消选择, 否则替换为当前点击的技能
  if (isDraftSkillSelected(skill.id)) {
    draftSkills.value = [];
  } else {
    draftSkills.value = [{ skillId: skill.id, skillName: skill.name }];
  }
}

function handleSkillsDone() {
  // 点击「完成」才把弹框里的选择提交到输入框 (随下一条消息发送时写入当前对话的历史记录)
  setSelectedSkills(draftSkills.value);
  // 技能 / 知识库二选一: 确认技能后清掉已选知识库, 保证两个按钮不会同时高亮
  if (selectedSkills.value.length > 0) {
    selectedKnowledge.value = [];
  }
  closePopover();
  void nextTick(() => textareaRef.value?.focus());
}

function removeSkill(skillId: string) {
  setSelectedSkills(selectedSkills.value.filter((item) => item.skillId !== skillId));
  draftSkills.value = draftSkills.value.filter((item) => item.skillId !== skillId);
}

function isDraftKnowledgeSelected(docId: string): boolean {
  return draftKnowledge.value.some((item) => item.docId === docId);
}

const allKnowledgeSelected = computed(
  () =>
    kbDocuments.value.length > 0 &&
    kbDocuments.value.every((doc) => draftKnowledge.value.some((item) => item.docId === doc.id)),
);

function toggleAllKnowledge() {
  if (allKnowledgeSelected.value) {
    draftKnowledge.value = [];
    return;
  }
  draftKnowledge.value = kbDocuments.value.map((doc) => ({ docId: doc.id, docName: doc.name }));
}

function toggleKnowledge(doc: KnowledgeDocument) {
  const index = draftKnowledge.value.findIndex((item) => item.docId === doc.id);
  if (index >= 0) {
    draftKnowledge.value.splice(index, 1);
  } else {
    draftKnowledge.value.push({ docId: doc.id, docName: doc.name });
  }
}

function handleKnowledgeDone() {
  // 点击「完成」才把弹框里的选择提交到输入框
  selectedKnowledge.value = draftKnowledge.value.map((item) => ({ ...item }));
  // 技能 / 知识库二选一: 确认知识库后清掉已选技能, 保证两个按钮不会同时高亮
  if (selectedKnowledge.value.length > 0) {
    setSelectedSkills([]);
  }
  closePopover();
  void nextTick(() => textareaRef.value?.focus());
}

function removeKnowledge(docId: string) {
  selectedKnowledge.value = selectedKnowledge.value.filter((item) => item.docId !== docId);
  draftKnowledge.value = draftKnowledge.value.filter((item) => item.docId !== docId);
}

function clearKnowledge() {
  draftKnowledge.value = [];
}

function handleClickOutsideToolbar(event: MouseEvent) {
  const target = event.target as Node;
  // 技能新建/编辑弹窗挂在 body 上, 在弹窗内操作时不关闭技能选择弹框
  if (document.querySelector('[data-skill-modal]')) return;
  if (
    toolbarRef.value?.contains(target) ||
    knowledgePopoverRef.value?.contains(target) ||
    skillsPopoverRef.value?.contains(target) ||
    intentDialogRef.value?.contains(target)
  ) {
    return;
  }
  pendingIntentConfirm.value = false;
  closePopover();
}

onMounted(() => {
  document.addEventListener('mousedown', handleClickOutsideToolbar);
  // 页面加载时顺带检查本机语音识别资源（缺失时后端会自动在后台下载）
  void fetchSpeechStatus().catch(() => undefined);
});
onBeforeUnmount(() => {
  document.removeEventListener('mousedown', handleClickOutsideToolbar);
  if (scrollRaf && typeof cancelAnimationFrame !== 'undefined') cancelAnimationFrame(scrollRaf);
  void cancelRecording();
});

// 最长录音 60 秒，到时自动停止并识别
watch(speechDurationMs, (ms) => {
  if (isRecording.value && ms >= 60_000) {
    void finishSpeechRecording();
  }
});

// 新建 / 切换 / 删除历史对话后, 清空当前选中的知识库与技能
// 例外 1: 发送消息时自动新开的「技能项目」(keepSelectionOnProjectSwitch=true) 保留已选技能, 新项目继续沿用该技能
// 例外 2: 从历史对话打开时 (restoredSkills 非空) 恢复该对话当时保存的技能
watch(
  () => chatStore.currentProjectId,
  () => {
    pendingIntentConfirm.value = false;
    closePopover();
    selectedKnowledge.value = [];
    const keepSkills = chatStore.keepSelectionOnProjectSwitch;
    chatStore.keepSelectionOnProjectSwitch = false;
    const restoredSkills = chatStore.restoredSkills;
    chatStore.restoredSkills = null;
    if (keepSkills) {
      applySelectedSkills(selectedSkills.value);
      return;
    }
    applySelectedSkills(restoredSkills ?? []);
  },
);

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    handleSend();
  }
}

function handleRollback(version: ProjectVersion) {
  if (version.files) {
    sandpackStore.setGeneratedFiles(version.files);
    toast.success(`已回滚到 Version ${version.versionNumber}`);
    // 回滚后的代码状态也同步进历史快照
    void saveCurrentConversation().catch((error) => console.warn('保存对话历史失败:', error));
  }
}
</script>

<template>
  <div
    class="relative flex h-full flex-col"
    @dragover.prevent="isDragOver = true"
    @dragleave.prevent="isDragOver = false"
    @drop.prevent="handleDrop"
  >
    <!-- 拖拽上传遮罩 -->
    <div
      v-if="isDragOver"
      class="pointer-events-none absolute inset-0 z-50 flex items-center justify-center border-2 border-dashed border-blue-400 bg-blue-50/80"
    >
      <div class="text-sm font-medium text-blue-600">松开鼠标上传设计稿图片</div>
    </div>
    <!-- 全屏图片预览 -->
    <div
      v-if="previewImage"
      class="fixed inset-0 z-[9999] flex items-center justify-center bg-black/80 p-8 backdrop-blur-sm"
      @click="previewImage = null"
    >
      <div class="relative max-h-full max-w-full" @click.stop>
        <button @click="previewImage = null" class="absolute -top-12 right-0 p-2 text-white/70 transition-colors hover:text-white">
          <X :size="24" />
        </button>
        <img :src="previewImage" alt="Preview" class="max-h-[90vh] max-w-[90vw] rounded-lg object-contain shadow-2xl" />
      </div>
    </div>

    <input type="file" ref="fileInputRef" hidden accept="image/*" @change="handleFileSelect" />

    <!-- 消息列表 -->
    <div ref="scrollRef" class="flex-1 overflow-y-auto px-4 py-3">
      <div v-for="msg in messages" :key="msg.id" class="mb-4">
        <!-- 气泡 (带头像: 用户右侧, AI 左侧) -->
        <div
          v-if="msg.content || msg.attachments?.length"
          :class="['flex items-start gap-2', msg.role === 'user' ? 'flex-row-reverse' : 'flex-row']"
        >
          <ChatAvatar :role="msg.role === 'user' ? 'user' : 'assistant'" class="mt-0.5" />
          <div
            :class="[
              'max-w-[80%] rounded-2xl px-4 py-2.5 text-sm',
              msg.role === 'user' ? 'bg-blue-600 text-white' : 'bg-gray-100 text-gray-800',
            ]"
          >
            <div class="flex flex-col gap-2">
              <div
                v-for="att in msg.attachments"
                :key="att.url"
                class="max-w-[300px] cursor-zoom-in overflow-hidden rounded-lg border border-gray-200 transition-opacity hover:opacity-95"
                @click="previewImage = att.url"
              >
                <img :src="att.url" alt="attachment" class="h-auto w-full" />
              </div>
              <StreamingText
                v-if="msg.role === 'assistant'"
                :content="msg.content || ''"
                :animate="typingMessageIds.includes(msg.id)"
                @tick="scrollToBottom('auto')"
                @done="chatStore.finishTyping(msg.id)"
              />
              <div v-else class="whitespace-pre-wrap">{{ msg.content }}</div>
            </div>
          </div>
        </div>

        <!-- 思维链 (AI 还在思考时先露出头像) -->
        <div
          v-if="msg.role === 'assistant' && messageThoughts[msg.id]?.length"
          :class="['mt-2 flex justify-start gap-2', msg.content || msg.attachments?.length ? 'pl-12' : 'pl-0']"
        >
          <ChatAvatar v-if="!msg.content && !msg.attachments?.length" role="assistant" />
          <ThoughtChain :thoughts="messageThoughts[msg.id]" />
        </div>

        <!-- 版本卡片 -->
        <div v-if="msg.role === 'assistant' && versionForMessage(msg.id)" class="mt-2 w-full pl-12 pr-2">
          <VersionCard
            :version="versionForMessage(msg.id)!"
            :project-name="projectName"
            @rollback="handleRollback(versionForMessage(msg.id)!)"
          />
        </div>
      </div>
    </div>

    <!-- 输入区 (relative: 技能/知识库弹框以此为定位基准, 与输入框同宽悬浮在上方) -->
    <div class="relative shrink-0 p-2">
      <!-- 技能悬浮弹框: 与知识库弹框效果一致, 宽度与输入框一致, 悬浮在输入区域上方；不使用离场过渡, 切换时旧弹框立即移除不残留 -->
      <div
        v-if="openPopover === 'skills'"
        ref="skillsPopoverRef"
        data-testid="skills-popover"
        class="absolute bottom-full left-2 right-2 z-40 mb-2 overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-2xl"
      >
        <div class="flex items-center border-b border-gray-100 px-3 py-2.5">
            <span class="flex items-center gap-1.5 text-xs font-semibold text-gray-900">
              <Sparkles :size="14" class="text-indigo-600" />
              选择技能
            </span>
          </div>
          <div
            v-if="skillsLoading && skillList.length === 0"
            class="flex items-center justify-center gap-2 px-3 py-8 text-xs text-gray-400"
          >
            <Loader2 :size="13" class="animate-spin" /> 正在加载...
          </div>
          <div v-else-if="skillsError" class="px-3 py-4 text-center text-xs text-red-500">
            {{ skillsError }}
            <button type="button" class="ml-1 text-indigo-600 hover:underline" @click="loadSkills">
              重试
            </button>
          </div>
          <div
            v-else-if="skillList.length === 0"
            class="px-3 py-6 text-center text-xs leading-relaxed text-gray-400"
          >
            暂无可用技能<br />
            可在左侧栏「技能」中新建自定义技能
          </div>
          <div v-else class="max-h-64 overflow-y-auto p-1.5">
            <button
              v-for="skill in skillList"
              :key="skill.id"
              type="button"
              data-testid="skill-option"
              :aria-pressed="isDraftSkillSelected(skill.id)"
              :class="[
                'flex w-full items-start gap-2 rounded-xl px-2.5 py-2 text-left text-xs transition-colors',
                isDraftSkillSelected(skill.id)
                  ? 'bg-indigo-50 text-indigo-700'
                  : 'text-gray-700 hover:bg-gray-50',
              ]"
              @click="toggleSkill(skill)"
            >
              <span
                :class="[
                  'mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-lg',
                  isDraftSkillSelected(skill.id)
                    ? 'bg-indigo-100 text-indigo-600'
                    : 'bg-gray-100 text-gray-500',
                ]"
              >
                <component :is="resolveSkillIcon(skill.icon)" :size="14" />
              </span>
              <span class="min-w-0 flex-1">
                <span class="flex items-center gap-1.5">
                  <span class="truncate font-medium">{{ skill.name }}</span>
                  <span class="shrink-0 rounded bg-gray-100 px-1 py-px text-[10px] font-normal text-gray-500">
                    {{ skill.builtin ? '内置' : '自定义' }}
                  </span>
                </span>
                <span class="mt-0.5 block truncate text-[11px] font-normal text-gray-400">
                  {{ skill.description || '暂无描述' }}
                </span>
              </span>
              <span
                :class="[
                  'mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors',
                  isDraftSkillSelected(skill.id)
                    ? 'border-indigo-600 bg-indigo-600 text-white'
                    : 'border-gray-300 bg-white text-transparent',
                ]"
              >
                <Check v-if="isDraftSkillSelected(skill.id)" :size="11" :stroke-width="3" />
              </span>
            </button>
          </div>
          <div
            v-if="skillList.length > 0"
            class="flex items-center justify-end border-t border-gray-100 px-3 py-2"
          >
            <button
              type="button"
              data-testid="skills-popover-done"
              class="rounded-md bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white transition-colors hover:bg-indigo-700"
              @click="handleSkillsDone"
            >
              确定
            </button>
          </div>
        </div>

      <!-- 知识库悬浮弹框: 宽度与对话框一致, 悬浮在输入区域上方 (类似豆包工作台的技能悬浮弹窗)；不使用离场过渡, 切换时旧弹框立即移除不残留 -->
      <div
        v-if="openPopover === 'knowledge'"
        ref="knowledgePopoverRef"
        data-testid="knowledge-popover"
        class="absolute bottom-full left-2 right-2 z-40 mb-2 overflow-hidden rounded-2xl border border-gray-200 bg-white shadow-2xl"
      >
          <div class="flex items-center border-b border-gray-100 px-3 py-2.5">
            <span class="flex items-center gap-1.5 text-xs font-semibold text-gray-900">
              <BookOpen :size="14" class="text-indigo-600" />
              选择知识库
            </span>
          </div>
          <div
            v-if="kbLoading && kbDocuments.length === 0"
            class="flex items-center justify-center gap-2 px-3 py-8 text-xs text-gray-400"
          >
            <Loader2 :size="13" class="animate-spin" /> 正在加载...
          </div>
          <div v-else-if="kbError" class="px-3 py-4 text-center text-xs text-red-500">
            {{ kbError }}
            <button type="button" class="ml-1 text-indigo-600 hover:underline" @click="loadKbDocuments">
              重试
            </button>
          </div>
          <div
            v-else-if="kbDocuments.length === 0"
            class="px-3 py-6 text-center text-xs leading-relaxed text-gray-400"
          >
            <template v-if="isAdmin">
              暂无知识库<br />
              请先在左侧边栏「知识库」中上传 Word 文档
            </template>
            <template v-else>
              暂无可访问的知识库<br />
              如需检索知识库内容，请联系管理员开通权限
            </template>
          </div>
          <div v-else class="max-h-64 overflow-y-auto p-1.5">
            <button
              v-for="doc in kbDocuments"
              :key="doc.id"
              type="button"
              data-testid="knowledge-option"
              :aria-pressed="isDraftKnowledgeSelected(doc.id)"
              :class="[
                'flex w-full items-center gap-2 rounded-xl px-2.5 py-2.5 text-left text-xs transition-colors',
                isDraftKnowledgeSelected(doc.id)
                  ? 'bg-indigo-50 font-medium text-indigo-600'
                  : 'text-gray-700 hover:bg-gray-50',
              ]"
              @click="toggleKnowledge(doc)"
            >
              <FileText
                :size="14"
                class="shrink-0"
                :class="isDraftKnowledgeSelected(doc.id) ? 'text-indigo-600' : 'text-gray-400'"
              />
              <span class="min-w-0 flex-1 truncate">{{ doc.name }}</span>
              <span
                :class="[
                  'flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors',
                  isDraftKnowledgeSelected(doc.id)
                    ? 'border-indigo-600 bg-indigo-600 text-white'
                    : 'border-gray-300 bg-white text-transparent',
                ]"
              >
                <Check v-if="isDraftKnowledgeSelected(doc.id)" :size="11" :stroke-width="3" />
              </span>
            </button>
          </div>
          <div
            v-if="kbDocuments.length > 0"
            class="flex items-center justify-between border-t border-gray-100 px-3 py-2"
          >
            <div class="flex items-center gap-2">
              <button
                type="button"
                data-testid="knowledge-select-all"
                :aria-pressed="allKnowledgeSelected"
                class="flex items-center gap-1.5 rounded-md px-2 py-1 text-[11px] font-medium text-gray-600 transition-colors hover:bg-gray-50 hover:text-gray-900"
                @click="toggleAllKnowledge"
              >
                <span
                  :class="[
                    'flex h-3.5 w-3.5 items-center justify-center rounded border transition-colors',
                    allKnowledgeSelected
                      ? 'border-indigo-600 bg-indigo-600 text-white'
                      : 'border-gray-300 bg-white text-transparent',
                  ]"
                >
                  <Check v-if="allKnowledgeSelected" :size="10" :stroke-width="3" />
                  <span v-else class="h-1.5 w-1.5 rounded-[1px] bg-gray-300" />
                </span>
                全选
              </button>
              <button
                type="button"
                class="rounded-md px-2 py-1 text-[11px] font-medium text-gray-500 transition-colors hover:bg-gray-50 hover:text-gray-700 disabled:cursor-not-allowed disabled:opacity-40"
                :disabled="draftKnowledge.length === 0"
                @click="clearKnowledge"
              >
                清空已选
              </button>
            </div>
            <button
              type="button"
              data-testid="knowledge-popover-done"
              class="rounded-md bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white transition-colors hover:bg-indigo-700"
              @click="handleKnowledgeDone"
            >
              确定
            </button>
          </div>
        </div>

      <!-- 意图确认弹框: 已有项目时识别不清是「修改当前项目」还是「新建项目」→ 主动询问用户 -->
      <div
        v-if="pendingIntentConfirm"
        ref="intentDialogRef"
        data-testid="intent-confirm-dialog"
        class="absolute bottom-full left-2 right-2 z-40 mb-2 overflow-hidden rounded-2xl border border-gray-200 bg-white p-4 shadow-2xl"
      >
        <div class="flex items-start gap-2.5">
          <span class="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-indigo-50 text-indigo-600">
            <Sparkles :size="15" />
          </span>
          <div class="min-w-0 flex-1">
            <p class="text-sm font-semibold text-gray-900">要修改当前项目，还是新建一个项目？</p>
            <p class="mt-1 text-xs leading-relaxed text-gray-500">
              当前对话里已经有生成好的页面，没太确定这条需求是要在现有页面上修改，还是重新创建一个新项目。
            </p>
            <div class="mt-3 flex items-center justify-end gap-2">
              <button
                type="button"
                data-testid="intent-confirm-cancel"
                class="rounded-md px-2.5 py-1.5 text-xs font-medium text-gray-500 transition-colors hover:bg-gray-50 hover:text-gray-700"
                @click="cancelIntentConfirm"
              >
                取消
              </button>
              <button
                type="button"
                data-testid="intent-confirm-new"
                class="rounded-md border border-gray-200 bg-white px-2.5 py-1.5 text-xs font-medium text-gray-700 transition-colors hover:bg-gray-50"
                @click="confirmIntentMode('new')"
              >
                新建项目
              </button>
              <button
                type="button"
                data-testid="intent-confirm-modify"
                class="rounded-md bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-indigo-700"
                @click="confirmIntentMode('modify')"
              >
                修改当前项目
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- 语音输入悬浮窗 (类似豆包桌面端): 点击麦克风自动弹出，带动画；左 × 取消，右 ↑ 说完了转文字 -->
      <Transition
        enter-active-class="transition-all duration-200 ease-out"
        enter-from-class="translate-y-4 scale-95 opacity-0"
      >
        <div
          v-if="isRecording || isSpeechPreparing"
          data-testid="speech-overlay"
          role="dialog"
          aria-live="polite"
          aria-label="语音输入"
          class="speech-overlay absolute bottom-full left-2 right-2 z-50 mb-2 overflow-hidden rounded-[26px] border border-white/80 bg-white/95 p-4 shadow-[0_22px_60px_-18px_rgba(37,99,235,0.45)] backdrop-blur-xl"
        >
          <!-- 柔和动态背景光斑 -->
          <div class="speech-blob pointer-events-none absolute -left-12 -top-16 h-36 w-36 rounded-full bg-rose-300/35 blur-3xl" />
          <div class="speech-blob-alt pointer-events-none absolute -right-12 -top-16 h-40 w-40 rounded-full bg-blue-400/35 blur-3xl" />
          <div class="pointer-events-none absolute inset-x-8 -bottom-16 h-24 rounded-full bg-indigo-300/25 blur-2xl" />

          <div class="relative">
            <!-- 顶部状态 + 计时 -->
            <div class="mb-3 flex items-center justify-center gap-2">
              <template v-if="isRecording">
                <span class="relative flex h-2 w-2 shrink-0">
                  <span class="absolute inline-flex h-full w-full animate-ping rounded-full bg-red-400 opacity-75" />
                  <span class="relative inline-flex h-2 w-2 rounded-full bg-red-500" />
                </span>
                <span class="text-sm font-medium text-gray-800">正在聆听，请说话</span>
                <span
                  data-testid="speech-duration"
                  class="rounded-full bg-gray-100 px-2 py-0.5 font-mono text-[11px] tabular-nums text-gray-600"
                >
                  {{ formatSpeechDuration(speechDurationMs) }}
                </span>
              </template>
              <template v-else>
                <Loader2 class="h-3.5 w-3.5 shrink-0 animate-spin text-blue-600" />
                <span class="text-sm font-medium text-gray-800">正在开启麦克风...</span>
              </template>
            </div>

            <!-- 左：叉叉取消 / 中：声波动画 / 右：向上箭头说完了 -->
            <div class="flex items-center gap-3">
              <button
                type="button"
                data-testid="speech-cancel-button"
                class="flex h-11 w-11 shrink-0 items-center justify-center rounded-full border border-gray-200 bg-white text-gray-500 shadow-sm transition-all hover:border-red-200 hover:bg-red-50 hover:text-red-500 active:scale-95 disabled:cursor-not-allowed disabled:opacity-40"
                :disabled="!isRecording"
                title="取消录音"
                aria-label="取消录音"
                @click="cancelSpeechRecording"
              >
                <X :size="20" :stroke-width="2.2" />
              </button>

              <div class="flex min-w-0 flex-1 flex-col items-center justify-center gap-1.5">
                <!-- 录音中：动态声波柱 -->
                <div v-if="isRecording" class="flex h-10 items-center justify-center gap-1.5">
                  <span
                    v-for="(barHeight, index) in VOICE_BARS"
                    :key="index"
                    class="voice-bar w-1 rounded-full bg-gradient-to-t from-blue-600 via-indigo-500 to-violet-400"
                    :style="{
                      height: `${barHeight}px`,
                      animationDelay: `${index * 0.075}s`,
                      animationDuration: `${0.85 + (index % 3) * 0.15}s`,
                    }"
                  />
                </div>
                <!-- 点击向上箭头后悬浮窗立即关闭，不再展示“正在转成文字”状态，识别完成后直接写入输入框 -->
                <div v-else class="flex h-10 items-center justify-center gap-1.5">
                  <span
                    v-for="dot in 3"
                    :key="dot"
                    class="h-1.5 w-1.5 animate-bounce rounded-full bg-gradient-to-br from-blue-500 to-indigo-500"
                    :style="{ animationDelay: `${(dot - 1) * 0.16}s` }"
                  />
                </div>
                </div>

              <!-- 右侧向上箭头：说完了，停止录音并转成文字 -->
              <div class="relative shrink-0">
                <span
                  v-if="isRecording"
                  class="voice-ring pointer-events-none absolute inset-0 rounded-full bg-blue-500/40"
                />
                <button
                  type="button"
                  data-testid="speech-stop-button"
                  class="relative flex h-11 w-11 items-center justify-center rounded-full bg-gradient-to-br from-blue-500 to-indigo-600 text-white shadow-lg shadow-blue-500/35 transition-all hover:from-blue-600 hover:to-indigo-700 active:scale-95 disabled:cursor-not-allowed disabled:opacity-50"
                  :disabled="!isRecording"
                  title="说完了，转成文字"
                  aria-label="说完了，转成文字"
                  @click="finishSpeechRecording"
                >
                  <ArrowUp :size="20" :stroke-width="2.5" />
                </button>
              </div>
            </div>

            </div>
        </div>
      </Transition>

      <!-- 聊天框上方: 历史对话 / 新建对话 / 技能 / 知识库 (左右相邻, 无顶部分割线) -->
      <div ref="toolbarRef" class="relative mb-1.5 flex items-center justify-start gap-1.5 px-1">
        <button
          type="button"
          class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-2.5 py-1.5 text-xs font-medium text-gray-600 shadow-sm transition-colors hover:bg-gray-50 hover:text-gray-900"
          title="查看历史对话"
          @click="openHistory"
        >
          <History :size="14" />
          历史对话
        </button>
        <button
          type="button"
          class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-2.5 py-1.5 text-xs font-medium text-gray-600 shadow-sm transition-colors hover:bg-gray-50 hover:text-gray-900 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="isLoading || isRecording || isSpeechPreparing || isTranscribing"
          title="新建对话"
          @click="handleNewConversation"
        >
          <SquarePen :size="14" />
          新建对话
        </button>

        <!-- 技能按钮 (弹框在输入区上方全宽悬浮, 与知识库弹框一致) -->
        <button
          type="button"
          data-testid="chat-skills-button"
          :class="[
            'flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium shadow-sm transition-colors',
            selectedSkills.length > 0
              ? 'border-indigo-300 bg-indigo-50 text-indigo-600 hover:bg-indigo-100'
              : 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50 hover:text-gray-900',
          ]"
          title="选择技能（单选）"
          :aria-expanded="openPopover === 'skills'"
          @click="toggleSkillsPopover"
        >
          <Sparkles :size="14" />
          技能
        </button>

        <!-- 知识库按钮 (弹框在输入区上方全宽悬浮) -->
        <div class="relative">
          <button
            type="button"
            data-testid="chat-knowledge-button"
            :class="[
              'flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium shadow-sm transition-colors',
              selectedKnowledge.length > 0
                ? 'border-blue-300 bg-blue-50 text-blue-600 hover:bg-blue-100'
                : 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50 hover:text-gray-900',
            ]"
            title="选择知识库（可多选）"
            :aria-expanded="openPopover === 'knowledge'"
            @click="toggleKnowledgePopover"
          >
            <BookOpen :size="14" />
            知识库
          </button>
        </div>
      </div>

      <div v-if="attachedFiles.length" class="mb-2 flex gap-2 overflow-x-auto px-2 pt-2">
        <div v-for="file in attachedFiles" :key="file.id" class="group relative shrink-0">
          <img
            :src="file.url"
            :alt="file.name"
            class="h-16 w-16 cursor-zoom-in rounded-md border border-gray-200 object-cover"
            @click="previewImage = file.url"
          />
          <button
            @click="removeAttachment(file.id)"
            class="absolute -right-1 -top-1 rounded-full bg-gray-900 p-0.5 text-white opacity-0 transition-opacity group-hover:opacity-100"
          >
            <X :size="12" />
          </button>
        </div>
      </div>

      <div
        data-testid="chat-input-box"
        :class="[
          'rounded-xl border bg-white p-2 transition-colors',
          selectedKnowledge.length > 0 || selectedSkills.length > 0
            ? 'border-blue-300 focus-within:border-blue-400'
            : 'border-gray-200 focus-within:border-blue-400',
        ]"
      >
        <!-- 已选中的知识库(可多个): 名称蓝色高亮展示在消息输入窗口内 -->
        <div
          v-if="selectedKnowledge.length > 0"
          data-testid="selected-knowledge-list"
          class="mb-1.5 flex flex-wrap items-center gap-1.5 border-b border-blue-100 pb-1.5"
        >
          <span
            v-for="item in selectedKnowledge"
            :key="item.docId"
            data-testid="selected-knowledge-chip"
            class="inline-flex max-w-full items-center gap-1.5 rounded-md border border-blue-200 bg-blue-50 px-2 py-1 text-xs font-medium text-blue-600"
          >
            <BookOpen :size="13" class="shrink-0" />
            <span class="truncate">{{ item.docName }}</span>
            <button
              type="button"
              data-testid="selected-knowledge-clear"
              class="shrink-0 rounded p-0.5 text-blue-400 transition-colors hover:bg-blue-100 hover:text-blue-700"
              title="取消选择该知识库"
              aria-label="取消选择该知识库"
              @click="removeKnowledge(item.docId)"
            >
              <X :size="12" />
            </button>
          </span>
        </div>
        <!-- 已选中的技能(可多个): 名称靛蓝色高亮展示在消息输入窗口内 -->
        <div
          v-if="selectedSkills.length > 0"
          data-testid="selected-skills-list"
          class="mb-1.5 flex flex-wrap items-center gap-1.5 border-b border-indigo-100 pb-1.5"
        >
          <span
            v-for="item in selectedSkills"
            :key="item.skillId"
            data-testid="selected-skill-chip"
            class="inline-flex max-w-full items-center gap-1.5 rounded-md border border-indigo-200 bg-indigo-50 px-2 py-1 text-xs font-medium text-indigo-600"
          >
            <Sparkles :size="13" class="shrink-0" />
            <span class="truncate">{{ item.skillName }}</span>
            <button
              type="button"
              data-testid="selected-skill-clear"
              class="shrink-0 rounded p-0.5 text-indigo-400 transition-colors hover:bg-indigo-100 hover:text-indigo-700"
              title="取消选择该技能"
              aria-label="取消选择该技能"
              @click="removeSkill(item.skillId)"
            >
              <X :size="12" />
            </button>
          </span>
        </div>
        <div class="flex items-end gap-2">
          <button
            class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-700 disabled:opacity-50"
            :disabled="isUploading"
            @click="fileInputRef?.click()"
            title="上传图片"
          >
            <Loader2 v-if="isUploading" class="h-[18px] w-[18px] animate-spin" />
            <Plus v-else :size="18" />
          </button>
          <!-- 语音输入: 点击录音，点向上箭头后交给后端识别并写入输入框 -->
          <button
            type="button"
            data-testid="chat-speech-button"
            :class="[
              'rounded-md p-1.5 transition-colors disabled:cursor-not-allowed disabled:opacity-50',
              isRecording
                ? 'bg-red-50 text-red-600 hover:bg-red-100'
                : speechBusy
                  ? 'bg-blue-50 text-blue-600'
                  : 'text-gray-500 hover:bg-gray-100 hover:text-gray-700',
            ]"
            :disabled="isTranscribing || isSpeechPreparing"
            :title="isRecording ? '停止录音并识别' : '点击说话（支持中英文）'"
            :aria-label="isRecording ? '停止录音并识别' : '点击说话'"
            :aria-pressed="isRecording"
            @click="handleSpeechButton"
          >
            <Loader2 v-if="isSpeechPreparing" class="h-[18px] w-[18px] animate-spin" />
            <Square v-else-if="isRecording" :size="14" fill="currentColor" class="mx-0.5 my-[2px]" />
            <Mic v-else :size="18" />
          </button>
          <textarea
            ref="textareaRef"
            v-model="inputValue"
            rows="1"
            :placeholder="selectedKnowledge.length > 0 ? '输入问题，将基于所选知识库检索回答...' : ''"
            class="max-h-32 flex-1 resize-none bg-transparent py-1.5 text-sm outline-none placeholder:text-gray-400"
            @keydown="handleKeydown"
          />
          <button
            class="rounded-lg bg-blue-600 p-2 text-white transition-all hover:bg-blue-700 active:scale-95 disabled:cursor-not-allowed disabled:opacity-40"
            :disabled="isLoading || isRecording || isTranscribing || (!inputValue.trim() && attachedFiles.length === 0)"
            @click="handleSend"
            title="发送"
          >
            <Loader2 v-if="isLoading" class="h-4 w-4 animate-spin" />
            <ArrowUp v-else :size="16" />
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 声波柱：交错伸缩的起伏动画 */
@keyframes voice-bar {
  0%,
  100% {
    transform: scaleY(0.3);
    opacity: 0.55;
  }
  50% {
    transform: scaleY(1);
    opacity: 1;
  }
}

.voice-bar {
  transform-origin: center;
  animation-name: voice-bar;
  animation-timing-function: ease-in-out;
  animation-iteration-count: infinite;
  will-change: transform, opacity;
}

/* 右侧“说完了”箭头外圈的呼吸光环 */
@keyframes voice-ring {
  0% {
    transform: scale(0.92);
    opacity: 0.55;
  }
  80%,
  100% {
    transform: scale(1.7);
    opacity: 0;
  }
}

.voice-ring {
  animation: voice-ring 1.6s cubic-bezier(0.4, 0, 0.6, 1) infinite;
  will-change: transform, opacity;
}

/* 悬浮窗背景光斑缓慢漂移 */
@keyframes speech-blob {
  0% {
    transform: translate(0, 0) scale(0.95);
    opacity: 0.55;
  }
  100% {
    transform: translate(10px, 8px) scale(1.12);
    opacity: 0.9;
  }
}

.speech-blob {
  animation: speech-blob 3.6s ease-in-out infinite alternate;
}

.speech-blob-alt {
  animation: speech-blob 4.2s ease-in-out infinite alternate-reverse;
}

@media (prefers-reduced-motion: reduce) {
  .voice-bar,
  .voice-ring,
  .speech-blob,
  .speech-blob-alt {
    animation: none;
  }
}
</style>