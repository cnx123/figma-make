// Sandpack 内容区 (Provider 上下文内): 预览 / 代码编辑器 / 文件树
// 增量更新: sandpack.updateFile 触发 Vite HMR
import { defineComponent, h, ref, watch, onMounted, onBeforeUnmount } from 'vue';
import { storeToRefs } from 'pinia';
import {
  SandpackPreview,
  SandpackCodeEditor,
  SandpackFileExplorer,
  useSandpack,
} from 'sandpack-vue3';
import { ChevronLeft, ChevronRight } from 'lucide-vue-next';
import { useSandpackStore } from '@/stores/sandpack';

export default defineComponent({
  name: 'SandpackContent',
  setup() {
    const store = useSandpackStore();
    const { viewMode, generatedFiles, isAssembling } = storeToRefs(store);
    const { sandpack } = useSandpack();
    const isFileTreeOpen = ref(true);

    // 增量更新生成的文件 -> Vite HMR
    // 看门狗: Sandpack 仅在 bundler 状态为 done 时推送更新, 若增量更新后
    // bundler 长时间卡在 installing-dependencies/transpiling, 强制重挂载兜底
    let watchdogId: number | undefined;
    const scheduleWatchdog = () => {
      if (watchdogId) window.clearTimeout(watchdogId);
      watchdogId = window.setTimeout(() => {
        const clients = Object.values(sandpack.clients || {}) as Array<{ status?: string }>;
        const stuck = clients.length > 0 && clients.some((c) => c.status !== 'done');
        if (stuck) store.requestRemount();
      }, 8000);
    };
    watch(
      generatedFiles,
      (newFiles) => {
        if (!newFiles) return;
        for (const [path, file] of Object.entries(newFiles)) {
          sandpack.updateFile(path, file.code);
        }
        scheduleWatchdog();
      },
      { deep: true },
    );

    // 预览 iframe 加载完成后关闭组装 loading
    let intervalId: number | undefined;
    let notified = false;
    const notifyReady = () => {
      if (notified) return;
      notified = true;
      if (store.isAssembling) store.setIsAssembling(false);
    };
    const tryAttach = () => {
      const iframe = document.querySelector<HTMLIFrameElement>('.sp-preview-iframe');
      if (!iframe) return false;
      try {
        if (iframe.contentDocument?.readyState === 'complete') {
          notifyReady();
          return true;
        }
      } catch {
        /* 跨域时等待 load 事件 */
      }
      iframe.addEventListener('load', notifyReady, { once: true });
      return true;
    };
    onMounted(() => {
      if (!tryAttach()) {
        intervalId = window.setInterval(() => {
          if (tryAttach() && intervalId) window.clearInterval(intervalId);
        }, 200);
      }
    });
    onBeforeUnmount(() => {
      if (intervalId) window.clearInterval(intervalId);
      if (watchdogId) window.clearTimeout(watchdogId);
    });
    watch(isAssembling, (v) => {
      if (v) notified = false;
    });

    // 限制 tab 数量
    const MAX_TABS = 4;
    watch(
      () => [sandpack.visibleFiles, sandpack.activeFile] as const,
      () => {
        const visible = sandpack.visibleFiles ?? [];
        if (visible.length > MAX_TABS) {
          const fileToClose = visible.find((f: string) => f !== sandpack.activeFile);
          if (fileToClose) sandpack.closeFile(fileToClose);
        }
      },
      { deep: true },
    );

    return () =>
      h('div', { class: 'relative h-full w-full bg-white' }, [
        h('div', { class: viewMode.value === 'preview' ? 'h-full' : 'hidden' }, [
          h(SandpackPreview, {
            style: { height: '100%' },
            showOpenInCodeSandbox: false,
            showRefreshButton: true,
            // 沙箱运行时由同源本地托管在 /sandpack/ (见 vite-plugin-sandpack-local.ts),
            // SandpackPreview 默认 startRoute 为 "/", 会把 iframe 指向站点根路径(页面自身), 这里显式修正
            startRoute: '/sandpack/',
          }),
        ]),
        h('div', { class: viewMode.value === 'code' ? 'h-full' : 'hidden' }, [
          h('div', { class: 'relative flex h-full w-full overflow-hidden' }, [
            h(
              'div',
              {
                class: `relative flex-shrink-0 h-full flex-col border-r border-gray-200 overflow-hidden transition-all duration-300 ease-in-out ${
                  isFileTreeOpen.value ? 'w-[200px]' : 'w-0 border-none'
                }`,
              },
              [
                h(
                  'div',
                  {
                    class: `h-full w-full overflow-y-auto transition-opacity duration-300 ${
                      isFileTreeOpen.value ? 'opacity-100' : 'opacity-0'
                    }`,
                  },
                  [h(SandpackFileExplorer, { style: { height: 'auto', width: '100%' } })],
                ),
              ],
            ),
            h('div', { class: 'relative flex-1 h-full min-w-0 overflow-hidden' }, [
              h(SandpackCodeEditor, {
                style: { height: '100%', width: '100%' },
                showTabs: true,
                showLineNumbers: true,
                showInlineErrors: true,
                wrapContent: true,
                closableTabs: true,
              }),
            ]),
            h(
              'button',
              {
                type: 'button',
                class: `absolute top-7 z-20 flex h-6 w-6 items-center justify-center border border-gray-200 bg-white text-gray-500 shadow-sm hover:text-gray-700 transition-all duration-300 ${
                  isFileTreeOpen.value ? 'rounded-full' : 'rounded-r-full rounded-l-none border-l-0'
                }`,
                style: {
                  left: isFileTreeOpen.value ? '200px' : '0',
                  transform: isFileTreeOpen.value ? 'translateX(-50%)' : 'translateX(0)',
                },
                onClick: () => (isFileTreeOpen.value = !isFileTreeOpen.value),
              },
              [h(isFileTreeOpen.value ? ChevronLeft : ChevronRight, { size: 14 })],
            ),
          ]),
        ]),
      ]);
  },
});