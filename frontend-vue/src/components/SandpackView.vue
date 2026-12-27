<script setup lang="ts">
// Sandpack 预览 (移植自原 SandpackView.tsx, react-ts -> vue-ts)
// vue-ts 模板走浏览器本地打包器 (vue-cli 环境), 不依赖 CodeSandbox 云端 Nodebox
import { ref, computed, watch, onMounted } from 'vue';
import { storeToRefs } from 'pinia';
import { SandpackProvider, SandpackLayout } from 'sandpack-vue3';
import { useSandpackStore } from '@/stores/sandpack';
import { fetchTemplateFiles } from '@/services/api';
import BuildingLoadingOverlay from '@/components/BuildingLoadingOverlay.vue';
import SandpackContent from '@/components/SandpackContent';

const sandpackStore = useSandpackStore();
const { generatedFiles, isAssembling, remountSignal } = storeToRefs(sandpackStore);

const loading = ref(true);
const sandpackKey = ref('template');

onMounted(async () => {
  try {
    const template = await fetchTemplateFiles();
    sandpackStore.setTemplateFiles(template);
  } catch (err) {
    console.error('加载模板失败:', err);
  } finally {
    loading.value = false;
  }
});

const files = computed(() => {
  let result: Record<string, { code: string }>;
  if (!generatedFiles.value) {
    result = { ...sandpackStore.templateFiles };
  } else {
    const merged = { ...sandpackStore.templateFiles, ...generatedFiles.value };
    const generatedPaths = Object.keys(generatedFiles.value);
    // 已生成项目自带的 Welcome.vue (例如生成中断时保留的模板页) 不能被误删:
    // 只有「生成了其它页面且没有自带 Welcome.vue」时, 才剔除模板欢迎页,
    // 否则 router.ts 仍 import './pages/Welcome.vue' 会报 Could not find module
    const hasOwnWelcome = generatedPaths.includes('/src/pages/Welcome.vue');
    const hasOtherPages = generatedPaths.some(
      (p) => p.startsWith('/src/pages/') && p !== '/src/pages/Welcome.vue',
    );
    if (!hasOwnWelcome && hasOtherPages) delete merged['/src/pages/Welcome.vue'];
    result = merged;
  }
  // 预览的 index.html 去掉外网 Tailwind CDN 脚本: 改由 options.externalResources 注入本地同源脚本
  // (本地脚本已去掉 console.warn 的生产环境提示, 避免控制台刷警告且不依赖外网)
  const html = result['/index.html'];
  if (html && html.code.includes('cdn.tailwindcss.com')) {
    result = {
      ...result,
      '/index.html': {
        ...html,
        code: html.code.replace(/\s*<script\s+src=["']https:\/\/cdn\.tailwindcss\.com["']\s*><\/script>/g, ''),
      },
    };
  }
  return result;
});

const options = {
  // 本地同源托管 Tailwind Play CDN 脚本 (见 vite-plugin-sandpack-local.ts)
  externalResources: [`${window.location.origin}/sandpack/tailwind.js`],
  // 沙箱运行时改为同源本地托管 (见 vite-plugin-sandpack-local.ts),
  // 避免每次编译都从 unpkg/cdnjs 拉取 typescript.js 失败导致预览报错
  bundlerURL: `${window.location.origin}/sandpack/`,
  activeFile: '/src/App.vue',
  visibleFiles: ['/src/App.vue', '/src/main.ts', '/src/router.ts', '/src/styles.css'],
  recompileMode: 'immediate' as const,
  recompileDelay: 300,
};

// 文件集缩小 (回滚) 或依赖集变化时强制重挂载; 正常生成走增量 updateFile (见 SandpackContent)
// 依赖集变化必须重挂载: Sandpack 仅在 bundler 状态为 done 时推送更新,
// 新增依赖的 CDN 拉取若卡住会导致后续所有增量更新被丢弃
const depsKey = (files: Record<string, { code: string }> | null) => {
  try {
    const deps = JSON.parse(files?.['/package.json']?.code || '{}').dependencies || {};
    return Object.keys(deps).sort().join(',');
  } catch {
    return '';
  }
};
let prevGeneratedPaths: string[] = [];
let prevDepsKey = '';
watch(generatedFiles, (newFiles) => {
  const newPaths = newFiles ? Object.keys(newFiles) : [];
  const removed = prevGeneratedPaths.some((p) => !newPaths.includes(p));
  const newDepsKey = depsKey(newFiles);
  const depsChanged = prevDepsKey !== '' && newDepsKey !== prevDepsKey;
  if (removed || depsChanged) sandpackKey.value = `generated-${Date.now()}`;
  prevGeneratedPaths = newPaths;
  prevDepsKey = newDepsKey;
});

// 看门狗触发的兜底重挂载 (增量更新后 bundler 长时间未 done)
watch(remountSignal, () => {
  sandpackKey.value = `generated-${Date.now()}`;
});
</script>

<template>
  <div v-if="loading" class="flex h-full w-full items-center justify-center bg-gray-50 text-gray-500">
    正在加载 Vue 3 模板...
  </div>
  <SandpackProvider
    v-else
    :key="sandpackKey"
    template="vue-ts"
    theme="light"
    :files="files"
    :options="options"
    :style="{ height: '100%', width: '100%' }"
  >
    <div class="sandpack-wrapper relative h-full w-full border-none">
      <BuildingLoadingOverlay v-if="isAssembling" />
      <SandpackLayout :style="{ height: '100%', border: 'none', borderRadius: '0' }">
        <SandpackContent />
      </SandpackLayout>
    </div>
  </SandpackProvider>
</template>