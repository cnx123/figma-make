// 登录态 Store: 固定演示账号 admin / 123456, 登录状态持久化到 localStorage
import { defineStore } from 'pinia';

const STORAGE_KEY = 'figma-make-auth';
const VALID_USERNAME = 'admin';
const VALID_PASSWORD = '123456';

interface AuthUser {
  username: string;
}

function readSession(): AuthUser | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw) as Partial<AuthUser> | null;
    if (data && data.username === VALID_USERNAME) return { username: data.username };
  } catch {
    /* 本地存储不可用或数据损坏时视为未登录 */
  }
  return null;
}

export const useAuthStore = defineStore('auth', {
  state: () => ({
    user: readSession() as AuthUser | null,
  }),

  getters: {
    isAuthenticated: (state) => !!state.user,
    username: (state) => state.user?.username ?? '',
  },

  actions: {
    login(username: string, password: string): { ok: boolean; error?: string } {
      const name = (username || '').trim();
      if (!name || !password) {
        return { ok: false, error: '请输入用户名和密码' };
      }
      if (name !== VALID_USERNAME || password !== VALID_PASSWORD) {
        return { ok: false, error: '用户名或密码错误，请重新输入' };
      }
      this.user = { username: name };
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(this.user));
      } catch {
        /* 忽略本地存储写入失败, 当前会话仍保持登录 */
      }
      return { ok: true };
    },

    logout() {
      this.user = null;
      try {
        localStorage.removeItem(STORAGE_KEY);
      } catch {
        /* ignore */
      }
    },
  },
});