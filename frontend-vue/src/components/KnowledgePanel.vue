<script setup lang="ts">
// 知识库管理: 文档列表 / 添加知识库弹窗 (仅管理员) / 删除文档 (仅管理员) / 访问权限管理 (仅管理员)
// 普通用户只能看到并检索自己被授权的文档
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue';
import { toast } from 'vue-sonner';
import {
  ArrowLeft, Plus, BookOpen, FileText, Trash2, Upload, X, Loader2, RefreshCw, ShieldCheck,
  Check, Globe, Lock, Users,
} from 'lucide-vue-next';
import {
  deleteKnowledgeDocument,
  fetchActiveKnowledgeJobs,
  fetchKnowledgeDocuments,
  fetchKnowledgeUploadJob,
  fetchUsers,
  updateKnowledgePermissions,
  uploadKnowledgeDocument,
} from '@/services/api';
import { useAuthStore } from '@/stores/auth';
import type { AuthUser, KnowledgeDocument, KnowledgeUploadJob } from '@/types';

const emit = defineEmits<{
  (e: 'back'): void;
}>();

const authStore = useAuthStore();
const isAdmin = computed(() => authStore.isAdmin);

const MAX_FILE_BYTES = 20 * 1024 * 1024;
const JOB_POLL_INTERVAL_MS = 900;

const documents = ref<KnowledgeDocument[]>([]);
const loading = ref(false);
const loadError = ref('');

// 后台入库任务 (排队 / 解析 / 向量化并写入)
const pendingJobs = ref<KnowledgeUploadJob[]>([]);
let pollTimer: number | null = null;
let pollInFlight = false;
let unmounted = false;
const pollFailures = new Map<string, number>();

// 添加知识库弹窗
const modalOpen = ref(false);
const fileInputRef = ref<HTMLInputElement | null>(null);
const selectedFile = ref<File | null>(null);
const submitting = ref(false);
const modalJobId = ref<string | null>(null);
const uploadError = ref('');
const isDragOver = ref(false);

const modalJob = computed<KnowledgeUploadJob | null>(() => {
  if (!modalJobId.value) return null;
  return pendingJobs.value.find((job) => job.jobId === modalJobId.value) ?? null;
});
const modalJobRunning = computed(() => {
  const job = modalJob.value;
  return !!job && job.status !== 'completed' && job.status !== 'failed';
});
const modalBusy = computed(() => submitting.value || modalJobRunning.value);

// 删除确认
const pendingDelete = ref<KnowledgeDocument | null>(null);
const deletingId = ref<string | null>(null);

// ---------- 访问权限管理 (仅管理员) ----------
const pendingPermission = ref<KnowledgeDocument | null>(null);
const permissionUsers = ref<AuthUser[]>([]);
const permissionLoading = ref(false);
const permissionError = ref('');
const permissionSaveError = ref('');
const permissionSaving = ref(false);
const permissionMode = ref<'restricted' | 'public'>('restricted');
const permissionAllowed = ref<string[]>([]);

function docAccessInfo(doc: KnowledgeDocument): { label: string; cls: string } {
  const mode = doc.access?.mode ?? 'restricted';
  if (mode === 'public') return { label: '所有用户可访问', cls: 'bg-emerald-50 text-emerald-600' };
  if (!isAdmin.value) return { label: '已授权', cls: 'bg-emerald-50 text-emerald-600' };
  const count = doc.access?.allowedUsers?.length ?? 0;
  if (count > 0) return { label: `已授权 ${count} 人`, cls: 'bg-indigo-50 text-indigo-600' };
  return { label: '仅管理员', cls: 'bg-gray-100 text-gray-500' };
}

async function loadPermissionUsers() {
  permissionLoading.value = true;
  permissionError.value = '';
  try {
    const list = await fetchUsers();
    permissionUsers.value = list.filter((u) => u.role !== 'admin' && u.enabled !== false);
  } catch (error) {
    permissionError.value = errorMessage(error, '加载用户列表失败');
  } finally {
    permissionLoading.value = false;
  }
}

function openPermissionModal(doc: KnowledgeDocument) {
  if (!isAdmin.value) return;
  pendingPermission.value = doc;
  permissionMode.value = doc.access?.mode === 'public' ? 'public' : 'restricted';
  permissionAllowed.value = [...(doc.access?.allowedUsers ?? [])];
  permissionSaveError.value = '';
  void loadPermissionUsers();
}

