<script setup lang="ts">
// 新建 / 编辑自定义技能弹窗: 把常用模板步骤保存为技能, 之后在聊天框一键选择复用
import { ref, watch, onBeforeUnmount } from 'vue';
import { toast } from 'vue-sonner';
import { Sparkles, X, Loader2, Wand2 } from 'lucide-vue-next';
import { createSkill, updateSkill } from '@/services/api';
import { SKILL_ICON_OPTIONS, SKILL_PROMPT_TEMPLATE, resolveSkillIcon } from '@/constants/skills';
import type { Skill, SkillPayload } from '@/types';

const props = defineProps<{
  open: boolean;
  /** 传入则为编辑该自定义技能; 为空表示新建 */
  skill?: Skill | null;
  /** 新建时的预填内容 (例如从内置技能复制一份自定义技能) */
  preset?: SkillPayload | null;
}>();

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'saved', skill: Skill): void;
}>();

const MAX_NAME_LEN = 40;
const MAX_DESC_LEN = 200;

const name = ref('');
const description = ref('');
const icon = ref('Sparkles');
const prompt = ref('');
const saving = ref(false);
const error = ref('');

function resetFromProps() {
  const source = props.skill ?? props.preset ?? null;
  name.value = source?.name ?? '';
  description.value = source?.description ?? '';
  icon.value = source?.icon || 'Sparkles';
  prompt.value = source?.prompt ?? '';
  error.value = '';
  saving.value = false;
}

watch(
  () => props.open,
  (open) => {
    if (open) resetFromProps();
  },
  { immediate: true },
);

function applyTemplate() {
  if (prompt.value.trim()) {
    // 已有内容时不直接覆盖，追加一个空行再给出模板，避免用户误删已写内容
    prompt.value = `${prompt.value.replace(/\s+$/, '')}\n\n${SKILL_PROMPT_TEMPLATE}`;
  } else {
    prompt.value = SKILL_PROMPT_TEMPLATE;
  }
  error.value = '';
}

function close() {
  if (saving.value) return;
  emit('close');
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.open) {
    e.stopPropagation();
    close();
  }
}

watch(
  () => props.open,
  (open) => {
    if (open) window.addEventListener('keydown', handleKeydown, true);
    else window.removeEventListener('keydown', handleKeydown, true);
  },
);
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown, true));

