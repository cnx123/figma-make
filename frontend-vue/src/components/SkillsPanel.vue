<script setup lang="ts">
// 侧边栏「技能」面板: 内置技能 + 自定义技能的管理 (新建 / 编辑 / 删除 / 复制内置技能)
import { ref, onMounted, onBeforeUnmount } from 'vue';
import { toast } from 'vue-sonner';
import {
  ArrowLeft, Plus, Sparkles, Trash2, X, Loader2, RefreshCw, Pencil, Copy,
  ChevronDown, ChevronUp, BookMarked,
} from 'lucide-vue-next';
import { deleteSkill, fetchSkills } from '@/services/api';
import { resolveSkillIcon } from '@/constants/skills';
import SkillEditorDialog from '@/components/SkillEditorDialog.vue';
import type { Skill, SkillPayload } from '@/types';

const emit = defineEmits<{
  (e: 'back'): void;
}>();

const skills = ref<Skill[]>([]);
const loading = ref(false);
const loadError = ref('');
const expandedId = ref<string | null>(null);

// 新建 / 编辑弹窗
const editorOpen = ref(false);
const editingSkill = ref<Skill | null>(null);
const editorPreset = ref<SkillPayload | null>(null);

// 删除确认
const pendingDelete = ref<Skill | null>(null);
const deletingId = ref<string | null>(null);

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

async function loadSkills() {
  loading.value = true;
  loadError.value = '';
  try {
    skills.value = await fetchSkills();
    // 已被删除的技能不保留展开状态
    if (expandedId.value && !skills.value.some((s) => s.id === expandedId.value)) {
      expandedId.value = null;
    }
  } catch (error) {
    loadError.value = errorMessage(error, '加载技能列表失败');
  } finally {
    loading.value = false;
  }
}

function toggleExpand(skill: Skill) {
  expandedId.value = expandedId.value === skill.id ? null : skill.id;
}

function openCreate() {
  editingSkill.value = null;
  editorPreset.value = null;
  editorOpen.value = true;
}

function openEdit(skill: Skill) {
  if (skill.builtin) return;
  editingSkill.value = skill;
  editorPreset.value = null;
  editorOpen.value = true;
}

function openDuplicate(skill: Skill) {
  // 复制内置技能为一份可编辑的自定义技能
  editingSkill.value = null;
  editorPreset.value = {
    name: `${skill.name}（自定义）`.slice(0, 40),
    description: skill.description,
    prompt: skill.prompt,
    icon: skill.icon,
  };
  editorOpen.value = true;
}

function handleSaved(saved: Skill) {
  const index = skills.value.findIndex((s) => s.id === saved.id);
  if (index >= 0) {
    skills.value.splice(index, 1, saved);
  } else {
    // 新技能排在内置技能之后、自定义技能最前面
    const firstCustom = skills.value.findIndex((s) => !s.builtin);
    if (firstCustom >= 0) skills.value.splice(firstCustom, 0, saved);
    else skills.value.push(saved);
  }
}

function askDelete(skill: Skill) {
  if (deletingId.value) return;
  pendingDelete.value = skill;
}

function cancelDelete() {
  if (deletingId.value) return;
  pendingDelete.value = null;
}

async function confirmDelete() {
  const skill = pendingDelete.value;
  if (!skill || deletingId.value) return;
  deletingId.value = skill.id;
  try {
    await deleteSkill(skill.id);
    skills.value = skills.value.filter((s) => s.id !== skill.id);
    if (expandedId.value === skill.id) expandedId.value = null;
    pendingDelete.value = null;
    toast.success(`已删除技能「${skill.name}」`);
  } catch (error) {
    toast.error(errorMessage(error, '删除技能失败，请稍后重试'));
  } finally {
    deletingId.value = null;
  }
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && pendingDelete.value) cancelDelete();
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown);
  void loadSkills();
});
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown));
</script>

