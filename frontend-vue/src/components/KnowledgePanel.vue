<script setup lang="ts">
// 知识库管理: 文档列表 / 添加知识库弹窗(上传 Word 文档)/ 删除文档
import { ref, watch, onMounted, onBeforeUnmount } from 'vue';
import { toast } from 'vue-sonner';
import {
  ArrowLeft, Plus, BookOpen, FileText, Trash2, Upload, X, Loader2, RefreshCw,
} from 'lucide-vue-next';
import {
  deleteKnowledgeDocument,
  fetchKnowledgeDocuments,
  uploadKnowledgeDocument,
} from '@/services/api';
import type { KnowledgeDocument } from '@/types';

const emit = defineEmits<{
  (e: 'back'): void;
}>();

const MAX_FILE_BYTES = 20 * 1024 * 1024;

const documents = ref<KnowledgeDocument[]>([]);
const loading = ref(false);
const loadError = ref('');

// 添加知识库弹窗
const modalOpen = ref(false);
const fileInputRef = ref<HTMLInputElement | null>(null);
const selectedFile = ref<File | null>(null);
const uploading = ref(false);
const uploadError = ref('');
const isDragOver = ref(false);

// 删除确认
const pendingDelete = ref<KnowledgeDocument | null>(null);
const deletingId = ref<string | null>(null);

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

function pad(n: number): string {
  return String(n).padStart(2, '0');
}

