<script setup lang="ts">
// 构建加载动画 (移植自原 BuildingLoadingOverlay.tsx)
</script>

<template>
  <div class="absolute inset-0 z-50 flex items-center justify-center bg-gradient-to-br from-gray-50 via-blue-50 to-slate-100">
    <div class="flex w-[320px] flex-col items-start font-mono text-sm">
      <div class="flex w-full items-center gap-2 rounded-t-lg border border-b-0 border-gray-200 bg-gray-100 px-4 py-2">
        <div class="h-3 w-3 rounded-full bg-[#ff5f56]" />
        <div class="h-3 w-3 rounded-full bg-[#ffbd2e]" />
        <div class="h-3 w-3 rounded-full bg-[#27c93f]" />
        <span class="ml-2 text-xs text-gray-500">building...</span>
      </div>
      <div class="min-h-[140px] w-full rounded-b-lg border border-t-0 border-gray-200 bg-white p-4 shadow-sm">
        <div class="mb-1 text-gray-600">
          <span class="text-green-600">➜</span> <span class="text-blue-600">npm</span> run build
        </div>
        <div class="mb-1 text-gray-500" style="animation: fadeIn 0.3s ease-out 0.4s both">
          <span class="text-amber-500">⚡</span> Compiling modules...
        </div>
        <div class="mb-1 flex items-center gap-2" style="animation: fadeIn 0.3s ease-out 0.8s both">
          <span class="text-gray-400">[</span>
          <div class="h-1.5 w-32 overflow-hidden rounded bg-gray-200">
            <div class="h-full rounded bg-green-500" style="animation: progressBar 2s ease-in-out infinite" />
          </div>
          <span class="text-gray-400">]</span>
        </div>
        <div class="flex items-center" style="animation: fadeIn 0.3s ease-out 1.2s both">
          <span class="text-green-600">➜</span>
          <span class="ml-2 h-4 w-2 bg-gray-500" style="animation: blink 1s step-end infinite" />
        </div>
      </div>
    </div>
  </div>
</template>