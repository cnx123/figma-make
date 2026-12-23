"""生成一套 Vue 3 待办应用 Mock 夹具 (用于无 API Key 时验证全链路 SSE 契约)
运行: python scripts/gen_mocks.py  -> 输出到 server-py/mock/
默认 MOCK_MODE=false, 这些夹具仅在显式开启 mock 时使用。
"""
import json
from pathlib import Path

MOCK_DIR = Path(__file__).resolve().parent.parent / "mock"
MOCK_DIR.mkdir(exist_ok=True)

TYPE_CODE = """export interface Todo {
  id: string;
  title: string;
  done: boolean;
  createdAt: string;
}
"""

UTILS_CODE = """import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function generateId(prefix: string = 'id'): string {
  return prefix + '_' + Math.random().toString(36).slice(2, 10);
}
"""

MOCK_DATA_CODE = """import type { Todo } from '../types/Todo.ts';

export const MOCK_TODOS: Todo[] = [
  { id: 'todo_001', title: '完成季度汇报 PPT', done: false, createdAt: '2026-12-20T09:00:00Z' },
  { id: 'todo_002', title: '给猫咪买猫粮', done: true, createdAt: '2026-12-21T14:30:00Z' },
  { id: 'todo_003', title: '预约周五的羽毛球场地', done: false, createdAt: '2026-12-22T08:15:00Z' },
];
"""

SERVICE_CODE = """import type { Todo } from '../types/Todo.ts';
import { MOCK_TODOS } from '../data/Todo.ts';

export function getAllTodos(): Todo[] {
  return MOCK_TODOS;
}

export function getTodoById(id: string): Todo | undefined {
  return MOCK_TODOS.find(todo => todo.id === id);
}
"""

COMPOSABLE_CODE = """import { ref, onMounted } from 'vue';
import type { Todo } from '../types/Todo.ts';
import { getAllTodos } from '../services/todoService.ts';

export function useTodos() {
  const data = ref<Todo[]>([]);
  const loading = ref(true);
  const error = ref<string | null>(null);

  const refresh = async () => {
    try {
      loading.value = true;
      error.value = null;
      await new Promise(resolve => setTimeout(resolve, 200));
      data.value = getAllTodos() ?? [];
    } catch (err) {
      error.value = '加载待办列表失败';
    } finally {
      loading.value = false;
    }
  };

  const toggle = (id: string) => {
    const item = data.value.find(t => t.id === id);
    if (item) item.done = !item.done;
  };

  onMounted(refresh);

  return { data, loading, error, refresh, toggle };
}
"""

COMPONENT_CODE = """<script setup lang="ts">
import { CheckCircle2, Circle } from 'lucide-vue-next';
import type { Todo } from '../types/Todo.ts';
import { cn } from '../lib/utils.ts';

const props = defineProps<{ todos: Todo[] }>();
const emit = defineEmits<{ (e: 'toggle', id: string): void }>();
</script>

<template>
  <div v-if="!props.todos?.length" class="py-12 text-center text-gray-500">暂无待办事项</div>
  <ul v-else class="divide-y divide-gray-100">
    <li
      v-for="todo in props.todos"
      :key="todo.id"
      class="flex cursor-pointer items-center gap-3 px-4 py-3 transition-colors hover:bg-gray-50"
      @click="emit('toggle', todo.id)"
    >
      <CheckCircle2 v-if="todo.done" class="h-5 w-5 text-green-500" />
      <Circle v-else class="h-5 w-5 text-gray-300" />
      <span :class="cn('flex-1 text-sm', todo.done ? 'text-gray-400 line-through' : 'text-gray-800')">
        {{ todo.title ?? '未命名' }}
      </span>
      <span class="text-xs text-gray-400">{{ (todo.createdAt ?? '').slice(0, 10) }}</span>
    </li>
  </ul>
</template>
"""

