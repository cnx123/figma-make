// 代码下载 (移植自原 lib/downloadCode.ts, 配置改为 Vue 3 + Vite)
import JSZip from 'jszip';
import type { SandpackFiles } from '@/types';

function generateIndexHtml(): string {
  return `<!DOCTYPE html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>Vue App</title>
    <!-- Tailwind CSS CDN (与 Sandpack 保持一致) -->
    <script src="https://cdn.tailwindcss.com"></script>
  </head>
  <body>
    <div id="app"></div>
    <script type="module" src="/src/main.ts"></script>
  </body>
</html>`;
}

function generateViteConfig(): string {
  return `import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
  },
})
`;
}

function generateTsConfig(): string {
  return `{
  "compilerOptions": {
    "target": "ES2020",
    "useDefineForClassFields": true,
    "lib": ["ES2020", "DOM", "DOM.Iterable"],
    "module": "ESNext",
    "skipLibCheck": true,
    "moduleResolution": "bundler",
    "allowImportingTsExtensions": true,
    "resolveJsonModule": true,
    "isolatedModules": true,
    "noEmit": true,
    "strict": false,
    "noUnusedLocals": false,
    "noUnusedParameters": false,
    "noFallthroughCasesInSwitch": true
  },
  "include": ["src/**/*.ts", "src/**/*.d.ts", "src/**/*.vue"],
  "references": [{ "path": "./tsconfig.node.json" }]
}
`;
}

function generateTsConfigNode(): string {
  return `{
  "compilerOptions": {
    "composite": true,
    "skipLibCheck": true,
    "module": "ESNext",
    "moduleResolution": "bundler",
    "allowSyntheticDefaultImports": true
  },
  "include": ["vite.config.ts"]
}
`;
}

function generateEnvDts(): string {
  return `/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue';
  const component: DefineComponent<{}, {}, any>;
  export default component;
}
`;
}

export async function downloadGeneratedCode(
  generatedFiles: SandpackFiles,
  templateFiles: SandpackFiles,
): Promise<void> {
  const zip = new JSZip();

  // 1. 配置文件 (Sandpack 内置但下载时需要; 模板已有的不重复覆盖)
  if (!templateFiles['/index.html']) zip.file('index.html', generateIndexHtml());
  if (!templateFiles['/vite.config.ts']) zip.file('vite.config.ts', generateViteConfig());
  if (!templateFiles['/tsconfig.json']) zip.file('tsconfig.json', generateTsConfig());
  if (!templateFiles['/tsconfig.node.json']) zip.file('tsconfig.node.json', generateTsConfigNode());
  if (!templateFiles['/src/vite-env.d.ts']) zip.file('src/vite-env.d.ts', generateEnvDts());

  // 2. 模板文件
  for (const [path, file] of Object.entries(templateFiles)) {
    zip.file(path.startsWith('/') ? path.slice(1) : path, file.code);
  }

  // 3. 生成的文件 (覆盖模板)
  for (const [path, file] of Object.entries(generatedFiles)) {
    zip.file(path.startsWith('/') ? path.slice(1) : path, file.code);
  }

  const blob = await zip.generateAsync({
    type: 'blob',
    compression: 'DEFLATE',
    compressionOptions: { level: 6 },
  });

  const timestamp = new Date()
    .toISOString()
    .replace(/[:.]/g, '-')
    .replace('T', '_')
    .slice(0, -5);
  const filename = `figma-project-vue-${timestamp}.zip`;

  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}