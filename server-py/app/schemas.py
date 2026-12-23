"""Pydantic Schemas — 与原 server Zod schemas 一一对应 (输出目标改为 Vue 3)"""
from typing import Literal, Optional

from pydantic import BaseModel, Field


# ==================== Step 0: 需求分析 ====================
class Analysis(BaseModel):
    type: Literal["CREATE", "MODIFY", "QA", "CHIT_CHAT"] = Field(description="用户意图类型")
    summary: str = Field(description="针对用户需求的简要中文总结")
    tags: list[str] = Field(description="相关技术标签或关键词(中文)")
    complexity: Literal["SIMPLE", "MEDIUM", "COMPLEX"] = Field(description="任务复杂度")
    designAnalysis: Optional[str] = Field(default=None, description="设计意图描述, 无则为 null")


# ==================== Step 1: 产品意图 ====================
class Product(BaseModel):
    name: str = Field(description="应用名称")
    description: str = Field(description="应用描述")
    targetUsers: list[str] = Field(description="目标用户")
    primaryScenario: str = Field(description="主要场景")


class Goals(BaseModel):
    primary: list[str] = Field(description="主要目标")
    secondary: Optional[list[str]] = Field(default=None, description="次要目标")


class Intent(BaseModel):
    product: Product
    goals: Goals
    nonGoals: list[str] = Field(description="不需要实现的目标")
    assumptions: Optional[list[str]] = Field(default=None, description="设计假设")
    category: str = Field(description="应用类型")


# ==================== Step 2: 能力分析 ====================
class Page(BaseModel):
    pageType: Literal["landing", "dashboard", "list", "detail", "form", "workspace", "settings", "profile", "other"]
    pageId: str = Field(description="页面唯一标识 (PascalCase)")
    description: str = Field(description="页面功能描述(中文)")
    supportedGoals: list[str] = Field(description="支持的业务目标")


class Behavior(BaseModel):
    behaviorId: str = Field(description="行为标识 (camelCase)")
    description: str
    scope: list[str] = Field(description="涉及的页面ID列表")
    optional: bool = Field(description="是否可选功能")


class DataModel(BaseModel):
    modelId: str = Field(description="模型标识 (PascalCase)")
    description: str
    complexity: Literal["simple", "static", "list+detail", "complex"]
    fields: list[str] = Field(description="字段列表")


class Capability(BaseModel):
    pages: list[Page]
    behaviors: list[Behavior]
    dataModels: list[DataModel]


# ==================== Step 3: UI 架构 ====================
ComponentType = Literal[
    "Layout", "Card", "Sheet", "Dialog", "ScrollArea", "ResizablePanel", "Accordion",
    "Collapsible", "Separator", "AspectRatio",
    "Navbar", "Sidebar", "NavigationMenu", "Tabs", "Breadcrumb", "Menubar", "DropdownMenu",
    "Table", "List", "Grid", "Avatar", "Badge", "Carousel", "Chart", "HoverCard", "Tooltip", "Popover",
    "Form", "Button", "Input", "Textarea", "Select", "Checkbox", "RadioGroup", "Switch",
    "Slider", "Toggle", "ToggleGroup", "DatePicker", "InputOTP", "Label", "Toolbar", "Editor",
    "Alert", "AlertDialog", "Progress", "Skeleton", "Toaster", "ContextMenu",
]


class UIComponent(BaseModel):
    id: str = Field(description="组件ID (PascalCase)")
    type: ComponentType = Field(description="组件类型")
    label: str = Field(description="组件显示标题(中文, 10字内)")
    bindDataModel: str = Field(default="", description="绑定的数据模型ID")
    bindBehavior: list[str] = Field(default_factory=list, description="绑定的行为ID列表")


class UISection(BaseModel):
    sectionId: str
    role: Literal["navigation", "filter", "list", "detail", "editor", "dashboard", "form"]
    layout: Literal["flex-row", "flex-col", "grid", "single"]
    title: str
    components: list[UIComponent]


class UIPage(BaseModel):
    pageId: str
    route: str = Field(description="路由路径, 动态参数用 [id] 格式, 如 /novels/[id]")
    description: str
    layout: Literal["default", "dashboard-shell", "blank", "editor-shell"]
    sections: list[UISection]


class UI(BaseModel):
    pages: list[UIPage]
    themeStrategy: str = Field(description="主题策略建议(中文)")


# ==================== Step 4: 组件契约 ====================
class Prop(BaseModel):
    name: str = Field(description="属性名 (camelCase)")
    type: str = Field(description="TypeScript 类型, 如 Novel[]")
    description: str
    required: bool


