// Sandpack Store (Pinia 移植自原 zustand sandpackStore)
import { defineStore } from 'pinia';
import type { SandpackFiles, ViewMode } from '@/types';

export const useSandpackStore = defineStore('sandpack', {
  state: () => ({
    viewMode: 'preview' as ViewMode,
    generatedFiles: null as SandpackFiles | null,
    templateFiles: {} as SandpackFiles,
    isAssembling: false,
    remountSignal: 0,
  }),
  actions: {
    setViewMode(mode: ViewMode) {
      this.viewMode = mode;
    },
    setGeneratedFiles(files: Record<string, string>) {
      const converted: SandpackFiles = {};
      for (const [path, code] of Object.entries(files)) {
        converted[path] = { code };
      }
      this.generatedFiles = converted;
    },
    clearGeneratedFiles() {
      this.generatedFiles = null;
    },
    setTemplateFiles(files: SandpackFiles) {
      this.templateFiles = files;
    },
    setIsAssembling(value: boolean) {
      this.isAssembling = value;
    },
    requestRemount() {
      this.remountSignal += 1;
    },
  },
});