function formatDateTime(ts: number): string {
  if (!ts) return '';
  const d = new Date(ts);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function formatSize(bytes: number): string {
  if (!bytes) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

async function loadDocuments() {
  loading.value = true;
  loadError.value = '';
  try {
    const data = await fetchKnowledgeDocuments();
    documents.value = data.documents;
  } catch (error) {
    loadError.value = errorMessage(error, '加载知识库列表失败');
  } finally {
    loading.value = false;
  }
}

// ---------- 添加知识库 ----------
function openAddModal() {
  resetUploadForm();
  modalOpen.value = true;
}

function resetUploadForm() {
  selectedFile.value = null;
  uploadError.value = '';
  isDragOver.value = false;
  if (fileInputRef.value) fileInputRef.value.value = '';
}

function closeAddModal() {
  if (uploading.value) return;
  modalOpen.value = false;
  resetUploadForm();
}

function pickFile(file: File | null | undefined) {
  if (!file) return;
  uploadError.value = '';
  if (!file.name.toLowerCase().endsWith('.docx')) {
    uploadError.value = '目前仅支持 Word 文档（.docx）';
    return;
  }
  if (file.size > MAX_FILE_BYTES) {
    uploadError.value = '文件过大，单个文档不能超过 20MB';
    return;
  }
  if (file.size === 0) {
    uploadError.value = '文件内容为空，请重新选择';
    return;
  }
  selectedFile.value = file;
}

function handleFileSelect(e: Event) {
  const input = e.target as HTMLInputElement;
  pickFile(input.files?.[0]);
  input.value = '';
}

function handleDrop(e: DragEvent) {
  isDragOver.value = false;
  pickFile(e.dataTransfer?.files?.[0]);
}

function removeSelectedFile() {
  selectedFile.value = null;
  uploadError.value = '';
}

async function submitUpload() {
  const file = selectedFile.value;
  if (!file || uploading.value) return;
  uploading.value = true;
  uploadError.value = '';
  try {
    const doc = await uploadKnowledgeDocument(file);
    documents.value = [doc, ...documents.value.filter((d) => d.id !== doc.id)];
    toast.success('上传知识库成功');
    modalOpen.value = false;
    resetUploadForm();
  } catch (error) {
    const message = errorMessage(error, '文档入库失败，请稍后重试');
    uploadError.value = message;
    toast.error(message);
  } finally {
    uploading.value = false;
  }
}

// ---------- 删除文档 ----------
function askDelete(doc: KnowledgeDocument) {
  if (deletingId.value) return;
  pendingDelete.value = doc;
}

function cancelDelete() {
  if (deletingId.value) return;
  pendingDelete.value = null;
}

async function confirmDelete() {
  const doc = pendingDelete.value;
  if (!doc || deletingId.value) return;
  deletingId.value = doc.id;
  try {
    await deleteKnowledgeDocument(doc.id);
    documents.value = documents.value.filter((d) => d.id !== doc.id);
    pendingDelete.value = null;
    toast.success(`已删除「${doc.name}」`);
  } catch (error) {
    toast.error(errorMessage(error, '删除文档失败，请稍后重试'));
  } finally {
    deletingId.value = null;
  }
}

function handleKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape') return;
  if (pendingDelete.value) cancelDelete();
  else if (modalOpen.value) closeAddModal();
}

watch([modalOpen, pendingDelete], ([modal, pending]) => {
  if (modal || pending) window.addEventListener('keydown', handleKeydown);
  else window.removeEventListener('keydown', handleKeydown);
});

onMounted(() => void loadDocuments());
onBeforeUnmount(() => window.removeEventListener('keydown', handleKeydown));
</script>

<template>
  <!-- 头部: 返回 + 知识库 + 添加知识库按钮 -->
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
      <span class="text-sm font-semibold text-gray-900">知识库</span>
    </div>
    <button
      type="button"
      data-testid="knowledge-add-button"
      class="flex items-center gap-1 rounded-lg bg-indigo-600 px-2.5 py-1.5 text-xs font-medium text-white shadow-sm transition-colors hover:bg-indigo-700"
      title="添加知识库"
      @click="openAddModal"
    >
      <Plus :size="14" />
      添加知识库
    </button>
  </div>

  <!-- 文档列表 -->
  <div class="min-h-0 flex-1 overflow-y-auto p-3" data-testid="knowledge-body">
    <div
      v-if="loading && documents.length === 0"
      class="flex items-center justify-center gap-2 py-12 text-sm text-gray-400"
    >
      <Loader2 :size="16" class="animate-spin" /> 正在加载...
    </div>

    <div
      v-else-if="loadError && documents.length === 0"
      class="flex flex-col items-center justify-center gap-3 py-12 text-center"
    >
      <p class="text-xs text-red-500">{{ loadError }}</p>
      <button
        type="button"
        class="flex items-center gap-1.5 rounded-md border border-gray-200 bg-white px-3 py-1.5 text-xs text-gray-600 hover:bg-gray-50"
        @click="loadDocuments"
      >
        <RefreshCw :size="13" /> 重试
      </button>
    </div>

    <!-- 暂无知识库 -->
    <div
      v-else-if="documents.length === 0"
      class="flex flex-col items-center justify-center gap-2 px-4 py-14 text-center"
      data-testid="knowledge-empty"
    >
      <div class="flex h-12 w-12 items-center justify-center rounded-full bg-indigo-50 text-indigo-500">
        <BookOpen :size="22" />
      </div>
      <p class="text-sm font-medium text-gray-700">暂无知识库</p>
      <p class="text-xs leading-relaxed text-gray-400">
        点击右上角「添加知识库」上传 Word 文档（.docx），系统会自动解析并存入知识库。
      </p>
    </div>

    <!-- 已入库文档列表 -->
    <template v-else>
      <div class="mb-2 px-1 text-[11px] text-gray-400">共 {{ documents.length }} 个文档</div>
      <div class="flex flex-col gap-2">
        <div
          v-for="doc in documents"
          :key="doc.id"
          class="group flex items-start gap-2.5 rounded-xl border border-gray-200 bg-white p-3 transition-colors hover:border-indigo-200 hover:bg-indigo-50/30"
          data-testid="knowledge-doc-item"
        >
          <div class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-blue-50 text-blue-600">
            <FileText :size="16" />
          </div>
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-medium text-gray-900" :title="doc.name">{{ doc.name }}</p>
            <p class="mt-1 text-[11px] leading-relaxed text-gray-400">
              {{ formatSize(doc.size) }} · {{ formatDateTime(doc.createdAt) }}
            </p>
          </div>
          <button
            type="button"
            class="shrink-0 rounded-md p-1.5 text-gray-400 transition-colors hover:bg-red-50 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="deletingId !== null"
            title="删除文档"
            aria-label="删除文档"
            data-testid="knowledge-delete-button"
            @click="askDelete(doc)"
          >
            <Loader2 v-if="deletingId === doc.id" :size="15" class="animate-spin text-red-500" />
            <Trash2 v-else :size="15" />
          </button>
        </div>
      </div>
    </template>
  </div>

  <!-- 添加知识库弹窗 -->
  <Teleport to="body">
    <Transition
      enter-active-class="transition-opacity duration-200"
      leave-active-class="transition-opacity duration-150"
      enter-from-class="opacity-0"
      leave-to-class="opacity-0"
    >
      <div
        v-if="modalOpen"
        class="fixed inset-0 z-[10000] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
        data-knowledge-modal
        @click.self="closeAddModal"
      >
        <div class="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
          <div class="flex items-center justify-between">
            <div class="flex items-center gap-2 text-base font-semibold text-gray-900">
              <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-600">
                <Plus :size="17" />
              </div>
              添加知识库
            </div>
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700 disabled:opacity-50"
              :disabled="uploading"
              title="关闭"
              @click="closeAddModal"
            >
              <X :size="18" />
            </button>
          </div>

          <p class="mt-3 text-xs leading-relaxed text-gray-500">
            目前仅支持 Word 文档（.docx），单个文件不超过 20MB。上传后系统会自动解析文档内容并存入知识库。
          </p>

          <!-- 上传区域 -->
          <div
            class="mt-4 cursor-pointer rounded-xl border-2 border-dashed px-4 py-5 text-center transition-colors"
            :class="isDragOver ? 'border-indigo-400 bg-indigo-50/60' : 'border-gray-200 bg-gray-50/60 hover:border-indigo-300 hover:bg-indigo-50/30'"
            data-testid="knowledge-dropzone"
            @click="fileInputRef?.click()"
            @dragover.prevent="isDragOver = true"
            @dragleave.prevent="isDragOver = false"
            @drop.prevent="handleDrop"
          >
            <input
              ref="fileInputRef"
              type="file"
              accept=".docx,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
              class="hidden"
              data-testid="knowledge-file-input"
              @change="handleFileSelect"
            />

            <template v-if="selectedFile">
              <div class="flex items-center gap-2.5 rounded-lg border border-gray-200 bg-white px-3 py-2 text-left">
                <FileText :size="18" class="shrink-0 text-blue-600" />
                <div class="min-w-0 flex-1">
                  <p class="truncate text-sm font-medium text-gray-900">{{ selectedFile.name }}</p>
                  <p class="text-[11px] text-gray-400">{{ formatSize(selectedFile.size) }}</p>
                </div>
                <button
                  type="button"
                  class="shrink-0 rounded-md p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-700"
                  :disabled="uploading"
                  title="移除文件"
                  @click.stop="removeSelectedFile"
                >
                  <X :size="15" />
                </button>
              </div>
            </template>
            <template v-else>
              <Upload :size="22" class="mx-auto text-indigo-500" />
              <p class="mt-2 text-sm font-medium text-gray-700">点击选择或拖拽 Word 文档到此处</p>
              <p class="mt-1 text-[11px] text-gray-400">仅支持 .docx 格式，单个文件不超过 20MB</p>
            </template>
          </div>

          <p v-if="uploadError" class="mt-2 text-xs text-red-600" data-testid="knowledge-upload-error">
            {{ uploadError }}
          </p>
          <p v-if="uploading" class="mt-2 text-center text-[11px] text-gray-400">
            正在解析文档并存入知识库，请稍候...
          </p>

          <div class="mt-5 flex justify-end gap-2">
            <button
              type="button"
              :disabled="uploading"
              class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50"
              @click="closeAddModal"
            >
              取消
            </button>
            <button
              type="button"
              data-testid="knowledge-upload-submit"
              :disabled="!selectedFile || uploading"
              class="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
              @click="submitUpload"
            >
              <Loader2 v-if="uploading" :size="15" class="animate-spin" />
              {{ uploading ? '处理中...' : '确定' }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>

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
        data-knowledge-delete-modal
        @click.self="cancelDelete"
      >
        <div class="w-full max-w-sm rounded-2xl bg-white p-5 shadow-2xl">
          <div class="flex items-start gap-3">
            <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-red-100 text-red-600">
              <Trash2 :size="18" />
            </div>
            <div class="min-w-0">
              <h3 class="text-base font-semibold text-gray-900">删除文档？</h3>
              <p class="mt-1.5 break-all text-sm leading-relaxed text-gray-500">
                将删除「{{ pendingDelete.name }}」，删除后不可恢复。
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
              data-testid="knowledge-delete-confirm"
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