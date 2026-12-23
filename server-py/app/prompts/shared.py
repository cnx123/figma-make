"""通用提示词片段 (对应原 shared/prompts/shared.ts + codeQualityRules.ts, Vue 3 适配)"""

VUE_TEMPLATE_JS_RULE = """
【Vue 模板表达式语法规则 (Sandpack 预览兼容) - 必须严格遵守】
<template> 里的 {{ }} 插值、:prop、@event、v-if / v-for 等表达式只能写纯 JavaScript:
- 禁止 TS 类型断言 `as 类型`: ❌ @error="($event.target as HTMLImageElement).style.display='none'"
  → ✅ @error="$event.target.style.display='none'"
- 禁止非空断言 `!`: ❌ {{ item!.name }} → ✅ {{ item?.name }}
- 禁止类型注解与泛型调用; 这些 TS 语法只能写在 <script setup lang="ts"> 里
"""

STABLE_CODEGEN_RULES = """
【稳定性与防幻觉铁律 (最高优先级, 违反会导致构建失败)】
1. **禁止幻觉**: 只允许使用输入上下文里明确给出的文件路径、类型名、字段名、函数名、导出名、组件名。
   严禁编造不存在的文件、类型字段、服务函数、composable、组件或第三方包; 上下文没给的就在本文件内部实现。
2. **跨文件引用必须真实对应**: 每个 import 的名字必须是目标文件里真实 export 的名字;
   访问的每个字段必须存在于类型定义中; 禁止假设服务层存在某个没提供的函数 (例如凭空 import getGames/getCategories)。
3. **只用已允许的依赖**: vue / vue-router / lucide-vue-next / tailwindcss 及上下文列出的包; 禁止引入新依赖。
4. **一次写对、完整可编译**: 标签闭合、括号配对、import 齐全、类型合法; 禁止 TODO、省略号、“其余不变”、伪代码。
5. **TS 只写在 script/.ts 中**: <template> 表达式保持纯 JavaScript (禁止 as 断言、非空断言 !、类型注解)。
6. **空值保护**: 不确定的数据一律用 ?. / ?? / v-if / 空数组兜底, 避免运行时崩溃。
7. 保持实现简洁直接, 不做多余抽象; 输出前自查一遍导入名、字段名与标签闭合。
"""

JSON_SAFETY_PROMPT = """
【JSON 输出安全规则 - 必须严格遵守】
0. **纯 JSON 输出**: 只输出 JSON 数据本身，JSON 前后禁止添加任何文字、解释、markdown 代码块标记或注释。
1. 输出必须是严格合法的 JSON 格式，能够被 JSON.parse() 正确解析。
2. 所有字符串值必须使用双引号 (") 包裹，禁止使用单引号。
3. 对象的最后一个属性后禁止添加逗号 (trailing comma)。
4. 数组的最后一个元素后禁止添加逗号。
5. 所有括号必须正确配对：{ } 和 [ ] 必须成对出现。
6. 字符串内的特殊字符必须正确转义：换行符使用 \\n，双引号使用 \\"，反斜杠使用 \\\\，Tab 使用 \\t。
7. 禁止在 JSON 中添加注释 (// 或 /* */)。
8. 数值类型不能用引号包裹，布尔值使用 true/false (小写)。
9. 生成完成后，请在脑内验证 JSON 结构的完整性。
"""

