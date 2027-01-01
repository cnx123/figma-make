<script setup lang="ts">
// 左侧边栏: 由 Header 左上角「三」按钮控制展开/收起
// 主菜单: 新建对话 / 历史对话 / 技能 / 知识库 / 用户管理 (仅管理员), 点击后进入对应内容视图
import { ref, computed, watch, onBeforeUnmount } from 'vue';
import {
  X, SquarePen, History, Sparkles, ChevronRight, ArrowLeft, RefreshCw, BookOpen, Users,
} from 'lucide-vue-next';
import { useChatStore } from '@/stores/chat';
import { useHistoryStore } from '@/stores/history';
import { useAuthStore } from '@/stores/auth';
import { useConversations } from '@/composables/useConversations';
import ConversationList from '@/components/ConversationList.vue';
import KnowledgePanel from '@/components/KnowledgePanel.vue';
import SkillsPanel from '@/components/SkillsPanel.vue';
import UsersPanel from '@/components/UsersPanel.vue';

type SidebarView = 'menu' | 'history' | 'skills' | 'knowledge' | 'users';

const props = defineProps<{
  open: boolean;
}>();
const emit = defineEmits<{
  (e: 'close'): void;
}>();

const chatStore = useChatStore();
const historyStore = useHistoryStore();
const authStore = useAuthStore();
const { startNewConversation, refreshHistory } = useConversations();

const view = ref<SidebarView>('menu');
const subTitle = computed(() => '历史对话');

function handleClose() {
  emit('close');
}

function handleNewConversation() {
  if (startNewConversation()) handleClose();
}

function openView(next: Exclude<SidebarView, 'menu'>) {
  view.value = next;
  if (next === 'history') void refreshHistory();
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape' || !props.open) return;
  // 知识库弹窗/删除确认/权限弹窗、技能弹窗、用户管理弹窗打开时, Esc 交给弹窗自己处理, 不关闭整个侧边栏
  if (document.querySelector('[data-knowledge-modal], [data-knowledge-delete-modal], [data-knowledge-permission-modal], [data-skill-modal], [data-skill-delete-modal], [data-user-modal], [data-user-delete-modal], [data-conversation-delete-modal]')) return;
  handleClose();
}

watch(
  () => props.open,
  (open) => {
    if (open) {
      view.value = 'menu';
      window.addEventListener('keydown', handleKeydown);
    } else {
      window.removeEventListener('keydown', handleKeydown);
    }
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
        v-if="open"
        class="fixed inset-0 z-[9998] bg-black/30 backdrop-blur-[1px]"
        data-testid="app-sidebar-backdrop"
        @click="handleClose"
      />
    </Transition>

    <!-- 左侧边栏 -->
    <Transition
      enter-active-class="transition-transform duration-200 ease-out"
      leave-active-class="transition-transform duration-150 ease-in"
      enter-from-class="-translate-x-full"
      leave-to-class="-translate-x-full"
    >
      <aside
        v-if="open"
        class="fixed inset-y-0 left-0 z-[9998] flex w-[300px] max-w-[85vw] flex-col border-r border-gray-200 bg-white shadow-2xl"
        aria-label="侧边栏"
        data-testid="app-sidebar"
      >
        <!-- 顶部: 品牌 + 关闭 -->
        <div class="flex shrink-0 items-center justify-between border-b border-gray-200 px-4 py-3">
          <div class="flex items-center gap-2 font-semibold text-gray-900">
            <div class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-indigo-100">
              <Sparkles :size="18" class="text-indigo-600" />
            </div>
            <span>Figma make</span>
          </div>
          <button
            type="button"
            class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800"
            title="收起侧边栏"
            aria-label="收起侧边栏"
            @click="handleClose"
          >
            <X :size="18" />
          </button>
        </div>

        <!-- 主菜单 -->
        <template v-if="view === 'menu'">
          <div class="flex-1 overflow-y-auto p-3">
            <!-- 新建对话 (主操作) -->
            <button
              type="button"
              data-testid="sidebar-new-chat"
              :disabled="chatStore.isLoading"
              class="mb-3 flex w-full items-center justify-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 text-sm font-medium text-white shadow-sm transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
              title="新建对话"
              @click="handleNewConversation"
            >
              <SquarePen :size="16" />
              新建对话
            </button>

            <nav class="flex flex-col gap-1" aria-label="侧边栏菜单">
              <button
                type="button"
                data-testid="sidebar-history"
                class="flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium text-gray-700 transition-colors hover:bg-gray-100 hover:text-gray-900"
                @click="openView('history')"
              >
                <History :size="17" class="text-indigo-500" />
                <span class="flex-1">历史对话</span>
                <ChevronRight :size="15" class="text-gray-400" />
              </button>
              <button
                type="button"
                data-testid="sidebar-skills"
                class="flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium text-gray-700 transition-colors hover:bg-gray-100 hover:text-gray-900"
                @click="openView('skills')"
              >
                <Sparkles :size="17" class="text-indigo-500" />
                <span class="flex-1">技能</span>
                <ChevronRight :size="15" class="text-gray-400" />
              </button>
              <button
                type="button"
                data-testid="sidebar-knowledge"
                class="flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium text-gray-700 transition-colors hover:bg-gray-100 hover:text-gray-900"
                @click="openView('knowledge')"
              >
                <BookOpen :size="17" class="text-indigo-500" />
                <span class="flex-1">知识库</span>
                <ChevronRight :size="15" class="text-gray-400" />
              </button>
              <button
                v-if="authStore.isAdmin"
                type="button"
                data-testid="sidebar-users"
                class="flex w-full items-center gap-3 rounded-lg px-3 py-2.5 text-left text-sm font-medium text-gray-700 transition-colors hover:bg-gray-100 hover:text-gray-900"
                @click="openView('users')"
              >
                <Users :size="17" class="text-indigo-500" />
                <span class="flex-1">用户管理</span>
                <ChevronRight :size="15" class="text-gray-400" />
              </button>
            </nav>
          </div>
        </template>

        <!-- 子视图: 历史对话 / 技能 / 知识库 -->
        <template v-else-if="view === 'history'">
          <div class="flex shrink-0 items-center justify-between border-b border-gray-100 px-3 py-2.5">
            <div class="flex items-center gap-1.5">
              <button
                type="button"
                class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800"
                title="返回菜单"
                aria-label="返回菜单"
                data-testid="sidebar-back"
                @click="view = 'menu'"
              >
                <ArrowLeft :size="17" />
              </button>
              <span class="text-sm font-semibold text-gray-900">{{ subTitle }}</span>
            </div>
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800 disabled:opacity-50"
              :disabled="historyStore.loading"
              title="刷新列表"
              @click="refreshHistory"
            >
              <RefreshCw :size="15" :class="historyStore.loading ? 'animate-spin' : ''" />
            </button>
          </div>

          <!-- 历史对话列表 -->
          <ConversationList data-testid="sidebar-history-list" @loaded="handleClose" />
        </template>

        <!-- 技能 (独立头部: 右侧带「新建技能」按钮) -->
        <SkillsPanel v-else-if="view === 'skills'" @back="view = 'menu'" />

        <!-- 用户管理 (仅管理员, 独立头部: 右侧带「新建用户」按钮) -->
        <UsersPanel v-else-if="view === 'users'" @back="view = 'menu'" />

        <!-- 知识库 (独立头部: 右侧带「添加知识库」按钮, 仅管理员可见) -->
        <KnowledgePanel v-else @back="view = 'menu'" />
      </aside>
    </Transition>
  </Teleport>
</template>