<script setup lang="ts">
// 思维链 (移植自原 ThoughtChain.tsx)
import { storeToRefs } from 'pinia';
import {
  CheckCircle2, Circle, Loader2, AlertCircle, Layers,
  ChevronDown, ChevronRight, Archive,
} from 'lucide-vue-next';
import { useChatStore } from '@/stores/chat';
import type { ThoughtItem } from '@/types';

defineProps<{ thoughts: ThoughtItem[] }>();

const chatStore = useChatStore();
const { currentFlow } = storeToRefs(chatStore);
</script>

<template>
  <div v-if="thoughts.length" class="flex max-w-full flex-col gap-3 rounded-lg border border-gray-100 bg-gray-50/50 p-3">
    <!-- 流程类型标识 -->
    <div v-if="currentFlow" class="flex items-center gap-2 text-xs text-gray-500">
      <span v-if="currentFlow === 'mcp'" class="rounded bg-blue-50 px-2 py-0.5 text-blue-600">🖼️ MCP 流程 (设计稿解析 + DeepSeek)</span>
      <span v-else class="rounded bg-gray-100 px-2 py-0.5 text-gray-600">📝 标准流程 (Vue 3)</span>
    </div>

    <div v-for="(thought, index) in thoughts" :key="thought.key">
      <div class="flex items-start gap-3">
        <div class="relative mt-0.5">
          <Archive v-if="thought.type === 'history'" class="h-4 w-4 text-gray-500" />
          <Layers v-else-if="thought.type === 'phase'" class="h-4 w-4 text-purple-500" />
          <template v-else>
            <CheckCircle2 v-if="thought.status === 'success'" class="h-4 w-4 text-green-500" />
            <Loader2 v-else-if="thought.status === 'pending'" class="h-4 w-4 animate-spin text-blue-500" />
            <AlertCircle v-else-if="thought.status === 'error'" class="h-4 w-4 text-red-500" />
            <Circle v-else class="h-4 w-4 text-gray-300" />
          </template>
          <div
            v-if="index !== thoughts.length - 1"
            class="absolute left-2 top-5 -z-10 w-px bg-gray-200"
            style="height: calc(100% + 4px)"
          />
        </div>

        <div class="flex flex-1 flex-col gap-1">
          <!-- 历史记录 -->
          <template v-if="thought.type === 'history'">
            <div
              class="-mx-2 flex cursor-pointer items-center gap-2 rounded px-2 py-1 transition-colors hover:bg-gray-50"
              @click="chatStore.toggleHistoryExpansion(thought.key)"
            >
              <ChevronDown v-if="thought.expanded" class="h-4 w-4 shrink-0 text-gray-600" />
              <ChevronRight v-else class="h-4 w-4 shrink-0 text-gray-600" />
              <span class="text-sm font-semibold text-gray-700">{{ thought.title }}</span>
              <span class="rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-600">
                {{ thought.historyThoughts?.length || 0 }} 项
              </span>
            </div>
            <span class="ml-6 text-xs text-gray-500">{{ thought.description }}</span>
            <div v-if="thought.expanded && thought.historyThoughts" class="ml-6 mt-2 space-y-2 border-l-2 border-gray-200 pl-3">
              <div v-for="ht in thought.historyThoughts" :key="ht.key" class="flex flex-col gap-0.5">
                <div v-if="ht.type === 'phase'" class="flex items-center gap-2">
                  <Layers class="h-3 w-3 shrink-0 text-purple-400" />
                  <span class="text-xs font-medium text-purple-600">{{ ht.title }}</span>
                  <span class="text-xs text-purple-500">{{ ht.nodeCount }} 步骤</span>
                </div>
                <template v-else>
                  <div class="flex items-center gap-2">
                    <CheckCircle2 class="h-3 w-3 shrink-0 text-green-500" />
                    <span class="text-xs font-medium text-gray-700">{{ ht.title }}</span>
                  </div>
                  <span v-if="ht.description" class="ml-5 text-xs text-gray-500">{{ ht.description }}</span>
                </template>
              </div>
            </div>
          </template>

          <!-- 阶段 -->
          <template v-else-if="thought.type === 'phase'">
            <div
              class="-mx-2 flex cursor-pointer items-center gap-2 rounded px-2 py-1 transition-colors hover:bg-purple-50"
              @click="chatStore.togglePhaseExpansion(thought.key)"
            >
              <ChevronDown v-if="thought.expanded" class="h-4 w-4 shrink-0 text-purple-600" />
              <ChevronRight v-else class="h-4 w-4 shrink-0 text-purple-600" />
              <span class="text-sm font-semibold text-purple-700">{{ thought.title }}</span>
              <span class="rounded-full bg-purple-100 px-2 py-0.5 text-xs text-purple-600">
                {{ thought.nodeCount }} 步骤
              </span>
            </div>
            <span class="ml-6 text-xs text-gray-600">{{ thought.description }}</span>
            <div v-if="thought.expanded && thought.nodeDetails" class="ml-6 mt-2 space-y-2 border-l-2 border-purple-200 pl-3">
              <div v-for="node in thought.nodeDetails" :key="node.key" class="flex flex-col gap-0.5">
                <div class="flex items-center gap-2">
                  <CheckCircle2 v-if="node.status === 'success'" class="h-3 w-3 shrink-0 text-green-500" />
                  <Loader2 v-else-if="node.status === 'pending'" class="h-3 w-3 shrink-0 animate-spin text-blue-500" />
                  <AlertCircle v-else-if="node.status === 'error'" class="h-3 w-3 shrink-0 text-red-500" />
                  <Circle v-else class="h-3 w-3 shrink-0 text-gray-300" />
                  <span class="text-xs font-medium text-gray-700">{{ node.title }}</span>
                </div>
                <span v-if="node.description" class="ml-5 text-xs text-gray-500">{{ node.description }}</span>
              </div>
            </div>
          </template>

          <!-- 普通节点 -->
          <template v-else>
            <span :class="['text-sm font-medium', thought.status === 'pending' ? 'text-blue-600' : 'text-gray-700']">
              {{ thought.title }}
            </span>
            <span v-if="thought.description" class="text-xs leading-tight text-gray-500">{{ thought.description }}</span>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>