PAGE_CODE = """<script setup lang="ts">
import { computed } from 'vue';
import { ListTodo } from 'lucide-vue-next';
import { useTodos } from '../composables/useTodos.ts';
import TodoTable from '../components/TodoTable.vue';

const { data: todos, loading, toggle } = useTodos();
const doneCount = computed(() => (todos.value ?? []).filter(t => t.done).length);
</script>

<template>
  <div v-if="loading" class="p-8 text-center text-gray-500">加载中...</div>
  <div v-else class="mx-auto max-w-2xl space-y-6 p-6">
    <div class="flex items-center gap-3">
      <ListTodo class="h-7 w-7 text-indigo-600" />
      <div>
        <h1 class="text-2xl font-bold text-gray-900">我的待办</h1>
        <p class="text-sm text-gray-500">已完成 {{ doneCount }} / {{ todos?.length ?? 0 }}</p>
      </div>
    </div>
    <div class="rounded-xl border border-gray-100 bg-white shadow-sm">
      <TodoTable :todos="todos ?? []" @toggle="toggle" />
    </div>
  </div>
</template>
"""

LAYOUT_CODE = """<script setup lang="ts">
import { RouterView, RouterLink } from 'vue-router';
import { ListTodo } from 'lucide-vue-next';
</script>

<template>
  <div class="flex min-h-screen flex-col bg-gray-50">
    <header class="sticky top-0 z-10 border-b border-gray-200 bg-white">
      <div class="mx-auto flex max-w-4xl items-center gap-2 px-6 py-3">
        <ListTodo class="h-5 w-5 text-indigo-600" />
        <RouterLink to="/" class="font-semibold text-gray-900">待办清单</RouterLink>
      </div>
    </header>
    <main class="flex-1"><RouterView /></main>
    <footer class="border-t border-gray-200 bg-white py-4 text-center text-xs text-gray-400">
      © 2026 Todo App · Powered by Vue 3
    </footer>
  </div>
</template>
"""

STYLE_CODE = """:root {
  --color-primary: #4f46e5;
  --color-background: #f9fafb;
  --color-text-primary: #111827;
  --spacing-page: 1.5rem;
  --radius-default: 0.75rem;
}

body {
  font-family: system-ui, -apple-system, 'Segoe UI', sans-serif;
  background: var(--color-background);
  color: var(--color-text-primary);
  line-height: 1.5;
  margin: 0;
}

.page-container {
  max-width: 1280px;
  margin: 0 auto;
  padding: var(--spacing-page);
}

@keyframes fade-in {
  from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: translateY(0); }
}

.animate-fade-in {
  animation: fade-in 0.3s ease-out;
}
"""

ROUTER_CODE = """import { createRouter, createWebHashHistory } from 'vue-router';
import type { RouteRecordRaw } from 'vue-router';

import MainLayout from './layouts/MainLayout.vue';

import TodoList from './pages/TodoList.vue';

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    component: MainLayout,
    children: [
      { path: '', component: TodoList },
    ],
  },
  { path: '/:pathMatch(.*)*', redirect: '/' },
];

const router = createRouter({
  history: createWebHashHistory(),
  routes,
});

export default router;
"""