class EventParam(BaseModel):
    name: str
    type: str


class ComponentEvent(BaseModel):
    name: str = Field(description="事件名, Vue emit 事件, 如 rowClick / submit")
    description: str
    parameters: Optional[list[EventParam]] = None


class ComponentSpec(BaseModel):
    componentId: str = Field(description="业务组件ID (PascalCase), 禁止通用名")
    originalId: str = Field(description="对应 UI Schema 的原始组件ID")
    type: str
    description: str
    props: list[Prop]
    events: list[ComponentEvent]
    dataDependencies: list[str] = Field(description="依赖的数据模型ID")
    baseComponent: Optional[str] = Field(default=None, description="底层基础组件类型, 如 Table/Form")


class ComponentSpecs(BaseModel):
    components: list[ComponentSpec]


# ==================== Step 5: 项目结构 ====================
class FileNode(BaseModel):
    path: str = Field(description="文件路径, 以 / 开头, 如 /src/components/NovelCard.vue")
    kind: Literal["template", "overwrite", "new"]
    description: str
    sourceCorrelation: Optional[str] = None
    generatedBy: str = Field(description="生成归属: template/scaffold/typeDefinition/mockData/appEntry/component/hook/page")


class Structure(BaseModel):
    files: list[FileNode]


# ==================== Step 6: 依赖 ====================
class Dependency(BaseModel):
    dependencies: dict[str, str] = Field(default_factory=dict)
    reason: str = ""


# ==================== Step 7: 类型定义 ====================
class TypeFile(BaseModel):
    path: str
    code: str = Field(description="类型定义代码 (interface/type)")
    modelId: str


class TypeGeneration(BaseModel):
    files: list[TypeFile]


# ==================== Step 8: 工具函数 ====================
class UtilsFile(BaseModel):
    path: str
    code: str
    description: Optional[str] = None


class UtilsGeneration(BaseModel):
    files: list[UtilsFile]


# ==================== Step 9: Mock 数据 ====================
class MockDataFile(BaseModel):
    path: str
    content: str
    description: str = ""


class MockData(BaseModel):
    files: list[MockDataFile]


# ==================== Step 10: 服务层 ====================
class ServiceFile(BaseModel):
    path: str
    content: str
    description: str = ""


class Service(BaseModel):
    files: list[ServiceFile]


# ==================== Step 11: Composables ====================
class ComposableFile(BaseModel):
    path: str
    content: str
    description: str = ""


class Composables(BaseModel):
    files: list[ComposableFile]


# ==================== Step 12/13: 组件/页面代码 ====================
class CompGen(BaseModel):
    path: str = Field(description="组件文件路径, 必须以 .vue 结尾, 如 /src/components/NovelCard.vue")
    content: str = Field(description="完整的 Vue 3 SFC 代码 (<script setup lang=\"ts\"> + <template>), 使用 Tailwind CSS")
    description: Optional[str] = None


class PageGen(BaseModel):
    path: str = Field(description="页面文件路径, 如 /src/pages/Dashboard.vue")
    content: str = Field(description="完整的 Vue 3 SFC 页面代码")
    description: str = ""


# ==================== Step 14: Layout ====================
class LayoutGen(BaseModel):
    path: str = Field(description="Layout 文件路径, .vue 结尾, 如 /src/layouts/MainLayout.vue")
    content: str = Field(description="Layout SFC 代码, 必须包含 <RouterView /> 渲染子路由, Tailwind 样式")
    description: str = ""
    pages: list[str] = Field(description="使用此 Layout 的页面名列表")


class LayoutNodeOutput(BaseModel):
    layoutsCode: list[LayoutGen]
    routeStructure: dict[str, list[str]] = Field(description="Layout名 -> 页面名数组")


# ==================== Step 15: 全局样式 ====================
class StyleGen(BaseModel):
    path: str = Field(description="固定为 /src/styles.css")
    content: str = Field(description="完整 CSS, 与 Tailwind 互补")
    description: str = ""


# ==================== Step 15.5: 路由入口 ====================
class AppGen(BaseModel):
    path: str = Field(description='固定为 "/src/router.ts"')
    content: str = Field(description="vue-router 4 路由配置代码, createRouter + createWebHashHistory, 嵌套路由")
    description: str = ""


# ==================== Step 16: 组装 ====================
class AssembleStats(BaseModel):
    totalFiles: int
    categories: dict[str, int]


class Assemble(BaseModel):
    files: dict[str, str]
    stats: Optional[AssembleStats] = None