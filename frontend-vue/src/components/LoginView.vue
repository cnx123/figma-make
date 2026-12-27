<script setup lang="ts">
// 登录首页: 未登录时展示, 账号 admin / 密码 123456
import { ref, onMounted } from 'vue';
import { toast } from 'vue-sonner';
import { Sparkles, User, Lock, Eye, EyeOff, AlertCircle, Loader2 } from 'lucide-vue-next';
import { useAuthStore } from '@/stores/auth';

const authStore = useAuthStore();

const username = ref('');
const password = ref('');
const showPassword = ref(false);
const errorMessage = ref('');
const submitting = ref(false);
const usernameInput = ref<HTMLInputElement | null>(null);

onMounted(() => {
  usernameInput.value?.focus();
});

function clearError() {
  if (errorMessage.value) errorMessage.value = '';
}

async function handleSubmit() {
  if (submitting.value) return;
  errorMessage.value = '';
  submitting.value = true;
  // 短暂延迟让登录按钮有明确的过渡反馈
  await new Promise((resolve) => setTimeout(resolve, 300));
  const result = authStore.login(username.value, password.value);
  submitting.value = false;
  if (!result.ok) {
    errorMessage.value = result.error || '登录失败，请重试';
    return;
  }
  toast.success('登录成功');
}
</script>

<template>
  <div class="relative flex min-h-screen w-screen items-center justify-center overflow-hidden bg-gradient-to-br from-indigo-50 via-slate-50 to-purple-100 px-4">
    <!-- 背景装饰 -->
    <div class="pointer-events-none absolute -left-24 -top-24 h-80 w-80 rounded-full bg-indigo-300/30 blur-3xl" />
    <div class="pointer-events-none absolute -bottom-28 -right-20 h-96 w-96 rounded-full bg-purple-300/30 blur-3xl" />
    <div class="pointer-events-none absolute left-1/2 top-1/3 h-64 w-64 -translate-x-1/2 rounded-full bg-sky-200/30 blur-3xl" />

    <div class="relative w-full max-w-[420px]">
      <!-- 品牌区 -->
      <div class="mb-6 flex flex-col items-center text-center">
        <div class="flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-indigo-500 to-purple-600 shadow-lg shadow-indigo-500/25">
          <Sparkles :size="28" class="text-white" />
        </div>
        <h1 class="mt-4 text-2xl font-bold tracking-tight text-gray-900">Figma make</h1>
      </div>

      <!-- 登录卡片 -->
      <div class="rounded-2xl border border-white/70 bg-white/90 p-8 shadow-xl shadow-indigo-900/5 backdrop-blur">
        <form class="space-y-4" @submit.prevent="handleSubmit">
          <!-- 用户名 -->
          <div>
            <label for="login-username" class="mb-1.5 block text-sm font-medium text-gray-700">用户名</label>
            <div class="relative">
              <span class="pointer-events-none absolute inset-y-0 left-0 flex items-center pl-3 text-gray-400">
                <User :size="16" />
              </span>
              <input
                id="login-username"
                ref="usernameInput"
                v-model="username"
                type="text"
                name="username"
                autocomplete="username"
                placeholder="请输入用户名"
                class="h-11 w-full rounded-lg border border-gray-200 bg-white pl-9 pr-3 text-sm text-gray-900 placeholder-gray-400 outline-none transition focus:border-indigo-500 focus:ring-4 focus:ring-indigo-500/10"
                data-testid="login-username"
                @input="clearError"
              />
            </div>
          </div>

          <!-- 密码 -->
          <div>
            <label for="login-password" class="mb-1.5 block text-sm font-medium text-gray-700">密码</label>
            <div class="relative">
              <span class="pointer-events-none absolute inset-y-0 left-0 flex items-center pl-3 text-gray-400">
                <Lock :size="16" />
              </span>
              <input
                id="login-password"
                v-model="password"
                :type="showPassword ? 'text' : 'password'"
                name="password"
                autocomplete="current-password"
                placeholder="请输入密码"
                class="h-11 w-full rounded-lg border border-gray-200 bg-white pl-9 pr-11 text-sm text-gray-900 placeholder-gray-400 outline-none transition focus:border-indigo-500 focus:ring-4 focus:ring-indigo-500/10"
                data-testid="login-password"
                @input="clearError"
              />
              <button
                type="button"
                class="absolute inset-y-0 right-0 flex items-center pr-3 text-gray-400 transition hover:text-gray-600"
                :title="showPassword ? '隐藏密码' : '显示密码'"
                :aria-label="showPassword ? '隐藏密码' : '显示密码'"
                @click="showPassword = !showPassword"
              >
                <EyeOff v-if="showPassword" :size="16" />
                <Eye v-else :size="16" />
              </button>
            </div>
          </div>

          <!-- 错误提示 -->
          <div
            v-if="errorMessage"
            class="flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-3 py-2.5 text-sm text-red-600"
            role="alert"
            data-testid="login-error"
          >
            <AlertCircle :size="16" class="mt-0.5 shrink-0" />
            <span>{{ errorMessage }}</span>
          </div>

          <!-- 登录按钮 -->
          <button
            type="submit"
            :disabled="submitting"
            data-testid="login-submit"
            class="flex h-11 w-full items-center justify-center gap-2 rounded-lg bg-gradient-to-r from-indigo-600 to-purple-600 text-sm font-semibold text-white shadow-md shadow-indigo-500/25 transition hover:from-indigo-700 hover:to-purple-700 active:scale-[0.99] disabled:cursor-not-allowed disabled:opacity-70"
          >
            <Loader2 v-if="submitting" :size="16" class="animate-spin" />
            <span>{{ submitting ? '登录中...' : '登 录' }}</span>
          </button>
        </form>
      </div>
    </div>
  </div>
</template>