<script setup lang="ts">
// 预览工具栏: 仅保留代码模式下的「下载代码」(删除项目 / 全屏已移到顶部 Header 与预览/代码同一行)
import { ref } from 'vue';
import { storeToRefs } from 'pinia';
import { Download } from 'lucide-vue-next';
import { toast } from 'vue-sonner';
import { useSandpackStore } from '@/stores/sandpack';
import { downloadGeneratedCode } from '@/lib/downloadCode';

const sandpackStore = useSandpackStore();
const { generatedFiles, templateFiles, viewMode } = storeToRefs(sandpackStore);
const isDownloading = ref(false);

async function handleDownload() {
  const hasFiles = generatedFiles.value || Object.keys(templateFiles.value).length > 0;
  if (!hasFiles) {
    toast.error('暂无可下载的代码');
    return;
  }
  isDownloading.value = true;
  try {
    const filesToDownload = generatedFiles.value ?? templateFiles.value;
    await downloadGeneratedCode(filesToDownload, templateFiles.value);
    toast.success('代码下载成功');
  } catch (error) {
    console.error('下载失败:', error);
    toast.error('下载失败，请重试');
  } finally {
    isDownloading.value = false;
  }
}
</script>

<template>
  <div class="flex items-center gap-2">
    <button
      v-if="viewMode === 'code'"
      type="button"
      :disabled="isDownloading"
      @click="handleDownload"
      class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-3 py-1.5 text-xs font-medium text-gray-700 shadow-sm hover:bg-gray-50 hover:text-gray-900 disabled:cursor-not-allowed disabled:opacity-50"
      title="下载代码"
    >
      <Download class="h-3.5 w-3.5" />
      {{ isDownloading ? '下载中...' : '下载代码' }}
    </button>
  </div>
</template>