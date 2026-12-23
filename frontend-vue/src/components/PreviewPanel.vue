<script setup lang="ts">
// 预览面板容器
import PreviewToolbar from '@/components/PreviewToolbar.vue';

defineProps<{ layoutMode: 'split' | 'preview-only' }>();
</script>

<template>
  <section class="relative h-full w-full overflow-hidden bg-gray-50">
    <div class="h-full w-full">
      <div class="relative h-full w-full overflow-hidden rounded-xl border border-gray-200 bg-white shadow-sm">
        <div class="absolute right-3 top-1.5 z-10">
          <PreviewToolbar />
        </div>
        <slot />
      </div>
    </div>
  </section>
</template>