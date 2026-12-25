<script setup lang="ts">
// 历史对话抽屉: 由聊天框上方的「历史对话」按钮控制弹出, 点击记录载入对话
import { watch, onBeforeUnmount } from 'vue';
import { X, History, RefreshCw } from 'lucide-vue-next';
import { useHistoryStore } from '@/stores/history';
import { useConversations } from '@/composables/useConversations';
import ConversationList from '@/components/ConversationList.vue';

const historyStore = useHistoryStore();
const { closeHistory, refreshHistory } = useConversations();

function handleKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape' || !historyStore.drawerOpen) return;
  // 删除确认弹窗打开时, Esc 交给弹窗自己处理, 不关闭整个抽屉
  if (document.querySelector('[data-conversation-delete-modal]')) return;
  closeHistory();
}

watch(
  () => historyStore.drawerOpen,
  (open) => {
    if (open) window.addEventListener('keydown', handleKeydown);
    else window.removeEventListener('keydown', handleKeydown);
  },
);
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown));
</script>

<template>
  <Teleport to="body">
    <!-- 遮罩 -->
    <Transition
      enter-active-class="transition-opacity duration-200"
      leave-active-class="transition-opacity duration-150"
      enter-from-class="opacity-0"
      leave-to-class="opacity-0"
    >
      <div
        v-if="historyStore.drawerOpen"
        class="fixed inset-0 z-[9998] bg-black/30 backdrop-blur-[1px]"
        @click="closeHistory"
      />
    </Transition>

    <!-- 左侧抽屉 -->
    <Transition
      enter-active-class="transition-transform duration-200 ease-out"
      leave-active-class="transition-transform duration-150 ease-in"
      enter-from-class="-translate-x-full"
      leave-to-class="-translate-x-full"
    >
      <aside
        v-if="historyStore.drawerOpen"
        class="fixed inset-y-0 left-0 z-[9998] flex w-[320px] max-w-[85vw] flex-col border-r border-gray-200 bg-white shadow-2xl"
        aria-label="历史对话"
      >
        <div class="flex shrink-0 items-center justify-between border-b border-gray-200 px-4 py-3">
          <div class="flex items-center gap-2 font-semibold text-gray-900">
            <History :size="18" class="text-indigo-600" />
            历史对话
          </div>
          <div class="flex items-center gap-1">
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800 disabled:opacity-50"
              :disabled="historyStore.loading"
              title="刷新列表"
              @click="refreshHistory"
            >
              <RefreshCw :size="15" :class="historyStore.loading ? 'animate-spin' : ''" />
            </button>
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800"
              title="关闭"
              @click="closeHistory"
            >
              <X :size="18" />
            </button>
          </div>
        </div>

        <ConversationList />
      </aside>
    </Transition>
  </Teleport>
</template>