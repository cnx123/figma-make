import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';
import tailwindcss from '@tailwindcss/vite';
import { fileURLToPath, URL } from 'node:url';
import sandpackLocalPlugin from './vite-plugin-sandpack-local';

export default defineConfig({
  plugins: [vue(), tailwindcss(), sandpackLocalPlugin()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
    // pnpm 多副本安装时 @codemirror/* 各自带一份 @lezer/common,
    // 预构建进同一份 sandpack-vue3 会触发 lezer 内部 instanceof 失效
    // (CodeMirror 语法高亮解析时报 Cannot read properties of undefined (reading 'length')),
    // 强制去重到根 node_modules 的单份实现
    dedupe: [
      '@lezer/common',
      '@lezer/highlight',
      '@lezer/lr',
      '@lezer/html',
      '@lezer/javascript',
      '@lezer/css',
      '@codemirror/state',
      '@codemirror/view',
      '@codemirror/language',
      '@codemirror/autocomplete',
      '@codemirror/commands',
      '@codemirror/lang-css',
      '@codemirror/lang-html',
      '@codemirror/lang-javascript',
    ],
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:7002',
        changeOrigin: true,
      },
    },
  },
});