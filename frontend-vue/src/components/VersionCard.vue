<script setup lang="ts">
// 版本卡片 (移植自原 VersionCard.tsx)
import { RotateCcw } from 'lucide-vue-next';
import type { ProjectVersion } from '@/types';

defineProps<{
  version: ProjectVersion;
  projectName: string;
}>();
const emit = defineEmits<{ (e: 'rollback'): void }>();
</script>

<template>
  <div class="mt-3 w-full rounded-xl border border-gray-200 bg-gradient-to-br from-gray-50 to-white p-5 shadow-sm transition-all duration-200 hover:shadow-md">
    <div class="flex items-start justify-between gap-4">
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-2">
          <h3 class="truncate text-base font-semibold text-gray-900">{{ projectName }}</h3>
          <span
            v-if="version.operation"
            class="inline-flex shrink-0 items-center rounded-full bg-blue-100 px-2.5 py-0.5 text-xs font-medium text-blue-700"
          >
            {{ version.operation === 'create' ? '创建' : '编辑' }}
          </span>
        </div>
        <p class="mt-1 text-sm text-gray-500">Version {{ version.versionNumber }}</p>
        <div v-if="version.fileCount > 0" class="mt-3 text-sm font-medium text-gray-600">
          Worked with {{ version.fileCount }} files
        </div>
        <div v-if="version.changes" class="mt-2 flex items-center gap-3 text-xs font-medium">
          <span v-if="version.changes.added.length" class="text-green-600">+{{ version.changes.added.length }}</span>
          <span v-if="version.changes.deleted.length" class="text-red-600">-{{ version.changes.deleted.length }}</span>
        </div>
      </div>
      <button
        @click="emit('rollback')"
        class="flex shrink-0 items-center gap-1.5 rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 shadow-sm transition-all hover:border-gray-400 hover:bg-gray-50 active:scale-95"
        title="回滚到此版本"
      >
        <RotateCcw :size="14" /> 回滚
      </button>
    </div>
  </div>
</template>