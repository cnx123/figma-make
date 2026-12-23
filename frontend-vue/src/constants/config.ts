// SSE / API 配置 (后端为 FastAPI, 通过 Vite 代理 /api -> localhost:7002)
export const API_BASE_URL = '';

export const SSE_CONFIG = {
  keepAlivePrefix: ':',
  dataPrefix: 'data:',
  eventSeparator: '\n\n',
} as const;