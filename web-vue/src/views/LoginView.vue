<script setup lang="ts">
import { ref } from 'vue';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { User, Lock } from '@element-plus/icons-vue';
import { useAuth } from '../auth';

const router = useRouter();
const auth = useAuth();

const username = ref('');
const password = ref('');
const loading = ref(false);

async function submit() {
  if (!username.value || !password.value) {
    ElMessage.warning('请输入账号和密码');
    return;
  }
  loading.value = true;
  try {
    await auth.login(username.value, password.value);
    ElMessage.success('登录成功，正在进入…');
    const target = auth.role.value === 'platform_admin' ? '/dashboard' : '/settings';
    await router.push(target);
  } catch (error) {
    ElMessage.error((error as Error).message || '登录失败，请检查账号和密码');
  } finally {
    loading.value = false;
  }
}
</script>

<template>
  <div class="login">
    <div class="glow glow-a" aria-hidden="true"></div>
    <div class="glow glow-b" aria-hidden="true"></div>
    <div class="glow glow-c" aria-hidden="true"></div>

    <el-card class="card" shadow="never">
      <div class="brand">
        <div class="mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
            <path d="M3 12h2m2-4v8m5-12v16m5-12v8m2-4h2" />
          </svg>
        </div>
        <h1>直播助手</h1>
        <p class="sub">抖音无人直播 · 数据端</p>
      </div>

      <el-form @submit.prevent="submit">
        <el-form-item>
          <el-input
            v-model="username"
            size="large"
            placeholder="账号"
            autocomplete="username"
            :prefix-icon="User"
            @keyup.enter="submit"
          />
        </el-form-item>
        <el-form-item>
          <el-input
            v-model="password"
            type="password"
            size="large"
            placeholder="密码"
            autocomplete="current-password"
            show-password
            :prefix-icon="Lock"
            @keyup.enter="submit"
          />
        </el-form-item>
        <el-button type="primary" size="large" class="submit" :loading="loading" @click="submit">
          {{ loading ? '正在登录' : '登 录' }}
        </el-button>
      </el-form>

      <div class="demo">
        <span>演示账号</span>
        <code>demo_admin / Demo-admin-pass-123</code>
      </div>
    </el-card>
  </div>
</template>

<style scoped>
.login {
  position: relative;
  min-height: 100vh;
  display: grid;
  place-items: center;
  overflow: hidden;
  background: linear-gradient(160deg, #eef2ff 0%, #f8fafc 45%, #ecfdf5 100%);
}

.glow {
  position: absolute;
  border-radius: 50%;
  filter: blur(90px);
  opacity: 0.5;
  animation: float 14s ease-in-out infinite;
}
.glow-a {
  width: 420px;
  height: 420px;
  left: -120px;
  top: -100px;
  background: radial-gradient(circle, rgba(91, 124, 250, 0.35), transparent 70%);
}
.glow-b {
  width: 360px;
  height: 360px;
  right: -90px;
  bottom: -80px;
  background: radial-gradient(circle, rgba(43, 170, 119, 0.28), transparent 70%);
  animation-delay: -5s;
}
.glow-c {
  width: 300px;
  height: 300px;
  right: 22%;
  top: 8%;
  background: radial-gradient(circle, rgba(196, 181, 253, 0.3), transparent 70%);
  animation-delay: -9s;
}

@keyframes float {
  0%, 100% { transform: translate(0, 0) scale(1); }
  33% { transform: translate(30px, 24px) scale(1.06); }
  66% { transform: translate(-22px, -16px) scale(0.96); }
}

.card {
  position: relative;
  z-index: 1;
  width: min(400px, calc(100vw - 32px));
  border: 1px solid rgba(255, 255, 255, 0.6);
  border-radius: 20px;
  background: rgba(255, 255, 255, 0.72);
  backdrop-filter: blur(18px);
  -webkit-backdrop-filter: blur(18px);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.04), 0 24px 64px -16px rgba(15, 23, 42, 0.18);
  animation: enter 0.5s cubic-bezier(0.16, 1, 0.3, 1) both;
}

@keyframes enter {
  from { opacity: 0; transform: translateY(18px) scale(0.98); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}

.brand {
  text-align: center;
  margin-bottom: 20px;
}
.mark {
  width: 52px;
  height: 52px;
  margin: 0 auto 12px;
  display: grid;
  place-items: center;
  border-radius: 14px;
  background: linear-gradient(135deg, #5b7cfa, #7b8fff);
  color: #fff;
  box-shadow: 0 8px 20px -6px rgba(91, 124, 250, 0.6);
}
.mark svg {
  width: 26px;
  height: 26px;
}
h1 {
  margin: 0;
  font-size: 24px;
  letter-spacing: -0.02em;
  color: #172033;
}
.sub {
  margin: 6px 0 0;
  color: #667085;
  font-size: 13px;
}

.submit {
  width: 100%;
  margin-top: 4px;
  font-weight: 600;
  letter-spacing: 0.12em;
  border: none;
  background: linear-gradient(135deg, #5b7cfa, #7b8fff);
  box-shadow: 0 8px 20px -6px rgba(91, 124, 250, 0.55);
  transition: transform 0.15s ease, box-shadow 0.2s ease;
}
.submit:hover {
  transform: translateY(-1px);
  box-shadow: 0 12px 26px -6px rgba(91, 124, 250, 0.65);
}

.demo {
  margin-top: 18px;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #667085;
}
.demo code {
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(91, 124, 250, 0.1);
  color: #4c6ef5;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
</style>
