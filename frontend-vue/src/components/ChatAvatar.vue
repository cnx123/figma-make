<script setup lang="ts">
// 聊天头像: 圆形相框 (白描边)
// - user: 与右上角用户菜单同一个头像 —— indigo→purple 渐变 + 字母 U
// - assistant: 深色渐变 + 星芒图标, 作为 AI 回答头像
import { computed } from 'vue';
import { Sparkles } from 'lucide-vue-next';

const props = withDefaults(
  defineProps<{
    role: 'user' | 'assistant';
    src?: string | null;
    size?: number;
  }>(),
  { src: null, size: 32 },
);

const isUser = computed(() => props.role === 'user');
const label = computed(() => (isUser.value ? '我' : 'AI 助手'));
const frame = computed(() =>
  isUser.value
    ? 'bg-gradient-to-br from-indigo-400 to-purple-500'
    : 'bg-gradient-to-br from-slate-700 to-slate-900',
);
const textSize = computed(() => (props.size >= 32 ? 'text-sm' : 'text-xs'));
</script>

<template>
  <span
    class="inline-flex shrink-0 select-none items-center justify-center rounded-full font-semibold text-white ring-2 ring-white shadow-sm"
    :class="[frame, textSize]"
    :style="{ width: `${size}px`, height: `${size}px` }"
    :title="label"
    :aria-label="label"
  >
    <img v-if="src" :src="src" :alt="label" class="h-full w-full rounded-full object-cover" />
    <template v-else-if="isUser">U</template>
    <Sparkles v-else :style="{ width: `${Math.round(size * 0.5)}px`, height: `${Math.round(size * 0.5)}px` }" />
  </span>
</template>
