// Sandpack 沙箱运行时本地化插件
//
// 背景: sandpack 的 vue-ts 模板会在预览 iframe 的 Web Worker 里
// `importScripts("https://unpkg.com/typescript@<版本>/lib/typescript.js")` 拉取 TypeScript 编译器,
// 国内网络下 unpkg 经常失败, 预览就报:
//   Failed to execute 'importScripts' on 'WorkerGlobalScope': The script at
//   'https://unpkg.com/typescript@~5.6.0/lib/typescript.js' failed to load.
//
// 方案: 把 @codesandbox/sandpack-client/sandpack 下的沙箱运行时改由本地同源托管
// (开发时由 Vite 中间件直出, 构建时复制到 dist), 同时把 TS worker 改成加载本机
// node_modules/typescript 的 typescript.js, 预览不再依赖任何外网 CDN 脚本加载。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Plugin, ResolvedConfig } from 'vite';

const ROOT = fileURLToPath(new URL('.', import.meta.url));
const SANDPACK_DIR = path.resolve(ROOT, 'node_modules/@codesandbox/sandpack-client/sandpack');
const LOCAL_TYPESCRIPT = path.resolve(ROOT, 'node_modules/typescript/lib/typescript.js');
// 本地托管的 Tailwind Play CDN 脚本 (已去掉生产环境提示的 console.warn), 预览沙箱不再请求外网
const LOCAL_TAILWIND = path.resolve(ROOT, 'sandpack-assets/tailwind.js');
const SANDPACK_PREFIX = '/sandpack';
const TYPESCRIPT_PATH = `${SANDPACK_PREFIX}/typescript.js`;
const TAILWIND_PATH = `${SANDPACK_PREFIX}/tailwind.js`;
const TS_WORKER = 'typescript-transpiler.1585b49f.worker.js';
const SANDBOX_RUNTIME_RE = /^static\/js\/sandbox\.[0-9a-f]+\.js$/;
const TYPESCRIPT_CDN = 'https://cdnjs.cloudflare.com/ajax/libs/typescript/3.4.1/typescript.min.js';

const MIME_TYPES: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.mjs': 'application/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.txt': 'text/plain; charset=utf-8',
  '.xml': 'application/xml',
  '.webmanifest': 'application/manifest+json',
  '.wasm': 'application/wasm',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
};

/**
 * 改写沙箱 TS 转译器 worker: 去掉 cdnjs / unpkg 两个远程 importScripts, 改为本地同源 typescript.js
 * @param relPath 相对 sandpack 目录的路径
 * @param content 文件内容
 */
function patchSandpackFile(relPath: string, content: string): string {
  // 沙箱运行时主脚本里用 window.addEventListener("unload", ...) 做清理,
  // Chrome 已禁止 unload 监听并打印 [Violation] Permissions policy violation: unload is not allowed,
  // 改成等价的 pagehide 事件 (同样在页面卸载/跳转时触发, 且不影响 bfcache)
  if (SANDBOX_RUNTIME_RE.test(relPath)) {
    const patched = content
      .split('window.addEventListener("unload",')
      .join('window.addEventListener("pagehide",');
    // 关闭 CodeSandbox 性能遥测上报: 沙箱加载完会 POST https://col.csbops.io/data/sandpack,
    // 国内网络不可达会报 net::ERR_CONNECTION_TIMED_OUT 刷控制台; 用短路表达式直接返回已 resolved 的 Promise
    return patched
      .split('fetch("https://col.csbops.io/data/sandpack"')
      .join('Promise.resolve({ok:true})||fetch("https://col.csbops.io/data/sandpack"');
  }
  if (relPath !== TS_WORKER) return content;
  const cdnReplaced = content.replace(
    `self.importScripts("${TYPESCRIPT_CDN}")`,
    `self.importScripts("${TYPESCRIPT_PATH}")`,
  );
  // 远程分支: "3.4.1"!==o&&self.importScripts("https://unpkg.com/typescript@".concat(o,"/lib/typescript.js"));
  const unpkgPattern = /"?3\.4\.1"?!==[a-zA-Z_$][\w$]*&&self\.importScripts\("https:\/\/unpkg\.com\/typescript@"\.concat\([a-zA-Z_$][\w$]*,"\/lib\/typescript\.js"\)\);/;
  return cdnReplaced.replace(unpkgPattern, '');
}

function sandpackFile(rel: string): string | null {
  const abs = path.resolve(SANDPACK_DIR, rel);
  if (abs !== SANDPACK_DIR && !abs.startsWith(SANDPACK_DIR + path.sep)) return null;
  try {
    return fs.statSync(abs).isFile() ? abs : null;
  } catch {
    return null;
  }
}

/**
 * 沙箱运行时内部以根路径引用静态资源 (/static/js/...、/xxx.worker.js、/manifest.json 等),
 * 这里统一映射到本地 sandpack 目录; iframe 入口为 /sandpack/
 */
