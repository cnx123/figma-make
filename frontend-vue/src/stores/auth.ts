// 登录态 Store: 对接后端真实账号体系 (/api/auth/login), 令牌与用户信息持久化到 localStorage
import { defineStore } from 'pinia';
import type { AuthUser } from '@/types';
import {
  ApiError, fetchMe, loginUser, logoutUser,
} from '@/services/api';

const STORAGE_KEY = 'figma-make-auth';

interface PersistedSession {
  user: AuthUser;
  token: string;
}

function normalizeUser(raw: unknown): AuthUser | null {
  if (!raw || typeof raw !== 'object') return null;
  const data = raw as Partial<AuthUser>;
  const username = typeof data.username === 'string' ? data.username.trim() : '';
  if (!username) return null;
  const role = data.role === 'admin' ? 'admin' : 'user';
  return {
    username,
    displayName: typeof data.displayName === 'string' && data.displayName.trim() ? data.displayName : username,
    role,
    enabled: data.enabled !== false,
  };
}

function readSession(): PersistedSession | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw) as Partial<PersistedSession> | null;
    const user = normalizeUser(data?.user);
    const token = typeof data?.token === 'string' ? data.token : '';
    if (user && token) return { user, token };
  } catch {
    /* 本地存储不可用或数据损坏时视为未登录 */
  }
  return null;
}

function writeSession(session: PersistedSession | null): void {
  try {
    if (session) localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
    else localStorage.removeItem(STORAGE_KEY);
  } catch {
    /* 忽略本地存储写入失败, 当前会话仍保持登录 */
  }
}

export const useAuthStore = defineStore('auth', {
  state: () => {
    const session = readSession();
    return {
      user: session?.user ?? null as AuthUser | null,
      token: session?.token ?? '',
    };
  },

  getters: {
    isAuthenticated: (state) => !!state.user && !!state.token,
    isAdmin: (state) => state.user?.role === 'admin',
    username: (state) => state.user?.username ?? '',
    displayName: (state) => state.user?.displayName || state.user?.username || '',
    role: (state) => state.user?.role ?? 'user',
  },

  actions: {
    persist() {
      writeSession(this.user && this.token ? { user: this.user, token: this.token } : null);
    },

    clearSession() {
      this.user = null;
      this.token = '';
      writeSession(null);
    },

    async login(username: string, password: string): Promise<{ ok: boolean; error?: string }> {
      const name = (username || '').trim();
      if (!name || !password) {
        return { ok: false, error: '请输入用户名和密码' };
      }
      try {
        const result = await loginUser(name, password);
        this.user = result.user;
        this.token = result.token;
        this.persist();
        return { ok: true };
      } catch (error) {
        const message = error instanceof Error && error.message
          ? error.message
          : '登录失败，请检查网络或稍后重试';
        return { ok: false, error: message };
      }
    },

    /** 校验本地令牌是否仍有效 (令牌过期 / 账号被停用 / 被删除时清理登录态) */
    async refreshSession(): Promise<void> {
      if (!this.user || !this.token) return;
      try {
        const user = await fetchMe();
        this.user = user;
        this.persist();
      } catch (error) {
        if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
          this.clearSession();
        }
        // 网络异常时保留本地登录态, 不主动退出
      }
    },

    async logout(): Promise<void> {
      const hadToken = !!this.token;
      this.clearSession();
      if (hadToken) {
        try {
          await logoutUser();
        } catch {
          /* 退出接口失败不影响本地清理登录态 */
        }
      }
    },
  },
});
