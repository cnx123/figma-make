import { createRouter, createWebHashHistory } from 'vue-router';
import type { RouteRecordRaw } from 'vue-router';
import Welcome from './pages/Welcome.vue';

const routes: RouteRecordRaw[] = [
  { path: '/', component: Welcome },
];

const router = createRouter({
  history: createWebHashHistory(),
  routes,
});

export default router;