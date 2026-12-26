// 技能图标注册表 + 新建技能示例模板
import type { Component } from 'vue';
import {
  LayoutDashboard, Rocket, BarChart3, ClipboardList, Smartphone, Sparkles,
  Briefcase, ShoppingCart, GraduationCap, Megaphone, Table2, Wand2,
} from 'lucide-vue-next';

export interface SkillIconOption {
  name: string;
  label: string;
  component: Component;
}

export const SKILL_ICON_OPTIONS: SkillIconOption[] = [
  { name: 'Sparkles', label: '通用', component: Sparkles },
  { name: 'LayoutDashboard', label: '后台', component: LayoutDashboard },
  { name: 'Rocket', label: '落地页', component: Rocket },
  { name: 'BarChart3', label: '图表', component: BarChart3 },
  { name: 'ClipboardList', label: '表单', component: ClipboardList },
  { name: 'Smartphone', label: '移动端', component: Smartphone },
  { name: 'Briefcase', label: '办公', component: Briefcase },
  { name: 'ShoppingCart', label: '电商', component: ShoppingCart },
  { name: 'GraduationCap', label: '教育', component: GraduationCap },
  { name: 'Megaphone', label: '营销', component: Megaphone },
  { name: 'Table2', label: '表格', component: Table2 },
  { name: 'Wand2', label: '创意', component: Wand2 },
];

const ICON_MAP = new Map(SKILL_ICON_OPTIONS.map((item) => [item.name, item.component]));

/** 按名称取技能图标组件，未知名回退 Sparkles */
export function resolveSkillIcon(name?: string | null): Component {
  return (name && ICON_MAP.get(name)) || Sparkles;
}

/** 新建技能时可一键填入的示例模板，帮助用户写出可复用的专业流程提示词 */
export const SKILL_PROMPT_TEMPLATE = `# 技能名称（例如：电商商品详情页专业流程）

你正在按本专业技能完成页面。按以下步骤拆解任务并落地：

## 一、先拆解需求
- 识别业务对象、核心功能与用户点名的页面/交互，并逐条纳入验收标准。

## 二、页面结构规范
1. 顶部：……
2. 主体：……
3. 底部/行动区：……

## 三、交互要求（必须真实可用）
- 所有按钮、筛选、切换、弹窗都要有真实的响应式状态，不能是摆设。

## 四、视觉规范
- 主题色、圆角、间距、字号层级、响应式断点。

## 五、自检清单
- [ ] 页面无横向溢出，内容完整
- [ ] 无占位文案，数据真实可信
- [ ] 不引入新依赖（仅使用 vue / vue-router / lucide-vue-next / tailwindcss）`;