<template>
  <!-- 头部: 返回 + 技能 + 新建技能按钮 -->
  <div class="flex shrink-0 items-center justify-between border-b border-gray-100 px-3 py-2.5">
    <div class="flex items-center gap-1.5">
      <button
        type="button"
        class="rounded-md p-1.5 text-gray-500 transition-colors hover:bg-gray-100 hover:text-gray-800"
        title="返回菜单"
        aria-label="返回菜单"
        data-testid="sidebar-back"
        @click="emit('back')"
      >
        <ArrowLeft :size="17" />
      </button>
      <span class="text-sm font-semibold text-gray-900">技能</span>
    </div>
    <button
      type="button"
      data-testid="skill-add-button"
      class="flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white shadow-sm transition-colors hover:bg-indigo-700"
      title="新建自定义技能"
      @click="openCreate"
    >
      <Plus :size="14" />
      新建技能
    </button>
  </div>

  <!-- 技能列表 -->
  <div class="min-h-0 flex-1 overflow-y-auto p-3" data-testid="skills-panel-body">
    <div
      v-if="loading && skills.length === 0"
      class="flex items-center justify-center gap-2 py-12 text-sm text-gray-400"
    >
      <Loader2 :size="16" class="animate-spin" /> 正在加载...
    </div>

    <div
      v-else-if="loadError && skills.length === 0"
      class="flex flex-col items-center justify-center gap-3 py-12 text-center"
    >
      <p class="text-xs text-red-500">{{ loadError }}</p>
      <button
        type="button"
        class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-600 hover:bg-gray-50"
        @click="loadSkills"
      >
        <RefreshCw :size="13" /> 重试
      </button>
    </div>

    <!-- 暂无技能 -->
    <div
      v-else-if="skills.length === 0"
      class="flex flex-col items-center justify-center gap-2 px-4 py-14 text-center"
      data-testid="skills-empty"
    >
      <div class="flex h-12 w-12 items-center justify-center rounded-full bg-indigo-50 text-indigo-500">
        <Sparkles :size="22" />
      </div>
      <p class="text-sm font-medium text-gray-700">暂无可用技能</p>
      <p class="text-xs leading-relaxed text-gray-400">
        点击右上角「新建技能」，把常用的模板步骤保存成技能，之后在聊天框一键复用。
      </p>
    </div>

    <template v-else>
      <p class="mb-2 px-1 text-[11px] leading-relaxed text-gray-400">
        技能是提前封装好的专业流程提示词，在聊天框选中后一键复用，自动按流程拆解任务。
      </p>
      <div class="flex flex-col gap-2">
        <div
          v-for="skill in skills"
          :key="skill.id"
          class="rounded-xl border border-gray-200 bg-white p-3 transition-colors hover:border-indigo-200 hover:bg-indigo-50/30"
          data-testid="skill-item"
        >
          <div class="flex items-start gap-2.5">
            <div class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-indigo-50 text-indigo-600">
              <component :is="resolveSkillIcon(skill.icon)" :size="16" />
            </div>
            <div class="min-w-0 flex-1">
              <div class="flex items-center gap-1.5">
                <p class="truncate text-sm font-medium text-gray-900" :title="skill.name">{{ skill.name }}</p>
                <span
                  :class="[
                    'shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium',
                    skill.builtin ? 'bg-gray-100 text-gray-500' : 'bg-indigo-50 text-indigo-600',
                  ]"
                >
                  {{ skill.builtin ? '内置' : '自定义' }}
                </span>
              </div>
              <p class="mt-1 text-xs leading-relaxed text-gray-500" :title="skill.description">
                {{ skill.description || '暂无描述' }}
              </p>
              <button
                type="button"
                class="mt-1.5 flex items-center gap-1 text-[11px] font-medium text-indigo-600 transition-colors hover:text-indigo-700"
                @click="toggleExpand(skill)"
              >
                <BookMarked :size="12" />
                {{ expandedId === skill.id ? '收起流程' : '查看流程提示词' }}
                <ChevronUp v-if="expandedId === skill.id" :size="12" />
                <ChevronDown v-else :size="12" />
              </button>
            </div>
            <div class="flex shrink-0 items-center gap-0.5">
              <template v-if="skill.builtin">
                <button
                  type="button"
                  class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-indigo-50 hover:text-indigo-600"
                  title="复制为自定义技能"
                  aria-label="复制为自定义技能"
                  data-testid="skill-duplicate-button"
                  @click="openDuplicate(skill)"
                >
                  <Copy :size="14" />
                </button>
              </template>
              <template v-else>
                <button
                  type="button"
                  class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-indigo-50 hover:text-indigo-600"
                  title="编辑技能"
                  aria-label="编辑技能"
                  data-testid="skill-edit-button"
                  @click="openEdit(skill)"
                >
                  <Pencil :size="14" />
                </button>
                <button
                  type="button"
                  class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-red-50 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-50"
                  :disabled="deletingId !== null"
                  title="删除技能"
                  aria-label="删除技能"
                  data-testid="skill-delete-button"
                  @click="askDelete(skill)"
                >
                  <Loader2 v-if="deletingId === skill.id" :size="14" class="animate-spin text-red-500" />
                  <Trash2 v-else :size="14" />
                </button>
              </template>
            </div>
          </div>
          <div
            v-if="expandedId === skill.id"
            class="mt-2 max-h-56 overflow-y-auto whitespace-pre-wrap break-words rounded-lg border border-gray-100 bg-gray-50 px-2.5 py-2 text-[11px] leading-relaxed text-gray-600"
            data-testid="skill-prompt-preview"
          >{{ skill.prompt }}</div>
        </div>
      </div>
    </template>
  </div>

  <!-- 新建 / 编辑技能弹窗 -->
  <SkillEditorDialog
    :open="editorOpen"
    :skill="editingSkill"
    :preset="editorPreset"
    @close="editorOpen = false"
    @saved="handleSaved"
  />

  <!-- 删除确认弹窗 -->
  <Teleport to="body">
    <Transition
      enter-active-class="transition-opacity duration-200"
      leave-active-class="transition-opacity duration-150"
      enter-from-class="opacity-0"
      leave-to-class="opacity-0"
    >
      <div
        v-if="pendingDelete"
        class="fixed inset-0 z-[10001] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
        data-skill-delete-modal
        @click.self="cancelDelete"
      >
        <div class="w-full max-w-sm rounded-2xl bg-white p-5 shadow-2xl">
          <div class="flex items-start gap-3">
            <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-red-100 text-red-600">
              <Trash2 :size="18" />
            </div>
            <div class="min-w-0">
              <h3 class="text-base font-semibold text-gray-900">删除技能？</h3>
              <p class="mt-1.5 break-all text-sm leading-relaxed text-gray-500">
                将删除自定义技能「{{ pendingDelete.name }}」，删除后不可恢复。
              </p>
            </div>
          </div>
          <div class="mt-5 flex justify-end gap-2">
            <button
              type="button"
              :disabled="deletingId !== null"
              class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:opacity-50"
              @click="cancelDelete"
            >
              取消
            </button>
            <button
              type="button"
              data-testid="skill-delete-confirm"
              :disabled="deletingId !== null"
              class="flex items-center gap-1.5 rounded-lg bg-red-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-red-700 disabled:cursor-not-allowed disabled:opacity-50"
              @click="confirmDelete"
            >
              <Loader2 v-if="deletingId !== null" :size="15" class="animate-spin" />
              {{ deletingId !== null ? '删除中...' : '确认删除' }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>