function closePermissionModal() {
  if (permissionSaving.value) return;
  pendingPermission.value = null;
  permissionSaveError.value = '';
}

function isPermissionUserChecked(username: string): boolean {
  return permissionAllowed.value.includes(username);
}

function togglePermissionUser(username: string) {
  if (permissionMode.value !== 'restricted') return;
  if (permissionAllowed.value.includes(username)) {
    permissionAllowed.value = permissionAllowed.value.filter((name) => name !== username);
  } else {
    permissionAllowed.value = [...permissionAllowed.value, username];
  }
}

function toggleAllPermissionUsers() {
  if (permissionMode.value !== 'restricted') return;
  const selectable = permissionUsers.value.map((u) => u.username);
  if (selectable.length > 0 && selectable.every((name) => permissionAllowed.value.includes(name))) {
    permissionAllowed.value = [];
  } else {
    permissionAllowed.value = selectable;
  }
}

async function savePermission() {
  const doc = pendingPermission.value;
  if (!doc || permissionSaving.value) return;
  permissionSaving.value = true;
  permissionSaveError.value = '';
  try {
    const payloadUsers = permissionMode.value === 'restricted' ? permissionAllowed.value : [];
    const access = await updateKnowledgePermissions(doc.id, {
      mode: permissionMode.value,
      allowedUsers: payloadUsers,
    });
    documents.value = documents.value.map((item) => (item.id === doc.id ? { ...item, access } : item));
    pendingPermission.value = null;
    toast.success(`已更新「${doc.name}」的访问权限`);
  } catch (error) {
    permissionSaveError.value = errorMessage(error, '保存权限失败，请稍后重试');
  } finally {
    permissionSaving.value = false;
  }
}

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

function formatCount(n: number): string {
  return Math.max(0, Math.round(n || 0)).toLocaleString('zh-CN');
}

function formatEta(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '';
  const total = Math.round(seconds);
  if (total < 60) return `约剩 ${Math.max(1, total)} 秒`;
  const m = Math.floor(total / 60);
  const s = total % 60;
  if (m < 60) return s > 0 ? `约剩 ${m} 分 ${s} 秒` : `约剩 ${m} 分钟`;
  const h = Math.floor(m / 60);
  const mm = m % 60;
  return mm > 0 ? `约剩 ${h} 小时 ${mm} 分` : `约剩 ${h} 小时`;
}

function jobPercent(job: KnowledgeUploadJob): number {
  return Math.max(0, Math.min(100, Math.round(job.progress || 0)));
}

