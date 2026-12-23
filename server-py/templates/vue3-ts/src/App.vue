<script setup lang="ts">
import { ref, onErrorCaptured } from 'vue';
import { RouterView } from 'vue-router';

const hasError = ref(false);
const errorMessage = ref('');

onErrorCaptured((err) => {
  hasError.value = true;
  errorMessage.value = err instanceof Error ? err.message : String(err);
  return false;
});

const reload = () => window.location.reload();
const goHome = () => {
  hasError.value = false;
  window.location.hash = '#/';
  window.location.reload();
};
</script>

<template>
  <div v-if="hasError" class="min-h-screen flex items-center justify-center bg-gray-50 p-4">
    <div class="max-w-md w-full bg-white rounded-lg shadow-lg p-6 text-center">
      <div class="text-5xl mb-4">😵</div>
      <h2 class="text-xl font-semibold text-gray-800 mb-2">应用遇到了问题</h2>
      <p class="text-gray-600 mb-4 text-sm">{{ errorMessage || '未知错误' }}</p>
      <div class="flex gap-3 justify-center">
        <button @click="reload" class="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition-colors">刷新页面</button>
        <button @click="goHome" class="px-4 py-2 bg-gray-200 text-gray-700 rounded-lg hover:bg-gray-300 transition-colors">返回首页</button>
      </div>
    </div>
  </div>
  <RouterView v-else />
</template>