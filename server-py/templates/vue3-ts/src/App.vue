<script setup lang="ts">
import { ref, watch, onErrorCaptured, onBeforeUnmount } from 'vue';
import { RouterView, useRoute } from 'vue-router';

const route = useRoute();
const hasError = ref(false);
const errorMessage = ref('');
const retryKey = ref(0);

// 热更新/编辑过程中如果出现瞬时渲染错误，自动重试恢复；持续错误重试耗尽后保留错误页
const AUTO_RETRY_LIMIT = 2;
let autoRetryCount = 0;
let retryTimer: ReturnType<typeof setTimeout> | null = null;

const clearTimer = () => {
  if (retryTimer !== null) {
    clearTimeout(retryTimer);
    retryTimer = null;
  }
};

const clearError = () => {
  clearTimer();
  hasError.value = false;
  errorMessage.value = '';
};

const retry = () => {
  clearError();
  retryKey.value += 1;
};

onErrorCaptured((err) => {
  hasError.value = true;
  errorMessage.value = err instanceof Error ? err.message : String(err);
  if (autoRetryCount < AUTO_RETRY_LIMIT) {
    autoRetryCount += 1;
    clearTimer();
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (hasError.value) retry();
    }, 900);
  }
  return false;
});

const manualRetry = () => {
  autoRetryCount = 0;
  retry();
};
const reload = () => window.location.reload();
const goHome = () => {
  autoRetryCount = 0;
  clearError();
  window.location.hash = '#/';
  retryKey.value += 1;
};

// 路由切换后自动恢复；避免某次页面错误把整个应用永久锁在错误页
watch(
  () => route.fullPath,
  () => {
    autoRetryCount = 0;
    if (hasError.value) retry();
  }
);

onBeforeUnmount(clearTimer);
</script>

<template>
  <div v-if="hasError" class="min-h-screen flex items-center justify-center bg-gray-50 p-4">
    <div class="max-w-md w-full bg-white rounded-lg shadow-lg p-6 text-center">
      <div class="text-5xl mb-4">😵</div>
      <h2 class="text-xl font-semibold text-gray-800 mb-2">应用遇到了问题</h2>
      <p class="text-gray-600 mb-4 text-sm">{{ errorMessage || '未知错误' }}</p>
      <div class="flex gap-3 justify-center">
        <button @click="manualRetry" class="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition-colors">重试</button>
        <button @click="reload" class="px-4 py-2 bg-white text-gray-700 border border-gray-200 rounded-lg hover:bg-gray-50 transition-colors">刷新页面</button>
        <button @click="goHome" class="px-4 py-2 bg-gray-200 text-gray-700 rounded-lg hover:bg-gray-300 transition-colors">返回首页</button>
      </div>
    </div>
  </div>
  <RouterView v-else :key="retryKey" />
</template>