<script setup lang="ts">
import { Toaster } from 'vue-sonner';
import AppShell from '@/components/AppShell.vue';
import SandpackView from '@/components/SandpackView.vue';
import LoginView from '@/components/LoginView.vue';
import { useAuthStore } from '@/stores/auth';

const authStore = useAuthStore();
// 启动时校验本地登录令牌是否仍然有效 (过期 / 被停用则回到登录页)
void authStore.refreshSession();
</script>

<template>
  <!-- 未登录: 登录页; 登录后: 工作台首页 -->
  <LoginView v-if="!authStore.isAuthenticated" />
  <AppShell v-else>
    <SandpackView />
  </AppShell>
  <Toaster position="top-center" rich-colors />
</template>
