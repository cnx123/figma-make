<script setup lang="ts">
import { ref, onMounted } from 'vue';
import { Sparkles, Loader2 } from 'lucide-vue-next';

const loading = ref(true);
onMounted(() => {
  setTimeout(() => (loading.value = false), 800);
});
</script>

<template>
  <div v-if="loading" class="h-screen w-full flex flex-col items-center justify-center bg-gray-50">
    <Loader2 class="h-8 w-8 text-blue-600 animate-spin mb-4" />
    <p class="text-gray-500 text-sm font-medium">初始化环境...</p>
  </div>
  <div v-else class="h-screen w-full bg-gradient-to-br from-blue-50 to-indigo-100 flex flex-col items-center justify-center p-4">
    <div class="text-center max-w-lg">
      <div class="bg-white p-4 rounded-full shadow-xl inline-block mb-6">
        <Sparkles class="h-10 w-10 text-indigo-600" />
      </div>
      <h1 class="text-4xl font-extrabold text-gray-900 mb-4 tracking-tight">开始你的创作</h1>
      <p class="text-lg text-gray-600 mb-8 leading-relaxed">
        在左侧对话框描述你的想法（例如：“做一个看板应用”），AI 将为你实时生成 Vue 3 代码。
      </p>
    </div>
  </div>
</template>