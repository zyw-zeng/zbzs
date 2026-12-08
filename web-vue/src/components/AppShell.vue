<script setup lang="ts">
import { computed } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useAuth } from '../auth';
import UiDialogHost from './UiDialogHost.vue';

const route = useRoute();
const router = useRouter();
const auth = useAuth();

const isAdmin = computed(() => auth.role.value === 'platform_admin');

const nav = computed(() =>
  isAdmin.value
    ? [
        { label: '平台总览', to: '/dashboard' },
        { label: '用户管理', to: '/users' },
        { label: '音色管理', to: '/voices' },
        { label: '大模型配置', to: '/models' },
        { label: '数据分析', to: '/analytics' },
        { label: '运行诊断', to: '/operations' },
        { label: '供应商配置', to: '/providers' },
      ]
    : [
        { label: '直播配置', to: '/settings' },
        { label: '数据统计', to: '/stats' },
      ],
);

const username = computed(() => auth.user.value?.username || '');

async function logout() {
  await auth.logout();
  router.push('/login');
}
</script>

<template>
  <div>
    <header class="top">
      <div class="top-inner">
        <RouterLink to="/dashboard" class="brand">
          <span class="mark">{{ isAdmin ? '管' : '播' }}</span>
          <span>直播助手</span>
        </RouterLink>
        <nav class="nav">
          <RouterLink
            v-for="item in nav"
            :key="item.to"
            :to="item.to"
            :class="{ active: route.path === item.to }"
          >
            {{ item.label }}
          </RouterLink>
        </nav>
        <div class="user">
          {{ username }} · {{ isAdmin ? '平台管理员' : '直播用户' }} · <span class="tag ok">实时连接</span>
          <button class="logout" @click="logout">退出</button>
        </div>
      </div>
    </header>
    <main class="main">
      <RouterView />
    </main>
    <UiDialogHost />
  </div>
</template>
