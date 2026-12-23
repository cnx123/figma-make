<script setup lang="ts">
// 聊天面板 (移植自原 ChatPanel.tsx, antd/x Sender 改为原生实现)
import { ref, watch, nextTick, computed } from 'vue';
import { storeToRefs } from 'pinia';
import { Plus, X, ArrowUp, Loader2 } from 'lucide-vue-next';
import { toast } from 'vue-sonner';
import { useChat } from '@/composables/useChat';
import { useChatStore } from '@/stores/chat';
import { useSandpackStore } from '@/stores/sandpack';
import { uploadImage } from '@/services/api';
import ThoughtChain from '@/components/ThoughtChain.vue';
import VersionCard from '@/components/VersionCard.vue';
import ChatAvatar from '@/components/ChatAvatar.vue';
import type { ProjectVersion } from '@/types';

const { messages, isLoading, sendMessage } = useChat();
const chatStore = useChatStore();
const sandpackStore = useSandpackStore();
const { messageThoughts, versions, projectName } = storeToRefs(chatStore);

const scrollRef = ref<HTMLDivElement | null>(null);
const fileInputRef = ref<HTMLInputElement | null>(null);
const inputValue = ref('');
const isUploading = ref(false);
const previewImage = ref<string | null>(null);
const attachedFiles = ref<Array<{ id: string; url: string; name: string }>>([]);
const isDragOver = ref(false);

const assistantMessages = computed(() => messages.value.filter((m) => m.role === 'assistant'));

function versionForMessage(msgId: string): ProjectVersion | undefined {
  const idx = assistantMessages.value.findIndex((m) => m.id === msgId);
  return idx >= 0 ? versions.value[idx] : undefined;
}

// 自动滚动到底部
watch(
  [messages, isLoading, attachedFiles, messageThoughts],
  async () => {
    await nextTick();
    scrollRef.value?.scrollTo({ top: scrollRef.value.scrollHeight, behavior: 'smooth' });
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
    const id = crypto.randomUUID();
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

function handleSend() {
  const value = inputValue.value;
  if (!value.trim() && attachedFiles.value.length === 0) return;
  if (isLoading.value) return;

  const msgAttachments = attachedFiles.value.map((f) => ({ type: 'image' as const, url: f.url }));
  sendMessage(value || ' ', msgAttachments.length > 0 ? msgAttachments : undefined);
  attachedFiles.value = [];
  inputValue.value = '';
}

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
              <div class="whitespace-pre-wrap">{{ msg.content }}</div>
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

    <!-- 输入区 -->
    <div class="shrink-0 border-t border-gray-200 p-2">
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

      <div class="flex items-end gap-2 rounded-xl border border-gray-200 bg-white p-2 focus-within:border-blue-400">
        <button
          class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-700 disabled:opacity-50"
          :disabled="isUploading"
          @click="fileInputRef?.click()"
          title="上传图片"
        >
          <Loader2 v-if="isUploading" class="h-[18px] w-[18px] animate-spin" />
          <Plus v-else :size="18" />
        </button>
        <textarea
          v-model="inputValue"
          rows="1"
          class="max-h-32 flex-1 resize-none bg-transparent py-1.5 text-sm outline-none placeholder:text-gray-400"
          @keydown="handleKeydown"
        />
        <button
          class="rounded-lg bg-blue-600 p-2 text-white transition-all hover:bg-blue-700 active:scale-95 disabled:cursor-not-allowed disabled:opacity-40"
          :disabled="isLoading || (!inputValue.trim() && attachedFiles.length === 0)"
          @click="handleSend"
          title="发送"
        >
          <Loader2 v-if="isLoading" class="h-4 w-4 animate-spin" />
          <ArrowUp v-else :size="16" />
        </button>
      </div>
    </div>
  </div>
</template>