FIXTURES = {
    "analysisResult.json": {
        "type": "CREATE",
        "summary": "创建一个待办清单应用，支持查看和勾选待办事项",
        "tags": ["待办清单", "任务管理", "列表交互"],
        "complexity": "SIMPLE",
        "designAnalysis": None,
    },
    "intentResult.json": {
        "product": {
            "name": "待办清单",
            "description": "一个简洁的个人待办事项管理应用",
            "targetUsers": ["个人用户"],
            "primaryScenario": "查看今日待办并勾选完成",
        },
        "goals": {"primary": ["展示待办列表", "勾选完成状态"], "secondary": ["显示完成进度"]},
        "nonGoals": ["多用户协作", "云端同步"],
        "assumptions": ["数据本地模拟"],
        "category": "效率工具",
    },
    "capabilityResult.json": {
        "pages": [
            {"pageType": "list", "pageId": "TodoList", "description": "待办列表页", "supportedGoals": ["展示待办列表"]}
        ],
        "behaviors": [
            {"behaviorId": "toggleTodo", "description": "切换待办完成状态", "scope": ["TodoList"], "optional": False}
        ],
        "dataModels": [
            {"modelId": "Todo", "description": "待办事项", "complexity": "list+detail",
             "fields": ["id", "title", "done", "createdAt"]}
        ],
    },
    "uiResult.json": {
        "pages": [
            {"pageId": "TodoList", "route": "/", "description": "待办列表页", "layout": "default",
             "sections": [
                 {"sectionId": "main", "role": "list", "layout": "flex-col", "title": "待办列表",
                  "components": [
                      {"id": "TodoTable", "type": "List", "label": "待办列表",
                       "bindDataModel": "Todo", "bindBehavior": ["toggleTodo"]}
                  ]}
             ]}
        ],
        "themeStrategy": "现代极简风格，浅色背景，靛蓝主色",
    },
    "componentResult.json": {
        "components": [
            {"componentId": "TodoTable", "originalId": "TodoTable", "type": "List",
             "description": "待办事项列表，点击切换完成状态",
             "props": [{"name": "todos", "type": "Todo[]", "description": "待办列表", "required": True}],
             "events": [{"name": "toggle", "description": "切换完成状态",
                         "parameters": [{"name": "id", "type": "string"}]}],
             "dataDependencies": ["Todo"], "baseComponent": "List"}
        ]
    },
    "structureResult.json": {
        "files": [
            {"path": "/src/router.ts", "kind": "overwrite", "description": "路由入口", "sourceCorrelation": None, "generatedBy": "appEntry"},
            {"path": "/src/pages/TodoList.vue", "kind": "new", "description": "待办列表页", "sourceCorrelation": "TodoList", "generatedBy": "page"},
            {"path": "/src/components/TodoTable.vue", "kind": "new", "description": "待办列表组件", "sourceCorrelation": "TodoTable", "generatedBy": "component"},
            {"path": "/src/composables/useTodos.ts", "kind": "new", "description": "待办数据逻辑", "sourceCorrelation": "Todo", "generatedBy": "hook"},
            {"path": "/src/types/Todo.ts", "kind": "new", "description": "待办类型", "sourceCorrelation": "Todo", "generatedBy": "typeDefinition"},
            {"path": "/src/data/Todo.ts", "kind": "new", "description": "待办模拟数据", "sourceCorrelation": "Todo", "generatedBy": "mockData"},
            {"path": "/src/lib/utils.ts", "kind": "new", "description": "类名合并工具", "sourceCorrelation": None, "generatedBy": "scaffold"},
        ]
    },
    "typeResult.json": {"files": [{"path": "/src/types/Todo.ts", "code": TYPE_CODE, "modelId": "Todo"}]},
    "utilsResult.json": {"files": [{"path": "/src/lib/utils.ts", "code": UTILS_CODE, "description": "cn 与 ID 生成"}]},
    "mockDataResult.json": {"files": [{"path": "/src/data/Todo.ts", "content": MOCK_DATA_CODE, "description": "待办模拟数据"}]},
    "serviceResult.json": {"files": [{"path": "/src/services/todoService.ts", "content": SERVICE_CODE, "description": "待办服务"}]},
    "hooksResult.json": {"files": [{"path": "/src/composables/useTodos.ts", "content": COMPOSABLE_CODE, "description": "待办 composable"}]},
    "componentsCodeResult.json": [{"path": "/src/components/TodoTable.vue", "content": COMPONENT_CODE, "description": "待办列表组件"}],
    "pagesCodeResult.json": [{"path": "/src/pages/TodoList.vue", "content": PAGE_CODE, "description": "待办列表页"}],
    "layoutResult.json": {
        "layoutsCode": [{"path": "/src/layouts/MainLayout.vue", "content": LAYOUT_CODE,
                         "description": "主布局", "pages": ["TodoList"]}],
        "routeStructure": {"MainLayout": ["TodoList"]},
    },
    "styleResult.json": {"path": "/src/styles.css", "content": STYLE_CODE, "description": "全局样式"},
    "appResult.json": {"path": "/src/router.ts", "content": ROUTER_CODE, "description": "路由入口"},
}


def main():
    for name, data in FIXTURES.items():
        (MOCK_DIR / name).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(f"Generated {len(FIXTURES)} mock fixtures -> {MOCK_DIR}")


if __name__ == "__main__":
    main()