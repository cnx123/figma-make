<script setup lang="ts">
// 用户管理 (仅管理员可见): 新建用户 / 编辑资料与角色 / 重置密码 / 启用停用 / 删除
import { ref, computed, onMounted, onBeforeUnmount } from 'vue';
import { toast } from 'vue-sonner';
import {
  ArrowLeft, Plus, UserPlus, User as UserIcon, Pencil, Trash2, X, Loader2, RefreshCw, ShieldCheck,
} from 'lucide-vue-next';
import {
  createUser, deleteUser, fetchUsers, updateUser,
} from '@/services/api';
import { useAuthStore } from '@/stores/auth';
import type { AuthUser, UserRole } from '@/types';

const emit = defineEmits<{
  (e: 'back'): void;
}>();

const authStore = useAuthStore();

const users = ref<AuthUser[]>([]);
const loading = ref(false);
const loadError = ref('');

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

async function loadUsers() {
  loading.value = true;
  loadError.value = '';
  try {
    users.value = await fetchUsers();
  } catch (error) {
    loadError.value = errorMessage(error, '加载用户列表失败');
  } finally {
    loading.value = false;
  }
}

// ---------- 新建 / 编辑弹窗 ----------
const modalOpen = ref(false);
const editingUsername = ref<string | null>(null);
const formUsername = ref('');
const formPassword = ref('');
const formRole = ref<UserRole>('user');
const formEnabled = ref(true);
const formError = ref('');
const saving = ref(false);

const isEditMode = computed(() => editingUsername.value !== null);
const editingSelf = computed(() => isEditMode.value && editingUsername.value === authStore.username);

function openCreateModal() {
  editingUsername.value = null;
  formUsername.value = '';
  formPassword.value = '';
  formRole.value = 'user';
  formEnabled.value = true;
  formError.value = '';
  modalOpen.value = true;
}

function openEditModal(user: AuthUser) {
  editingUsername.value = user.username;
  formUsername.value = user.username;
  formPassword.value = '';
  formRole.value = user.role === 'admin' ? 'admin' : 'user';
  formEnabled.value = user.enabled !== false;
  formError.value = '';
  modalOpen.value = true;
}

function closeModal() {
  if (saving.value) return;
  modalOpen.value = false;
  formError.value = '';
}

async function submitForm() {
  if (saving.value) return;
  formError.value = '';
  const username = formUsername.value.trim();
  if (!isEditMode.value && !username) {
    formError.value = '请输入用户名';
    return;
  }
  if (!isEditMode.value && formPassword.value.length < 6) {
    formError.value = '密码长度不能少于 6 位';
    return;
  }
  if (isEditMode.value && formPassword.value && formPassword.value.length < 6) {
    formError.value = '新密码长度不能少于 6 位';
    return;
  }
  saving.value = true;
  try {
    if (isEditMode.value && editingUsername.value) {
      const updated = await updateUser(editingUsername.value, {
        password: formPassword.value || undefined,
        role: editingSelf.value ? undefined : formRole.value,
        enabled: editingSelf.value ? undefined : formEnabled.value,
      });
      users.value = users.value.map((u) => (u.username === updated.username ? updated : u));
      if (updated.username === authStore.username && authStore.user) {
        authStore.user = { ...authStore.user, ...updated };
        authStore.persist();
      }
      toast.success(`已保存用户「${updated.username}」`);
    } else {
      const created = await createUser({
        username,
        password: formPassword.value,
        role: formRole.value,
      });
      users.value = [...users.value, created];
      toast.success(`已创建用户「${created.username}」`);
    }
    modalOpen.value = false;
  } catch (error) {
    formError.value = errorMessage(error, '保存用户失败，请稍后重试');
  } finally {
    saving.value = false;
  }
}

// ---------- 删除确认 ----------
const pendingDelete = ref<AuthUser | null>(null);
const deletingUsername = ref<string | null>(null);

function askDelete(user: AuthUser) {
  if (deletingUsername.value) return;
  pendingDelete.value = user;
}

function cancelDelete() {
  if (deletingUsername.value) return;
  pendingDelete.value = null;
}

async function confirmDelete() {
  const user = pendingDelete.value;
  if (!user || deletingUsername.value) return;
  deletingUsername.value = user.username;
  try {
    await deleteUser(user.username);
    users.value = users.value.filter((u) => u.username !== user.username);
    pendingDelete.value = null;
    toast.success(`已删除用户「${user.username}」`);
  } catch (error) {
    toast.error(errorMessage(error, '删除用户失败，请稍后重试'));
  } finally {
    deletingUsername.value = null;
  }
}

function roleLabel(role: UserRole): string {
  return role === 'admin' ? '管理员' : '普通用户';
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape') return;
  if (pendingDelete.value) cancelDelete();
  else if (modalOpen.value) closeModal();
}

function bindGlobalKeydown() {
  window.addEventListener('keydown', handleKeydown);
}

onMounted(() => {
  void loadUsers();
  bindGlobalKeydown();
});
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown));
</script>