NULL_SAFETY_RULES = """
【空值保护规则 - 必须严格遵守】
生成的代码必须具备防御性编程能力，防止因 null/undefined 导致的运行时错误。

1. **可选链操作符 (?.)**: 在 <script setup> 中访问可能为空的对象属性时必须使用
   - ✅ 正确: `user?.name`, `data?.items?.length`
   - ❌ 错误: `user.name`, `data.items.length`

2. **空值合并操作符 (??)**: 提供默认值时使用
   - ✅ 正确: `const name = user?.name ?? '未知用户'`
   - ✅ 正确: `const items = data.value ?? []`
   - ❌ 错误: `user.name || '未知用户'` (空字符串会被误判)

3. **数组方法调用前必须确保是数组**:
   - ✅ 正确: `(items ?? []).map(...)`, `items?.map(...) ?? []`
   - ❌ 错误: `items.map(...)` (items 可能是 undefined)

4. **模板中的空值保护 (Vue 特有)**:
   - ✅ 正确: `<div v-if="item">{{ item?.title ?? '无标题' }}</div>`
   - ✅ 正确: `<li v-for="item in (items ?? [])" :key="item.id">`
   - ❌ 错误: 直接渲染可能为 null 的对象的属性 (如 `{{ item.title }}` 而 item 可能为 null)
   - **禁止直接插值渲染对象**: `{{ someObject }}` 会输出 [object Object]，必须渲染其具体字符串/数字字段

5. **Composable 返回值处理**:
   - composable 返回的 data 是 ref，loading 时可能是空数组或 null
   - ✅ 正确: `const items = computed(() => data.value ?? [])`
   - ✅ 正确: `<div v-if="loading">加载中...</div>` 先处理加载态
   - ❌ 错误: 不判断 loading 直接访问 data.value.length

6. **渲染前的空值检查**:
   - ✅ 正确: `<ul v-if="items?.length">...</ul><div v-else>暂无数据</div>`
   - ❌ 错误: 无 v-if 保护直接 v-for 可能为 undefined 的数据
"""

MOCK_DATA_RULES = """
【Mock 数据完整性规则 - 防止空值错误】
生成的 Mock 数据必须是完整的、可直接使用的，不能包含会导致运行时错误的空值。

1. **所有字段必须有有效值**: ✅ `title: '探索宇宙的奥秘'` ❌ `title: ''` / `title: null` / 缺少字段
2. **数组字段必须是数组且尽量非空**: ✅ `tags: ['科幻', '冒险']` ❌ `tags: null`
3. **嵌套对象必须完整**: ✅ `author: { id: 'u001', name: '张三', avatar: 'https://...' }` ❌ `author: {}`
4. **ID 字段规范**: ✅ `id: 'novel_001'` ❌ `id: ''` / `id: null`
5. **图片 URL 必须有效**: ✅ 完整 https URL ❌ 空字符串或相对路径
6. **数值字段必须是合理的数字**: ✅ `viewCount: 1234` ❌ `rating: null`
7. **日期字段必须是有效的 ISO 字符串**: ✅ `createdAt: '2024-01-15T10:30:00Z'` ❌ `''` / `'invalid-date'`
"""

DEFENSIVE_RENDERING_RULES = """
【组件防御性渲染规则 - 优雅处理边缘情况】
组件必须能够优雅地处理各种边缘情况，而不是崩溃。

1. **三态处理模式**: 每个数据获取组件必须处理三种状态 (Vue 模板)
   ```vue
   <template>
     <div v-if="loading" class="animate-pulse p-4 text-gray-500">加载中...</div>
     <div v-else-if="error" class="text-red-500 p-4">加载失败: {{ error }}</div>
     <div v-else-if="!items.length" class="text-gray-500 p-4">暂无数据</div>
     <ul v-else>
       <li v-for="item in items" :key="item.id">{{ item.name }}</li>
     </ul>
   </template>
   ```

2. **详情页空值保护**:
   ```vue
   <template>
     <div v-if="loading" class="p-8 text-center text-gray-500">加载中...</div>
     <div v-else-if="!item" class="p-8 text-center text-gray-500">未找到该项目</div>
     <div v-else>
       <h1>{{ item.title ?? '无标题' }}</h1>
       <p>{{ item.description ?? '暂无描述' }}</p>
       <span>{{ item.author?.name ?? '匿名' }}</span>
     </div>
   </template>
   ```

3. **列表渲染安全模式**: v-for 的数据源必须保证是数组 (`items ?? []` 或 computed 兜底)，key 必须稳定。

4. **图片加载失败处理**: `<img :src="item?.image" @error="onImgError" />`，onImgError 中替换为兜底图。

5. **条件渲染优先级**: 始终先用 v-if 检查数据可用性，再渲染内容。
"""

STRING_LITERAL_RULES = """
【字符串字面量安全规则 - 防止语法错误】
1. 文本分割/替换优先使用正则: ✅ `text.split(/\\n+/)` ❌ `text.split('\\n')` (序列化时可能被拆成真换行导致语法错误)
2. 段落处理推荐: `content.split(/\\n+/).map(...)` 或在 computed 中处理后再 v-for 渲染。
"""