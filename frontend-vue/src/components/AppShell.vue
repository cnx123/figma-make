<script setup lang="ts">
// 应用主壳层 (移植自原 AppShell.tsx)
import { ref, computed, onMounted, onBeforeUnmount } from 'vue';
import { storeToRefs } from 'pinia';
import {
  Eye, Code2, Settings, LogOut, Sparkles, Trash2, Maximize2, Minimize2, Menu,
} from 'lucide-vue-next';
import { useSandpackStore } from '@/stores/sandpack';
import { useChatStore } from '@/stores/chat';
import { useHistoryStore } from '@/stores/history';
import { useAuthStore } from '@/stores/auth';
import { useProject } from '@/composables/useProject';
import ChatPanel from '@/components/ChatPanel.vue';
import ChatAvatar from '@/components/ChatAvatar.vue';
import PreviewPanel from '@/components/PreviewPanel.vue';
import HistoryDrawer from '@/components/HistoryDrawer.vue';
import AppSidebar from '@/components/AppSidebar.vue';

const sandpackStore = useSandpackStore();
const chatStore = useChatStore();
const historyStore = useHistoryStore();
const authStore = useAuthStore();
const { deleteCurrentProject } = useProject();
const { viewMode, generatedFiles } = storeToRefs(sandpackStore);
const { versions, messages, isLoading } = storeToRefs(chatStore);

const layoutMode = ref<'split' | 'preview-only'>('split');
const showPreviewOnly = () => (layoutMode.value = 'preview-only');
const showSplit = () => (layoutMode.value = 'split');

// 左侧边栏 (由左上角「三」按钮控制展开/收起)
const sidebarOpen = ref(false);
function toggleSidebar() {
  if (!sidebarOpen.value) historyStore.closeDrawer();
  sidebarOpen.value = !sidebarOpen.value;
}

// 当前是否存在可删除的项目内容 (生成的文件 / 版本 / 对话)
const hasProject = computed(() => {
  const fileCount = generatedFiles.value ? Object.keys(generatedFiles.value).length : 0;
  return fileCount > 0
    || versions.value.length > 0
    || messages.value.some((m) => m.role === 'assistant');
});

const showDeleteConfirm = ref(false);
const isDeleting = ref(false);

async function handleDeleteProject() {
  isDeleting.value = true;
  try {
    const done = await deleteCurrentProject();
    if (done) showDeleteConfirm.value = false;
  } finally {
    isDeleting.value = false;
  }
}

// 退出登录: 清理当前页面会话状态并回到登录页 (不删除已保存的历史对话)
function handleLogout() {
  isDropdownOpen.value = false;
  sidebarOpen.value = false;
  historyStore.closeDrawer();
  sandpackStore.clearGeneratedFiles();
  sandpackStore.setIsAssembling(false);
  chatStore.createNewProject();
  void authStore.logout();
  // 整页重载回干净的登录页, 同时彻底释放预览沙箱状态
  window.location.reload();
}

const isDropdownOpen = ref(false);
const dropdownRef = ref<HTMLDivElement | null>(null);

function handleClickOutside(event: MouseEvent) {
  if (dropdownRef.value && !dropdownRef.value.contains(event.target as Node)) {
    isDropdownOpen.value = false;
  }
}
onMounted(() => document.addEventListener('mousedown', handleClickOutside));
onBeforeUnmount(() => document.removeEventListener('mousedown', handleClickOutside));
</script>

