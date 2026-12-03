<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { useRealtime } from '../composables/useRealtime';
import type { OperationSnapshot, RealtimeEvent } from '../types';

const loading = ref(true);
const snapshot = ref<OperationSnapshot>({});
let fallbackTimer: number | undefined;

async function load(): Promise<void> {
  loading.value = true;
  try {
    snapshot.value = await request<OperationSnapshot>('/admin/operations?limit=30');
  } catch (error: any) {
    ElMessage.error(error?.message || '运行诊断读取失败。');
  } finally {
    loading.value = false;
  }
}

const realtime = useRealtime((event: RealtimeEvent) => {
  if (event.event === 'snapshot' || event.event === 'update') void load();
});
function scheduleFallback(): void {
  window.clearInterval(fallbackTimer);
  if (realtime.state.value === 'connected') return;
  fallbackTimer = window.setInterval(() => { if (!document.hidden) void load(); }, 15_000);
}
watch(realtime.state, scheduleFallback);
onMounted(() => { void load(); scheduleFallback(); });
onUnmounted(() => window.clearInterval(fallbackTimer));

function sourceModeLabel(mode?: string): string {
  return mode === 'configured' ? '已配置' : mode === 'fixture' ? '本地联调' : mode === 'disabled' ? '已关闭' : mode || '—';
}
function alertLabel(code: string): string {
  const map: Record<string, string> = {
    comment_disconnect: '评论源断连',
    tts_backlog: '送音队列积压',
    worker_offline: '工作进程离线',
  };
  return map[code] || code;
}
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>运行诊断</h1>
        <p>只看需要处理的连接、设备和队列状态。</p>
      </div>
      <div class="head-actions">
        <span class="tag ok">{{ realtime.state.value === 'connected' ? '实时连接' : '轮询保护' }}</span>
        <button class="btn ghost" @click="load">刷新</button>
      </div>
    </div>

    <div v-loading="loading" class="grid">
      <article class="panel">
        <div class="panel-head">
          <div><h2>工作进程</h2><p>后台 worker 最近心跳 · {{ sourceModeLabel(snapshot.source_mode) }}</p></div>
        </div>
        <div class="panel-body list">
          <div v-for="w in snapshot.workers || []" :key="String(w.id)" class="item">
            <span class="avatar">W</span>
            <div class="item-main"><strong>{{ w.id || 'Worker' }}</strong><p>最近心跳 · 处理中</p></div>
            <span class="item-end tag ok">在线</span>
            <button class="btn ghost small">关注</button>
          </div>
          <div v-if="!(snapshot.workers || []).length" class="empty">暂无工作进程上报</div>
        </div>
      </article>

      <article class="panel">
        <div class="panel-head">
          <div><h2>运维告警</h2><p>最近 24 小时</p></div>
        </div>
        <div class="panel-body list">
          <div v-for="a in snapshot.alerts || []" :key="String(a.code)" class="item">
            <span class="avatar">!</span>
            <div class="item-main"><strong>{{ alertLabel(String(a.code)) }}</strong><p>影响场次与时间</p></div>
            <span class="item-end tag" :class="a.severity === 'error' ? 'off' : 'warn'">{{ a.severity === 'error' ? '错误' : '警告' }}</span>
          </div>
          <div v-if="!(snapshot.alerts || []).length" class="empty">暂无告警</div>
        </div>
      </article>
    </div>
  </section>
</template>
