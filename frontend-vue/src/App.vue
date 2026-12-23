<script setup lang="ts">
import { Toaster } from 'vue-sonner';
import AppShell from '@/components/AppShell.vue';
import SandpackView from '@/components/SandpackView.vue';
</script>

<template>
  <AppShell>
    <SandpackView />
  </AppShell>
  <Toaster position="top-center" rich-colors />
</template>