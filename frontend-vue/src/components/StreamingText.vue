<script setup lang="ts">
// 流式打字效果: 逐字显示 AI 回复, 模拟大模型流式输出的观感
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';

const props = withDefaults(
  defineProps<{
    content: string;
    animate?: boolean;
    /** 每个 tick 的间隔(ms), 默认 20ms 左右一个字符/小批次 */
    speed?: number;
  }>(),
  { animate: false, speed: 20 },
);

const emit = defineEmits<{
  (e: 'done'): void;
  (e: 'tick'): void;
}>();

const reduceMotion =
  typeof window !== 'undefined' &&
  typeof window.matchMedia === 'function' &&
  window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const chars = computed(() => Array.from(props.content || ''));
const visibleCount = ref(props.animate && !reduceMotion ? 0 : chars.value.length);
let timer: ReturnType<typeof setTimeout> | null = null;

const isTyping = computed(() => props.animate && visibleCount.value < chars.value.length);
const visibleText = computed(() => chars.value.slice(0, visibleCount.value).join(''));
const showCaret = computed(() => props.animate && !reduceMotion && visibleCount.value > 0 && isTyping.value);

function stopTimer() {
  if (timer !== null) {
    clearTimeout(timer);
    timer = null;
  }
}

function step() {
  timer = null;
  const total = chars.value.length;
  if (!props.animate || reduceMotion) {
    visibleCount.value = total;
    emit('done');
    return;
  }
  if (visibleCount.value >= total) {
    emit('done');
    return;
  }
  // 长文本自动加快批次, 让整段打字时长控制在 3 秒左右
  const batch = Math.max(1, Math.ceil(total / 150));
  visibleCount.value = Math.min(total, visibleCount.value + batch);
  emit('tick');
  if (visibleCount.value >= total) {
    emit('done');
    return;
  }
  timer = setTimeout(step, props.speed);
}

function startFromScratch() {
  stopTimer();
  if (!props.content) {
    visibleCount.value = 0;
    return;
  }
  if (!props.animate || reduceMotion) {
    visibleCount.value = chars.value.length;
    return;
  }
  visibleCount.value = 0;
  timer = setTimeout(step, 30);
}

function continueTyping() {
  if (timer !== null) return; // 已经在打字中, 新内容追加后会自动接着打
  if (!props.animate || reduceMotion || visibleCount.value >= chars.value.length) return;
  timer = setTimeout(step, props.speed);
}

onMounted(() => {
  if (props.animate && !reduceMotion) {
    if (!props.content) {
      visibleCount.value = 0;
      return;
    }
    startFromScratch();
  } else {
    visibleCount.value = chars.value.length;
  }
});

watch(
  () => props.animate,
  (animate) => {
    if (animate) startFromScratch();
    else {
      stopTimer();
      visibleCount.value = chars.value.length;
    }
  },
);

watch(
  () => props.content,
  (next, prev) => {
    if (!props.animate || reduceMotion) {
      visibleCount.value = chars.value.length;
      return;
    }
    if (!next) {
      stopTimer();
      visibleCount.value = 0;
      return;
    }
    // 首次出现内容 (空 -> 有): 从头开始打字
    if (!prev) {
      startFromScratch();
      return;
    }
    // 内容追加 (流式增量): 保留当前进度继续打; 内容被整体替换则从头打
    if (next.startsWith(prev)) {
      continueTyping();
    } else {
      startFromScratch();
    }
  },
);

onBeforeUnmount(stopTimer);
</script>

<template>
  <span class="streaming-text">{{ visibleText }}<span v-if="showCaret" class="typing-caret" aria-hidden="true" /></span>
</template>

<style scoped>
.streaming-text {
  white-space: pre-wrap;
  word-break: break-word;
}

.typing-caret {
  display: inline-block;
  width: 2px;
  height: 1em;
  margin-left: 2px;
  vertical-align: -0.15em;
  border-radius: 1px;
  background: currentColor;
  opacity: 0.55;
  animation: typing-caret-blink 0.9s steps(1, end) infinite;
}

@keyframes typing-caret-blink {
  0%,
  45% {
    opacity: 0.55;
  }
  50%,
  100% {
    opacity: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .typing-caret {
    animation: none;
  }
}
</style>