function jobStageText(job: KnowledgeUploadJob): string {
  if (job.status === 'queued') {
    const ahead = job.queuePosition || 0;
    return ahead > 0 ? `排队等待处理（前面还有 ${ahead} 个任务）...` : '排队等待处理...';
  }
  if (job.status === 'parsing') return '正在解析文档结构并切分片段...';
  if (job.status === 'embedding') {
    if (job.totalChunks > 0) {
      return `正在向量化并写入向量库 ${formatCount(job.processedChunks)} / ${formatCount(job.totalChunks)} 片段`;
    }
    return job.message || '正在向量化并写入向量库...';
  }
  return job.message || '正在处理...';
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

// ---------- 后台入库任务轮询 ----------
function upsertJob(job: KnowledgeUploadJob) {
  const index = pendingJobs.value.findIndex((item) => item.jobId === job.jobId);
  if (index >= 0) {
    pendingJobs.value.splice(index, 1, job);
  } else {
    pendingJobs.value = [job, ...pendingJobs.value];
  }
}

function removeJob(jobId: string) {
  pendingJobs.value = pendingJobs.value.filter((item) => item.jobId !== jobId);
  pollFailures.delete(jobId);
  if (modalJobId.value === jobId) modalJobId.value = null;
}

function finishJobCompleted(job: KnowledgeUploadJob) {
  const doc = job.document;
  const isDuplicate = !!job.duplicate;
  if (doc && !isDuplicate) {
    documents.value = [doc, ...documents.value.filter((item) => item.id !== doc.id)];
  }
  if (isDuplicate) {
    toast.warning(`「${job.documentName}」已上传过，无需重复上传`);
  } else {
    toast.success(`「${job.documentName}」已加入知识库`);
  }
  const wasModalJob = modalJobId.value === job.jobId;
  removeJob(job.jobId);
  if (wasModalJob) {
    modalOpen.value = false;
    resetUploadForm();
  }
  void loadDocuments();
}

function finishJobFailed(job: KnowledgeUploadJob) {
  const message = job.error || job.message || '文档入库失败';
  const wasModalJob = modalJobId.value === job.jobId;
  toast.error(`「${job.documentName}」入库失败：${message}`);
  removeJob(job.jobId);
  if (wasModalJob && modalOpen.value) {
    uploadError.value = `入库失败：${message}`;
  }
}

function applyPolledJob(job: KnowledgeUploadJob) {
  if (job.status === 'completed') {
    finishJobCompleted(job);
    return;
  }
  if (job.status === 'failed') {
    finishJobFailed(job);
    return;
  }
  pollFailures.delete(job.jobId);
  upsertJob(job);
}

function schedulePoll(delay = JOB_POLL_INTERVAL_MS) {
  if (unmounted || pollTimer !== null) return;
  if (pendingJobs.value.length === 0) return;
  pollTimer = window.setTimeout(() => {
    pollTimer = null;
    void pollJobs();
  }, delay);
}

async function pollJobs() {
  if (pollInFlight) {
    schedulePoll();
    return;
  }
  const jobs = pendingJobs.value.slice();
  if (jobs.length === 0) return;
  pollInFlight = true;
  try {
    await Promise.all(jobs.map(async (job) => {
      try {
        const latest = await fetchKnowledgeUploadJob(job.jobId);
        applyPolledJob(latest);
      } catch (error) {
        const message = errorMessage(error, '');
        if (message.includes('不存在') || message.includes('过期')) {
          // 任务已失效 (例如后端重启), 停止轮询并提示
          const wasModalJob = modalJobId.value === job.jobId;
          removeJob(job.jobId);
          if (wasModalJob && modalOpen.value) uploadError.value = '入库任务已失效，请重新上传';
          toast.error(`「${job.documentName}」入库任务已失效，请重新上传`);
          return;
        }
        const count = (pollFailures.get(job.jobId) || 0) + 1;
        pollFailures.set(job.jobId, count);
        if (count === 5) {
          toast.error('查询入库进度失败，请检查后端服务后刷新页面');
        }
      }
    }));
  } finally {
    pollInFlight = false;
  }
  schedulePoll();
}

async function resumeActiveJobs() {
  try {
    const jobs = await fetchActiveKnowledgeJobs();
    for (const job of jobs) {
      if (!job?.jobId) continue;
      if (!pendingJobs.value.some((item) => item.jobId === job.jobId)) upsertJob(job);
    }
    if (jobs.length > 0) schedulePoll(200);
  } catch {
    // 恢复进行中任务失败不影响文档列表展示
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
  modalJobId.value = null;
  if (fileInputRef.value) fileInputRef.value.value = '';
}

function closeAddModal() {
  if (submitting.value) return;
  // 后台任务继续运行, 列表区仍会展示进度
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
  if (!file || modalBusy.value) return;
  submitting.value = true;
  uploadError.value = '';
  try {
    const job = await uploadKnowledgeDocument(file);
    upsertJob(job);
    modalJobId.value = job.jobId;
    schedulePoll();
  } catch (error) {
    const message = errorMessage(error, '文档入库失败，请稍后重试');
    uploadError.value = message;
    toast.error(message);
  } finally {
    submitting.value = false;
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
  else if (pendingPermission.value) closePermissionModal();
  else if (modalOpen.value) closeAddModal();
}

watch([modalOpen, pendingDelete, pendingPermission], ([modal, pending, permission]) => {
  if (modal || pending || permission) window.addEventListener('keydown', handleKeydown);
  else window.removeEventListener('keydown', handleKeydown);
});

onMounted(() => {
  void loadDocuments();
  if (isAdmin.value) void resumeActiveJobs();
});
onBeforeUnmount(() => {
  unmounted = true;
  window.removeEventListener('keydown', handleKeydown);
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }
});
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
      v-if="isAdmin"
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
    <!-- 后台入库中的任务进度 (关闭弹窗或刷新页面后仍可看到) -->
    <div v-if="pendingJobs.length" class="mb-3 flex flex-col gap-2" data-testid="knowledge-job-list">
      <div
        v-for="job in pendingJobs"
        :key="job.jobId"
        class="rounded-xl border border-indigo-200 bg-indigo-50/60 p-3"
        data-testid="knowledge-job-item"
      >
        <div class="flex items-start gap-2.5">
          <div class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-indigo-100 text-indigo-600">
            <Loader2 :size="16" class="animate-spin" />
          </div>
          <div class="min-w-0 flex-1">
            <p class="truncate text-sm font-medium text-gray-900" :title="job.documentName">{{ job.documentName }}</p>
            <p class="mt-1 text-[11px] leading-relaxed text-gray-500" data-testid="knowledge-job-stage">
              {{ jobStageText(job) }}
            </p>
            <div class="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-indigo-100" data-testid="knowledge-job-progress">
              <div
                class="h-full rounded-full bg-indigo-500 transition-all duration-300"
                :style="{ width: `${jobPercent(job)}%` }"
              ></div>
            </div>
            <div class="mt-1 flex items-center justify-between gap-2 text-[11px] text-gray-400">
              <span>
                {{ jobPercent(job) }}%
                <template v-if="job.totalChunks"> · {{ formatCount(job.processedChunks) }} / {{ formatCount(job.totalChunks) }} 片段</template>
              </span>
              <span v-if="formatEta(job.etaSeconds)" class="shrink-0">{{ formatEta(job.etaSeconds) }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div
      v-if="loading && documents.length === 0 && pendingJobs.length === 0"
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
      v-else-if="documents.length === 0 && pendingJobs.length === 0"
      class="flex flex-col items-center justify-center gap-2 px-4 py-14 text-center"
      data-testid="knowledge-empty"
    >
      <div class="flex h-12 w-12 items-center justify-center rounded-full bg-indigo-50 text-indigo-500">
        <BookOpen :size="22" />
      </div>
      <template v-if="isAdmin">
        <p class="text-sm font-medium text-gray-700">暂无知识库</p>
        <p class="text-xs leading-relaxed text-gray-400">
          点击右上角「添加知识库」上传 Word 文档（.docx），系统会自动解析并存入知识库。
        </p>
      </template>
      <template v-else>
        <p class="text-sm font-medium text-gray-700">暂无可访问的知识库</p>
        <p class="text-xs leading-relaxed text-gray-400">
          请联系管理员为你开通知识库访问权限。
        </p>
      </template>
    </div>

    <!-- 已入库文档列表 -->
    <template v-else-if="documents.length > 0">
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
            <p class="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] leading-relaxed text-gray-400">
              <span>{{ formatSize(doc.size) }} · {{ formatDateTime(doc.createdAt) }}</span>
              <span
                class="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[10px] font-medium"
                :class="docAccessInfo(doc).cls"
                data-testid="knowledge-access-badge"
              >
                <Globe v-if="doc.access?.mode === 'public'" :size="10" />
                <Lock v-else :size="10" />
                {{ docAccessInfo(doc).label }}
              </span>
            </p>
          </div>
          <div class="flex shrink-0 items-center gap-0.5">
            <button
              v-if="isAdmin"
              type="button"
              class="shrink-0 rounded-md p-1.5 text-gray-400 transition-colors hover:bg-indigo-50 hover:text-indigo-600"
              title="访问权限"
              aria-label="访问权限"
              data-testid="knowledge-permission-button"
              @click="openPermissionModal(doc)"
            >
              <ShieldCheck :size="15" />
            </button>
            <button
              v-if="isAdmin"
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
              :disabled="submitting"
              title="关闭"
              @click="closeAddModal"
            >
              <X :size="18" />
            </button>
          </div>

          <p class="mt-3 text-xs leading-relaxed text-gray-500">
            目前仅支持 Word 文档（.docx），单个文件不超过 20MB。
          </p>

          <!-- 后台入库进度 (当前弹窗正在上传的任务) -->
          <div
            v-if="modalJob && modalJobRunning"
            class="mt-4 rounded-xl border border-indigo-200 bg-indigo-50/60 p-4"
            data-testid="knowledge-upload-progress"
          >
            <div class="flex items-center gap-2.5">
              <FileText :size="18" class="shrink-0 text-indigo-600" />
              <div class="min-w-0 flex-1">
                <p class="truncate text-sm font-medium text-gray-900" :title="modalJob.documentName">{{ modalJob.documentName }}</p>
                <p class="text-[11px] text-gray-400">{{ formatSize(modalJob.size) }}</p>
              </div>
              <span class="shrink-0 text-xs font-semibold text-indigo-600" data-testid="knowledge-upload-percent">
                {{ jobPercent(modalJob) }}%
              </span>
            </div>
            <div class="mt-3 h-2 w-full overflow-hidden rounded-full bg-indigo-100">
              <div
                class="h-full rounded-full bg-indigo-500 transition-all duration-300"
                :style="{ width: `${jobPercent(modalJob)}%` }"
              ></div>
            </div>
            <div class="mt-2 flex items-center justify-between gap-2 text-[11px] text-gray-500">
              <span class="min-w-0 truncate">{{ jobStageText(modalJob) }}</span>
              <span v-if="formatEta(modalJob.etaSeconds)" class="shrink-0">{{ formatEta(modalJob.etaSeconds) }}</span>
            </div>
            <p class="mt-2 text-[11px] leading-relaxed text-gray-400">
              任务已在后台运行，可关闭此窗口，完成后会自动加入知识库。
            </p>
          </div>

          <!-- 上传区域 -->
          <div
            v-else
            class="mt-4 cursor-pointer rounded-xl border-2 border-dashed px-4 py-5 text-center transition-colors"
            :class="[
              isDragOver ? 'border-indigo-400 bg-indigo-50/60' : 'border-gray-200 bg-gray-50/60 hover:border-indigo-300 hover:bg-indigo-50/30',
              submitting ? 'pointer-events-none opacity-60' : '',
            ]"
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
                  :disabled="submitting"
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
          <p v-if="submitting" class="mt-2 text-center text-[11px] text-gray-400">
            正在提交文档并创建后台入库任务...
          </p>

          <div class="mt-5 flex justify-end gap-2">
            <button
              v-if="modalJobRunning"
              type="button"
              data-testid="knowledge-upload-background"
              class="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-700"
              @click="closeAddModal"
            >
              后台运行
            </button>
            <template v-else>
              <button
                type="button"
                :disabled="submitting"
                class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-50"
                @click="closeAddModal"
              >
                取消
              </button>
              <button
                type="button"
                data-testid="knowledge-upload-submit"
                :disabled="!selectedFile || submitting"
                class="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
                @click="submitUpload"
              >
                <Loader2 v-if="submitting" :size="15" class="animate-spin" />
                {{ submitting ? '提交中...' : '确定' }}
              </button>
            </template>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>

  <!-- 访问权限管理弹窗 (仅管理员) -->
  <Teleport to="body">
    <Transition
      enter-active-class="transition-opacity duration-200"
      leave-active-class="transition-opacity duration-150"
      enter-from-class="opacity-0"
      leave-to-class="opacity-0"
    >
      <div
        v-if="pendingPermission"
        class="fixed inset-0 z-[10001] flex items-center justify-center bg-black/40 p-4 backdrop-blur-[2px]"
        data-knowledge-permission-modal
        @click.self="closePermissionModal"
      >
        <div class="flex max-h-[86vh] w-full max-w-md flex-col rounded-2xl bg-white p-5 shadow-2xl">
          <div class="flex shrink-0 items-center justify-between">
            <div class="flex items-center gap-2 text-base font-semibold text-gray-900">
              <div class="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-100 text-indigo-600">
                <ShieldCheck :size="17" />
              </div>
              访问权限
            </div>
            <button
              type="button"
              class="rounded-md p-1.5 text-gray-400 transition-colors hover:bg-gray-100 hover:text-gray-700 disabled:opacity-50"
              :disabled="permissionSaving"
              title="关闭"
              @click="closePermissionModal"
            >
              <X :size="18" />
            </button>
          </div>

          <!-- 权限范围 -->
          <div class="mt-4 grid shrink-0 grid-cols-2 gap-2">
            <button
              type="button"
              data-testid="knowledge-permission-mode-restricted"
              :disabled="permissionSaving"
              :class="[
                'rounded-xl border px-3 py-2.5 text-left transition-colors disabled:opacity-60',
                permissionMode === 'restricted'
                  ? 'border-indigo-500 bg-indigo-50/70'
                  : 'border-gray-200 bg-white hover:border-indigo-200 hover:bg-indigo-50/30',
              ]"
              @click="permissionMode = 'restricted'"
            >
              <span class="flex items-center gap-1.5 text-xs font-semibold text-gray-900">
                <Lock :size="13" :class="permissionMode === 'restricted' ? 'text-indigo-600' : 'text-gray-400'" />
                仅授权用户
              </span>
              <span class="mt-1 block text-[11px] leading-relaxed text-gray-500">管理员 + 下方勾选的用户可用</span>
            </button>
            <button
              type="button"
              data-testid="knowledge-permission-mode-public"
              :disabled="permissionSaving"
              :class="[
                'rounded-xl border px-3 py-2.5 text-left transition-colors disabled:opacity-60',
                permissionMode === 'public'
                  ? 'border-indigo-500 bg-indigo-50/70'
                  : 'border-gray-200 bg-white hover:border-indigo-200 hover:bg-indigo-50/30',
              ]"
              @click="permissionMode = 'public'"
            >
              <span class="flex items-center gap-1.5 text-xs font-semibold text-gray-900">
                <Globe :size="13" :class="permissionMode === 'public' ? 'text-indigo-600' : 'text-gray-400'" />
                所有登录用户
              </span>
              <span class="mt-1 block text-[11px] leading-relaxed text-gray-500">任何已登录用户都可检索</span>
            </button>
          </div>

          <!-- 授权用户列表 -->
          <div v-if="permissionMode === 'restricted'" class="mt-3 flex min-h-0 flex-1 flex-col">
            <div class="flex shrink-0 items-center justify-between px-1">
              <span class="flex items-center gap-1.5 text-xs font-medium text-gray-700">
                <Users :size="13" class="text-indigo-500" />
                授权用户
              </span>
              <button
                v-if="permissionUsers.length > 0"
                type="button"
                class="rounded px-1.5 py-0.5 text-[11px] font-medium text-indigo-600 hover:bg-indigo-50 disabled:opacity-40"
                :disabled="permissionSaving || permissionLoading"
                data-testid="knowledge-permission-select-all"
                @click="toggleAllPermissionUsers"
              >
                {{ permissionUsers.every((u) => permissionAllowed.includes(u.username)) ? '取消全选' : '全选' }}
              </button>
            </div>
            <div class="mt-1.5 min-h-0 flex-1 overflow-y-auto rounded-xl border border-gray-200 bg-gray-50/50 p-1.5" data-testid="knowledge-permission-users">
              <div
                v-if="permissionLoading"
                class="flex items-center justify-center gap-2 py-6 text-xs text-gray-400"
              >
                <Loader2 :size="14" class="animate-spin" /> 正在加载用户列表...
              </div>
              <div v-else-if="permissionError" class="px-2 py-5 text-center text-xs text-red-500">
                {{ permissionError }}
                <button type="button" class="ml-1 text-indigo-600 hover:underline" @click="loadPermissionUsers">重试</button>
              </div>
              <p v-else-if="permissionUsers.length === 0" class="px-2 py-5 text-center text-xs leading-relaxed text-gray-400">
                暂无其他普通用户<br />
                可先在左侧边栏「用户管理」中新建用户
              </p>
              <div v-else class="flex flex-col gap-0.5">
                <button
                  v-for="user in permissionUsers"
                  :key="user.username"
                  type="button"
                  data-testid="knowledge-permission-user-option"
                  :data-username="user.username"
                  :aria-pressed="isPermissionUserChecked(user.username)"
                  :disabled="permissionSaving"
                  :class="[
                    'flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs transition-colors',
                    isPermissionUserChecked(user.username)
                      ? 'bg-indigo-50 font-medium text-indigo-700'
                      : 'text-gray-700 hover:bg-white',
                  ]"
                  @click="togglePermissionUser(user.username)"
                >
                  <span
                    :class="[
                      'flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors',
                      isPermissionUserChecked(user.username)
                        ? 'border-indigo-600 bg-indigo-600 text-white'
                        : 'border-gray-300 bg-white text-transparent',
                    ]"
                  >
                    <Check v-if="isPermissionUserChecked(user.username)" :size="11" :stroke-width="3" />
                  </span>
                  <span class="min-w-0 flex-1 truncate">{{ user.username }}</span>
                </button>
              </div>
            </div>
          </div>

          <p v-if="permissionSaveError" class="mt-2 shrink-0 text-xs text-red-600" data-testid="knowledge-permission-error">
            {{ permissionSaveError }}
          </p>

          <div class="mt-4 flex shrink-0 justify-end gap-2">
            <button
              type="button"
              :disabled="permissionSaving"
              class="rounded-lg border border-gray-200 bg-white px-4 py-2 text-sm font-medium text-gray-700 transition-colors hover:bg-gray-50 disabled:opacity-50"
              @click="closePermissionModal"
            >
              取消
            </button>
            <button
              type="button"
              data-testid="knowledge-permission-save"
              :disabled="permissionSaving"
              class="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white transition-colors hover:bg-indigo-700 disabled:cursor-not-allowed disabled:opacity-50"
              @click="savePermission"
            >
              <Loader2 v-if="permissionSaving" :size="15" class="animate-spin" />
              {{ permissionSaving ? '保存中...' : '保存' }}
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