function resolveSandboxRequest(rawUrl: string): { file: string; rel: string } | null {
  const pathname = decodeURIComponent((rawUrl || '').split('?')[0]);
  if (pathname === SANDPACK_PREFIX || pathname === `${SANDPACK_PREFIX}/`) {
    const file = sandpackFile('index.html');
    return file ? { file, rel: 'index.html' } : null;
  }
  if (pathname === TYPESCRIPT_PATH) {
    return fs.existsSync(LOCAL_TYPESCRIPT) ? { file: LOCAL_TYPESCRIPT, rel: '__typescript__' } : null;
  }
  if (pathname === TAILWIND_PATH) {
    return fs.existsSync(LOCAL_TAILWIND) ? { file: LOCAL_TAILWIND, rel: '__tailwind__' } : null;
  }
  if (pathname.startsWith(`${SANDPACK_PREFIX}/`)) return null;
  const rel = pathname.replace(/^\/+/, '');
  if (!rel) return null;
  const file = sandpackFile(rel);
  return file ? { file, rel } : null;
}

function copyDirWithPatch(src: string, dest: string): void {
  fs.mkdirSync(dest, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const from = path.join(src, entry.name);
    const to = path.join(dest, entry.name);
    if (entry.isDirectory()) {
      copyDirWithPatch(from, to);
    } else {
      const rel = path.relative(SANDPACK_DIR, from).split(path.sep).join('/');
      if (rel.endsWith('.js')) fs.writeFileSync(to, patchSandpackFile(rel, fs.readFileSync(from, 'utf8')));
      else fs.copyFileSync(from, to);
    }
  }
}

/** 构建产物里放入同源托管的沙箱运行时 (结构与开发中间件保持一致) */
function publishSandpackRuntime(outDir: string): void {
  if (!fs.existsSync(SANDPACK_DIR)) return;
  fs.mkdirSync(outDir, { recursive: true });
  for (const entry of fs.readdirSync(SANDPACK_DIR, { withFileTypes: true })) {
    const from = path.join(SANDPACK_DIR, entry.name);
    if (entry.isDirectory()) {
      copyDirWithPatch(from, path.join(outDir, entry.name));
    } else if (entry.name === 'index.html') {
      const destDir = path.join(outDir, 'sandpack');
      fs.mkdirSync(destDir, { recursive: true });
      fs.copyFileSync(from, path.join(destDir, 'index.html'));
    } else if (entry.name.endsWith('.js')) {
      fs.writeFileSync(path.join(outDir, entry.name), patchSandpackFile(entry.name, fs.readFileSync(from, 'utf8')));
    } else {
      fs.copyFileSync(from, path.join(outDir, entry.name));
    }
  }
  if (fs.existsSync(LOCAL_TYPESCRIPT)) {
    const destDir = path.join(outDir, 'sandpack');
    fs.mkdirSync(destDir, { recursive: true });
    fs.copyFileSync(LOCAL_TYPESCRIPT, path.join(destDir, 'typescript.js'));
  }
  if (fs.existsSync(LOCAL_TAILWIND)) {
    const destDir = path.join(outDir, 'sandpack');
    fs.mkdirSync(destDir, { recursive: true });
    fs.copyFileSync(LOCAL_TAILWIND, path.join(destDir, 'tailwind.js'));
  }
}

export default function sandpackLocalPlugin(): Plugin {
  let config: ResolvedConfig | null = null;
  return {
    name: 'sandpack-local-runtime',
    configResolved(resolved) {
      config = resolved;
    },
    configureServer(server) {
      if (!fs.existsSync(SANDPACK_DIR)) return;
      server.middlewares.use((req, res, next) => {
        const method = (req.method || 'GET').toUpperCase();
        if (method !== 'GET' && method !== 'HEAD') return next();
        const hit = resolveSandboxRequest(req.url || '');
        if (!hit) return next();
        try {
          res.statusCode = 200;
          if (hit.rel === '__typescript__' || hit.rel.endsWith('.js')) {
            res.setHeader('Content-Type', MIME_TYPES['.js']);
            const body =
              hit.rel === '__typescript__'
                ? fs.readFileSync(hit.file)
                : patchSandpackFile(hit.rel, fs.readFileSync(hit.file, 'utf8'));
            res.end(body);
            return;
          }
          const ext = path.extname(hit.file).toLowerCase();
          res.setHeader('Content-Type', MIME_TYPES[ext] || 'application/octet-stream');
          res.end(fs.readFileSync(hit.file));
        } catch (err) {
          next(err as Error);
        }
      });
    },
    closeBundle() {
      if (!config) return;
      const outDir = path.resolve(config.root, config.build.outDir);
      publishSandpackRuntime(outDir);
    },
  };
}