<template>
  <div class="flex h-screen w-screen flex-col overflow-hidden bg-gray-50">
    <!-- 顶部 Header -->
    <header class="relative flex h-14 shrink-0 items-center justify-between border-b border-gray-200 bg-white px-4">
      <div class="flex items-center gap-3">
        <button
          type="button"
          data-testid="sidebar-toggle"
          class="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-gray-600 transition-colors hover:bg-gray-100 hover:text-gray-900"
          title="展开侧边栏"
          aria-label="展开侧边栏"
          :aria-expanded="sidebarOpen"
          @click="toggleSidebar"
        >
          <Menu :size="20" />
        </button>
        <div class="flex items-center gap-2 font-semibold text-gray-900">
          <div class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-indigo-100">
            <Sparkles :size="18" class="text-indigo-600" />
          </div>
          <span>Figma make</span>
        </div>
      </div>

      <!-- 中间: 预览/代码切换 -->
      <div class="absolute left-1/2 top-1/2 z-10 flex -translate-x-1/2 -translate-y-1/2 items-center gap-2 whitespace-nowrap">
        <div class="flex items-center gap-1 rounded-lg border border-gray-200 bg-gray-100 p-1">
          <button
            @click="sandpackStore.setViewMode('preview')"
            :class="[
              'flex items-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium transition-all',
              viewMode === 'preview' ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-500 hover:text-gray-700',
            ]"
          >
            <Eye :size="16" /> 预览
          </button>
          <button
            @click="sandpackStore.setViewMode('code')"
            :class="[
              'flex items-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium transition-all',
              viewMode === 'code' ? 'bg-white text-gray-900 shadow-sm' : 'text-gray-500 hover:text-gray-700',
            ]"
          >
            <Code2 :size="16" /> 代码
          </button>
        </div>
      </div>

      <!-- 右侧: 删除项目 + 全屏 + 用户菜单 (都在头像左边) -->
      <div class="flex items-center gap-2 whitespace-nowrap">
        <button
          v-if="hasProject"
          type="button"
          :disabled="isLoading || isDeleting"
          @click="showDeleteConfirm = true"
          class="flex items-center gap-1.5 rounded-md border border-red-200 bg-white px-3 py-1.5 text-xs font-medium text-red-600 shadow-sm hover:bg-red-50 hover:text-red-700 disabled:cursor-not-allowed disabled:opacity-50"
          title="删除整个项目（清空全部代码文件、版本记录与对话）"
        >
          <Trash2 class="h-3.5 w-3.5" />
          删除项目
        </button>

        <button
          v-if="layoutMode === 'split'"
          type="button"
          @click="showPreviewOnly"
          class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 shadow-sm hover:bg-gray-50 hover:text-gray-900"
          title="全屏预览"
        >
          <Maximize2 class="h-3.5 w-3.5" />
          全屏
        </button>
        <button
          v-else
          type="button"
          @click="showSplit"
          class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 shadow-sm hover:bg-gray-50 hover:text-gray-900"
          title="退出全屏"
        >
          <Minimize2 class="h-3.5 w-3.5" />
          退出全屏
        </button>

        <div class="relative" ref="dropdownRef">
          <button
            @click="isDropdownOpen = !isDropdownOpen"
            class="rounded-full transition-all hover:shadow-md active:scale-95"
            aria-label="用户菜单"
          >
            <ChatAvatar role="user" />
          </button>
          <div
            v-if="isDropdownOpen"
            class="absolute right-0 top-full z-50 mt-2 w-48 rounded-xl border border-gray-200 bg-white p-1 shadow-lg"
          >
            <div class="mb-1 border-b border-gray-100 px-3 py-2">
              <p class="truncate text-sm font-medium text-gray-900" data-testid="current-user-name">{{ authStore.username }}</p>
              <p class="mt-1 flex items-center gap-1.5">
                <span
                  :class="[
                    'shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium',
                    authStore.isAdmin ? 'bg-indigo-50 text-indigo-600' : 'bg-gray-100 text-gray-500',
                  ]"
                  data-testid="current-user-role"
                >
                  {{ authStore.isAdmin ? '管理员' : '普通用户' }}
                </span>
              </p>
            </div>
            <button
              class="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-gray-700 transition-colors hover:bg-gray-100"
              @click="isDropdownOpen = false"
            >
              <Settings :size="16" class="text-gray-500" /> 设置
            </button>
            <button
              type="button"
              data-testid="logout-button"
              class="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-red-600 transition-colors hover:bg-red-50"
              @click="handleLogout"
            >
              <LogOut :size="16" /> 退出登录
            </button>
          </div>
        </div>
      </div>
    </header>

    <!-- 主体 -->
    <main class="flex flex-1 gap-4 overflow-hidden p-4">
      <div
        :class="[
          'flex shrink-0 flex-col transition-all duration-300 ease-out',
          layoutMode === 'preview-only' ? 'w-0 opacity-0 pointer-events-none' : 'w-[400px] opacity-100',
        ]"
      >
        <div class="min-h-0 flex-1 overflow-hidden rounded-xl border border-gray-200 bg-white shadow-sm">
          <ChatPanel />
        </div>
      </div>

      <div class="relative flex-1 bg-gray-50 transition-all duration-300 ease-out">
        <PreviewPanel :layout-mode="layoutMode">
          <slot />
        </PreviewPanel>
      </div>
    </main>

    <!-- 左侧边栏 (由左上角「三」按钮控制) -->
    <AppSidebar :open="sidebarOpen" @close="sidebarOpen = false" />

    <!-- 历史对话抽屉 (由聊天框上方的「历史对话」按钮控制弹出) -->
    <HistoryDrawer />

    <!-- 删除确认弹窗 -->
    <Teleport to="body">
      <div
        v-if="showDeleteConfirm"
        class="fixed inset-0 z-[9999] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
        @click.self="!isDeleting && (showDeleteConfirm = false)"
      >
        <div class="w-full max-w-sm rounded-2xl bg-white p-5 shadow-2xl">
          <div class="flex items-start gap-3">
            <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-red-100 text-red-600">
              <Trash2 :size="18" />
            </div>
            <div class="min-w-0">
              <h3 class="text-base font-semibold text-gray-900">删除整个项目？</h3>
              <p class="mt-1.5 text-sm leading-relaxed text-gray-500">
                将删除当前项目的全部生成文件（代码全部清空）、版本记录、对话记录以及项目记忆，删除后不可恢复。
              </p>
            </div>
          </div>
          <div class="mt-5 flex justify-end gap-2">
            <button
              type="button"
              :disabled="isDeleting"
              @click="showDeleteConfirm = false"
              class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:opacity-50"
            >
              取消
            </button>
            <button
              type="button"
              :disabled="isDeleting"
              @click="handleDeleteProject"
              class="rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {{ isDeleting ? '删除中...' : '确认删除' }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>