<template>
  <!-- 头部 -->
  <div class="flex shrink-0 items-center justify-between border-b border-gray-100 px-3 py-2.5">
    <div class="flex items-center gap-1.5">
      <button
        type="button"
        class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800"
        title="返回菜单"
        aria-label="返回菜单"
        data-testid="users-back"
        @click="emit('back')"
      >
        <ArrowLeft :size="17" />
      </button>
      <span class="text-sm font-semibold text-gray-900">用户管理</span>
    </div>
    <button
      type="button"
      data-testid="users-add-button"
      class="flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white shadow-sm transition-colors hover:bg-indigo-700"
      title="新建用户"
      @click="openCreateModal"
    >
      <Plus :size="14" />
      新建用户
    </button>
  </div>

  <div class="min-h-0 flex-1 overflow-y-auto p-3" data-testid="users-body">
    <div
      v-if="loading && users.length === 0"
      class="flex items-center justify-center gap-2 py-12 text-sm text-gray-400"
    >
      <Loader2 :size="16" class="animate-spin" /> 正在加载...
    </div>

    <div
      v-else-if="loadError && users.length === 0"
      class="flex flex-col items-center justify-center gap-3 py-12 text-center"
    >
      <p class="text-xs text-red-500">{{ loadError }}</p>
      <button
        type="button"
        class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-600 hover:bg-gray-50"
        @click="loadUsers"
      >
        <RefreshCw :size="13" /> 重试
      </button>
    </div>

    <template v-else>
      <div class="flex flex-col gap-2">
        <div
          v-for="user in users"
          :key="user.username"
          class="group flex items-start gap-2.5 rounded-xl border border-gray-200 bg-white p-3 transition-colors hover:border-indigo-200 hover:bg-indigo-50/30"
          data-testid="user-row"
        >
          <div
            class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg"
            :class="user.role === 'admin' ? 'bg-indigo-50 text-indigo-600' : 'bg-blue-50 text-blue-600'"
          >
            <ShieldCheck v-if="user.role === 'admin'" :size="16" />
            <UserIcon v-else :size="16" />
          </div>
          <div class="min-w-0 flex-1">
            <p class="flex items-center gap-1.5 text-sm font-medium text-gray-900">
              <span class="truncate">{{ user.username }}</span>
              <span v-if="user.username === authStore.username" class="shrink-0 rounded bg-gray-100 px-1.5 py-0.5 text-[10px] text-gray-500">当前账号</span>
            </p>
            <div class="mt-1.5 flex flex-wrap items-center gap-1.5">
              <span
                class="rounded px-1.5 py-0.5 text-[10px] font-medium"
                :class="user.role === 'admin' ? 'bg-indigo-50 text-indigo-600' : 'bg-blue-50 text-blue-600'"
              >
                {{ roleLabel(user.role) }}
              </span>
              <span
                v-if="user.enabled === false"
                class="rounded bg-gray-100 px-1.5 py-0.5 text-[10px] font-medium text-gray-500"
              >
                已停用
              </span>
            </div>
          </div>
          <div class="flex shrink-0 items-center gap-0.5">
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-indigo-50 hover:text-indigo-600"
              title="编辑用户"
              aria-label="编辑用户"
              data-testid="user-edit-button"
              @click="openEditModal(user)"
            >
              <Pencil :size="15" />
            </button>
            <button
              type="button"
              class="shrink-0 rounded-md p-1.5 text-gray-400 transition-colors hover:bg-red-50 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-40"
              :disabled="deletingUsername !== null || user.username === authStore.username"
              title="删除用户"
              aria-label="删除用户"
              data-testid="user-delete-button"
              @click="askDelete(user)"
            >
              <Loader2 v-if="deletingUsername === user.username" :size="15" class="animate-spin text-red-500" />
              <Trash2 v-else :size="15" />
            </button>
          </div>
        </div>
      </div>
    </template>
  </div>

  <!-- 新建 / 编辑用户弹窗 -->
  <Teleport to="body">
    <Transition
      enter-active-class="transition-opacity duration-200"
      leave-active-class="transition-opacity duration-150"
      enter-from-class="opacity-0"
      leave-to-class="opacity-0"
    >
      <div
        v-if="modalOpen"
        class="fixed inset-0 z-[10000] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
        data-user-modal
        @click.self="closeModal"
      >
        <div class="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-2 text-base font-semibold text-gray-900">
              <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-600">
                <UserPlus :size="17" />
              </div>
              {{ isEditMode ? '编辑用户' : '新建用户' }}
            </div>
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700 disabled:opacity-50"
              :disabled="saving"
              title="关闭"
              @click="closeModal"
            >
              <X :size="18" />
            </button>
          </div>

          <form class="mt-4 space-y-3" @submit.prevent="submitForm">
            <div>
              <label class="mb-1 block text-xs font-medium text-gray-700">用户名</label>
              <input
                v-model="formUsername"
                type="text"
                :disabled="isEditMode"
                placeholder="2~32 位中文、字母、数字、下划线"
                data-testid="user-username-input"
                class="h-10 w-full rounded-lg border border-gray-200 bg-white px-3 text-sm text-gray-900 placeholder-gray-400 outline-none transition focus:border-indigo-500 focus:ring-4 focus:ring-indigo-500/10 disabled:bg-gray-50 disabled:text-gray-500"
              />
            </div>
            <div>
              <label class="mb-1 block text-xs font-medium text-gray-700">
                {{ isEditMode ? '重置密码（留空则不修改）' : '密码' }}
              </label>
              <input
                v-model="formPassword"
                type="password"
                autocomplete="new-password"
                :placeholder="isEditMode ? '输入新密码可重置，至少 6 位' : '至少 6 位'"
                data-testid="user-password-input"
                class="h-10 w-full rounded-lg border border-gray-200 bg-white px-3 text-sm text-gray-900 placeholder-gray-400 outline-none transition focus:border-indigo-500 focus:ring-4 focus:ring-indigo-500/10"
              />
            </div>
            <div>
              <label class="mb-1 block text-xs font-medium text-gray-700">角色</label>
              <div class="flex gap-2">
                <button
                  type="button"
                  :disabled="editingSelf"
                  data-testid="user-role-user"
                  :class="[
                    'flex-1 rounded-lg border px-3 py-2 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60',
                    formRole === 'user'
                      ? 'border-indigo-500 bg-indigo-50 text-indigo-700'
                      : 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50',
                  ]"
                  @click="formRole = 'user'"
                >
                  普通用户
                </button>
                <button
                  type="button"
                  :disabled="editingSelf"
                  data-testid="user-role-admin"
                  :class="[
                    'flex-1 rounded-lg border px-3 py-2 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60',
                    formRole === 'admin'
                      ? 'border-indigo-500 bg-indigo-50 text-indigo-700'
                      : 'border-gray-200 bg-white text-gray-600 hover:bg-gray-50',
                  ]"
                  @click="formRole = 'admin'"
                >
                  管理员
                </button>
              </div>
              <p class="mt-1 text-[11px] leading-relaxed text-gray-400">
                管理员可使用全部知识库文档，并管理文档上传、删除与授权。
              </p>
            </div>
            <label
              v-if="isEditMode && !editingSelf"
              class="flex cursor-pointer items-center gap-2 rounded-lg border border-gray-200 bg-gray-50/60 px-3 py-2 text-xs text-gray-700"
            >
              <input
                v-model="formEnabled"
                type="checkbox"
                data-testid="user-enabled-checkbox"
                class="h-4 w-4 rounded border-gray-300 text-indigo-600 focus:ring-indigo-500"
              />
              启用该账号（取消勾选后该用户无法登录）
            </label>

            <p v-if="formError" class="text-xs text-red-600" data-testid="user-form-error">{{ formError }}</p>

            <div class="flex justify-end gap-2 pt-1">
              <button
                type="button"
                :disabled="saving"
                class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:opacity-50"
                @click="closeModal"
              >
                取消
              </button>
              <button
                type="submit"
                data-testid="user-submit"
                :disabled="saving"
                class="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Loader2 v-if="saving" :size="15" class="animate-spin" />
                {{ saving ? '保存中...' : '确定' }}
              </button>
            </div>
          </form>
        </div>
      </div>
    </Transition>
  </Teleport>

  <!-- 删除确认弹窗 -->
  <Teleport to="body">
    <Transition
      enter-active-class="transition-opacity duration-200"
      leave-active-class="transition-opacity duration-150"
      enter-from-class="opacity-0"
      leave-to-class="opacity-0"
    >
      <div
        v-if="pendingDelete"
        class="fixed inset-0 z-[10001] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
        data-user-delete-modal
        @click.self="cancelDelete"
      >
        <div class="w-full max-w-sm rounded-2xl bg-white p-5 shadow-2xl">
          <div class="flex items-start gap-3">
            <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-red-100 text-red-600">
              <Trash2 :size="18" />
            </div>
            <div class="min-w-0">
              <h3 class="text-base font-semibold text-gray-900">删除用户？</h3>
              <p class="mt-1.5 break-all text-sm leading-relaxed text-gray-500">
                将删除用户「{{ pendingDelete.username }}」，并移除该用户在知识库文档上的授权，删除后不可恢复。
              </p>
            </div>
          </div>
          <div class="mt-5 flex justify-end gap-2">
            <button
              type="button"
              :disabled="deletingUsername !== null"
              class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:opacity-50"
              @click="cancelDelete"
            >
              取消
            </button>
            <button
              type="button"
              data-testid="user-delete-confirm"
              :disabled="deletingUsername !== null"
              class="flex items-center gap-1.5 rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
              @click="confirmDelete"
            >
              <Loader2 v-if="deletingUsername !== null" :size="15" class="animate-spin" />
              {{ deletingUsername !== null ? '删除中...' : '确认删除' }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
