<script setup lang="ts">
// 历史对话列表: 供历史对话抽屉与左侧边栏复用
import { ref, watch, onBeforeUnmount } from 'vue';
import { History as HistoryIcon, MessageSquare, Loader2, Trash2 } from 'lucide-vue-next';
import type { ConversationSummary } from '@/types';
import { useChatStore } from '@/stores/chat';
import { useHistoryStore } from '@/stores/history';
import { useConversations } from '@/composables/useConversations';

const emit = defineEmits<{
  (e: 'loaded'): void;
}>();

const chatStore = useChatStore();
const historyStore = useHistoryStore();
const { loadConversation, deleteHistoryItem } = useConversations();

const pendingDelete = ref<ConversationSummary | null>(null);

function pad(n: number): string {
  return String(n).padStart(2, '0');
}

function formatTime(ts: number): string {
  if (!ts) return '';
  const date = new Date(ts);
  const now = new Date();
  const hm = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  if (date.toDateString() === now.toDateString()) return `今天 ${hm}`;
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return `昨天 ${hm}`;
  if (date.getFullYear() === now.getFullYear()) {
    return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${hm}`;
  }
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

async function handleSelect(id: string) {
  if (await loadConversation(id)) emit('loaded');
}

function isActive(id: string): boolean {
  return id === chatStore.currentProjectId && chatStore.messages.length > 0;
}

function askDelete(item: ConversationSummary) {
  if (chatStore.isLoading) return;
  pendingDelete.value = item;
}

async function confirmDelete() {
  const item = pendingDelete.value;
  if (!item || historyStore.deletingId !== null) return;
  if (await deleteHistoryItem(item.id)) pendingDelete.value = null;
}

function handleModalKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && pendingDelete.value && historyStore.deletingId === null) {
    pendingDelete.value = null;
  }
}

watch(pendingDelete, (open) => {
  if (open) window.addEventListener('keydown', handleModalKeydown);
  else window.removeEventListener('keydown', handleModalKeydown);
});
onBeforeUnmount(() => window.removeEventListener('keydown', handleModalKeydown));
</script>

<template>
  <div class="min-h-0 flex-1 overflow-y-auto p-2">
    <div
      v-if="historyStore.loading && historyStore.items.length === 0"
      class="flex items-center justify-center gap-2 py-10 text-sm text-gray-400"
    >
      <Loader2 :size="16" class="animate-spin" /> 正在加载...
    </div>
    <div
      v-else-if="historyStore.items.length === 0"
      class="flex flex-col items-center justify-center gap-2 py-12 text-sm text-gray-400"
    >
      <HistoryIcon :size="28" class="text-gray-300" />
      暂无历史对话
    </div>
    <template v-else>
      <div
        v-for="item in historyStore.items"
        :key="item.id"
        :class="[
          'mb-1 flex items-stretch overflow-hidden rounded-lg transition-colors',
          isActive(item.id) ? 'bg-indigo-50 ring-1 ring-indigo-200' : 'hover:bg-gray-100',
        ]"
      >
        <button
          type="button"
          class="flex min-w-0 flex-1 flex-col gap-1 px-3 py-2.5 text-left disabled:cursor-wait"
          :disabled="historyStore.loadingId !== null || historyStore.deletingId !== null"
          @click="handleSelect(item.id)"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="truncate text-sm font-medium text-gray-900">{{ item.title }}</span>
            <Loader2
              v-if="historyStore.loadingId === item.id"
              :size="14"
              class="shrink-0 animate-spin text-indigo-500"
            />
            <span v-else class="shrink-0 text-[11px] text-gray-400">
              {{ formatTime(item.updatedAt) }}
            </span>
          </div>
          <p v-if="item.preview" class="line-clamp-2 text-xs leading-relaxed text-gray-500">
            {{ item.preview }}
          </p>
          <div class="flex items-center gap-1 text-[11px] text-gray-400">
            <MessageSquare :size="11" />
            {{ item.messageCount }} 条消息
          </div>
        </button>
        <button
          type="button"
          data-testid="conversation-delete-button"
          class="flex w-9 shrink-0 items-center justify-center text-gray-400 transition-colors hover:bg-red-50 hover:text-red-500 disabled:cursor-not-allowed disabled:opacity-40"
          :disabled="historyStore.loadingId !== null || historyStore.deletingId !== null || chatStore.isLoading"
          title="删除对话"
          aria-label="删除对话"
          @click.stop="askDelete(item)"
        >
          <Loader2
            v-if="historyStore.deletingId === item.id"
            :size="14"
            class="animate-spin text-red-500"
          />
          <Trash2 v-else :size="15" />
        </button>
      </div>
    </template>

    <!-- 删除确认弹窗 -->
    <Teleport to="body">
      <Transition
        enter-active-class="transition-opacity duration-150"
        leave-active-class="transition-opacity duration-100"
        enter-from-class="opacity-0"
        leave-to-class="opacity-0"
      >
        <div
          v-if="pendingDelete"
          class="fixed inset-0 z-[10001] flex items-center justify-center bg-black/40 p-4"
          data-conversation-delete-modal
          @click.self="historyStore.deletingId === null && (pendingDelete = null)"
        >
          <div class="w-full max-w-[320px] rounded-2xl bg-white p-5 shadow-xl">
            <div class="flex items-center gap-2 text-sm font-semibold text-gray-900">
              <Trash2 :size="16" class="text-red-500" />
              删除历史对话
            </div>
            <p class="mt-2 break-words text-xs leading-relaxed text-gray-500">
              确定要删除「<span class="font-medium text-gray-700">{{ pendingDelete.title }}</span>」吗？删除后无法恢复。
            </p>
            <div class="mt-4 flex justify-end gap-2">
              <button
                type="button"
                class="rounded-lg border border-gray-200 px-3.5 py-1.5 text-xs font-medium text-gray-600 transition-colors hover:bg-gray-50 disabled:opacity-50"
                :disabled="historyStore.deletingId !== null"
                @click="pendingDelete = null"
              >
                取消
              </button>
              <button
                type="button"
                data-testid="conversation-delete-confirm"
                class="flex items-center gap-1.5 rounded-lg bg-red-600 px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-red-700 disabled:cursor-wait disabled:opacity-60"
                :disabled="historyStore.deletingId !== null"
                @click="confirmDelete"
              >
                <Loader2 v-if="historyStore.deletingId !== null" :size="13" class="animate-spin" />
                删除
              </button>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>
  </div>
</template>