async function submit() {
  if (saving.value) return;
  const trimmedName = name.value.trim();
  const trimmedDesc = description.value.trim();
  const trimmedPrompt = prompt.value.trim();
  if (!trimmedName) {
    error.value = '请填写技能名称';
    return;
  }
  if (trimmedName.length > MAX_NAME_LEN) {
    error.value = `技能名称不能超过 ${MAX_NAME_LEN} 个字符`;
    return;
  }
  if (trimmedDesc.length > MAX_DESC_LEN) {
    error.value = `技能描述不能超过 ${MAX_DESC_LEN} 个字符`;
    return;
  }
  if (!trimmedPrompt) {
    error.value = '请填写技能提示词（这套专业流程的步骤与规范）';
    return;
  }
  saving.value = true;
  error.value = '';
  try {
    const payload: SkillPayload = {
      name: trimmedName,
      description: trimmedDesc,
      prompt: trimmedPrompt,
      icon: icon.value || 'Sparkles',
    };
    const saved = props.skill
      ? await updateSkill(props.skill.id, payload)
      : await createSkill(payload);
    toast.success(props.skill ? `已保存技能「${saved.name}」` : `已新建技能「${saved.name}」`);
    emit('saved', saved);
    emit('close');
  } catch (err) {
    const message = err instanceof Error && err.message ? err.message : '保存技能失败，请稍后重试';
    error.value = message;
    toast.error(message);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <Teleport to="body">
    <Transition
      enter-active-class="transition-opacity duration-200"
      leave-active-class="transition-opacity duration-150"
      enter-from-class="opacity-0"
      leave-to-class="opacity-0"
    >
      <div
        v-if="open"
        class="fixed inset-0 z-[10000] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
        data-skill-modal
        @click.self="close"
      >
        <div class="flex max-h-[88vh] w-full max-w-2xl flex-col rounded-2xl bg-white p-5 shadow-2xl">
          <!-- 头部 -->
          <div class="flex shrink-0 items-center justify-between">
            <div class="flex items-center gap-2 text-base font-semibold text-gray-900">
              <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-600">
                <component :is="resolveSkillIcon(icon)" :size="17" />
              </div>
              {{ skill ? '编辑技能' : '新建技能' }}
            </div>
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700 disabled:opacity-50"
              :disabled="saving"
              title="关闭"
              @click="close"
            >
              <X :size="18" />
            </button>
          </div>

          <p class="mt-2 shrink-0 text-xs leading-relaxed text-gray-500">
            技能是一套可反复复用的专业流程提示词：把常用模板步骤保存下来，选中后会自动注入需求分析、代码生成与修改流程中，一键复用。
          </p>

          <div class="mt-4 min-h-0 flex-1 space-y-3.5 overflow-y-auto pr-0.5">
            <!-- 名称 + 图标 -->
            <div>
              <label class="mb-1 block text-xs font-medium text-gray-700">技能名称</label>
              <div class="flex items-center gap-2">
                <input
                  v-model="name"
                  type="text"
                  :maxlength="MAX_NAME_LEN"
                  data-testid="skill-name-input"
                  placeholder="例如：电商商品详情页专业流程"
                  class="min-w-0 flex-1 rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-900 outline-none transition-colors placeholder:text-gray-400 focus:border-indigo-400"
                />
              </div>
              <div class="mt-2 flex flex-wrap items-center gap-1.5">
                <span class="mr-1 text-[11px] text-gray-400">图标</span>
                <button
                  v-for="opt in SKILL_ICON_OPTIONS"
                  :key="opt.name"
                  type="button"
                  :title="opt.label"
                  :aria-pressed="icon === opt.name"
                  :class="[
                    'flex h-8 w-8 items-center justify-center rounded-lg border transition-colors',
                    icon === opt.name
                      ? 'border-indigo-400 bg-indigo-50 text-indigo-600'
                      : 'border-gray-200 bg-white text-gray-400 hover:bg-gray-50 hover:text-gray-600',
                  ]"
                  @click="icon = opt.name"
                >
                  <component :is="opt.component" :size="15" />
                </button>
              </div>
            </div>

            <!-- 描述 -->
            <div>
              <label class="mb-1 block text-xs font-medium text-gray-700">技能描述</label>
              <input
                v-model="description"
                type="text"
                :maxlength="MAX_DESC_LEN"
                data-testid="skill-description-input"
                placeholder="一句话说明什么时候用，例如：数据分析 / 运营后台页面，侧边栏 + KPI 指标卡 + 图表 + 数据表格"
                class="w-full rounded-lg border border-gray-200 px-3 py-2 text-sm text-gray-900 outline-none transition-colors placeholder:text-gray-400 focus:border-indigo-400"
              />
            </div>

            <!-- 提示词 -->
            <div>
              <div class="mb-1 flex items-center justify-between">
                <label class="text-xs font-medium text-gray-700">技能提示词（专业流程与规范）</label>
                <button
                  type="button"
                  data-testid="skill-template-button"
                  class="flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium text-indigo-600 transition-colors hover:bg-indigo-50"
                  @click="applyTemplate"
                >
                  <Wand2 :size="12" />
                  填入示例模板
                </button>
              </div>
              <textarea
                v-model="prompt"
                rows="10"
                data-testid="skill-prompt-input"
                placeholder="写下这套专业流程的步骤、结构规范、交互要求与自检清单，例如：&#10;1. 先拆解需求……&#10;2. 页面结构规范……&#10;3. 交互要求……&#10;4. 视觉规范……&#10;5. 自检清单……"
                class="w-full resize-y rounded-lg border border-gray-200 px-3 py-2 text-xs leading-relaxed text-gray-900 outline-none transition-colors placeholder:text-gray-400 focus:border-indigo-400"
              />
              <p class="mt-1 text-[11px] text-gray-400">
                写清「先做什么、页面怎么组织、交互与视觉要求、最后自检什么」，模型会按这套流程拆解并完成本次任务。
              </p>
            </div>
          </div>

          <p v-if="error" class="mt-2 shrink-0 text-xs text-red-600" data-testid="skill-form-error">{{ error }}</p>

          <div class="mt-4 flex shrink-0 justify-end gap-2">
            <button
              type="button"
              :disabled="saving"
              class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50"
              @click="close"
            >
              取消
            </button>
            <button
              type="button"
              data-testid="skill-save-button"
              :disabled="saving"
              class="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
              @click="submit"
            >
              <Loader2 v-if="saving" :size="15" class="animate-spin" />
              <Sparkles v-else :size="14" />
              {{ saving ? '保存中...' : skill ? '保存修改' : '保存技能' }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>