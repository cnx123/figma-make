// 历史对话列表 Store: 列表数据 + 抽屉开关 / 加载态
import { defineStore } from 'pinia';
import type { ConversationSummary } from '@/types';

export const useHistoryStore = defineStore('history', {
  state: () => ({
    items: [] as ConversationSummary[],
    loading: false,
    loadingId: null as string | null,
    deletingId: null as string | null,
    drawerOpen: false,
  }),
  actions: {
    setItems(items: ConversationSummary[]) {
      this.items = items;
    },
    upsert(item: ConversationSummary) {
      const idx = this.items.findIndex((i) => i.id === item.id);
      if (idx >= 0) this.items.splice(idx, 1, item);
      else this.items.unshift(item);
      this.items.sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
    },
    openDrawer() {
      this.drawerOpen = true;
    },
    closeDrawer() {
      this.drawerOpen = false;
    },
  },
});