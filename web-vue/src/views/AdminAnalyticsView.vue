<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { useRealtime } from '../composables/useRealtime';
import type { DashboardData, RealtimeEvent } from '../types';

const loading = ref(true);
const range = ref(7);
const report = ref<DashboardData>({});
let fallbackTimer: number | undefined;

const summary = computed(() => report.value.summary || {});
const exceptions = computed(() => (report.value.exceptions?.items || []) as Array<{ code: string; count: number }>);
const trends = computed(() => (report.value.trends?.items || []) as Array<Record<string, string | number>>);

async function load(): Promise<void> {
  try {
    report.value = await request<DashboardData>(`/admin/analytics/dashboard?range_days=${range.value}&overview=false`);
  } catch (error: any) {
    ElMessage.error(error?.message || '平台分析读取失败。');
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

function number(value: unknown): string {
  return typeof value === 'number' ? value.toLocaleString('zh-CN') : '0';
}
function barHeight(value: unknown, max: number): string {
  const n = Number(value) || 0;
  if (!max) return '8px';
  return `${Math.max(8, Math.round((n / max) * 100))}%`;
}
const trendMax = computed(() => {
  let max = 0;
  for (const t of trends.value) max = Math.max(max, Number(t.reply_count || t.session_count || 0));
  return max;
});
function exceptionLabel(code: string): string {
  const map: Record<string, string> = { comment_disconnect: '评论源断连', usb_interrupt: 'USB 中断', auth_change: '授权变化' };
  return map[code] || code;
}
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>数据分析</h1>
        <p>以统一筛选条件查看平台运行质量。</p>
      </div>
      <div class="toolbar">
        <select v-model="range" @change="load">
          <option :value="7">近 7 天</option>
          <option :value="30">近 30 天</option>
        </select>
        <button class="btn ghost" @click="load">刷新</button>
      </div>
    </div>

    <div v-loading="loading" class="metrics">
      <div class="panel metric"><small>场次</small><strong>{{ number(summary.session_count) }}</strong></div>
      <div class="panel metric"><small>已播答复</small><strong>{{ number(summary.reply_count) }}</strong></div>
      <div class="panel metric"><small>活跃商户</small><strong>{{ number(summary.active_users) }}</strong></div>
      <div class="panel metric"><small>异常场次</small><strong style="color:var(--warn)">{{ number(summary.incident_session_count) }}</strong></div>
    </div>

    <div class="grid">
      <article class="panel">
        <div class="panel-head">
          <div><h2>场次与答复趋势</h2><p>数据实时刷新，筛选条件保持不变。</p></div>
          <span class="tag ok">SSE 已连接</span>
        </div>
        <div v-if="trends.length" class="bars">
          <div v-for="t in trends" :key="String(t.day || t.date)" class="bar">
            <i :style="`--h:${barHeight(t.reply_count || t.session_count, trendMax)}`"></i>
            {{ String(t.day || t.date || '').slice(5) }}
          </div>
        </div>
        <div v-else class="empty">暂无趋势数据</div>
      </article>

      <aside class="stack">
        <article class="panel">
          <div class="panel-head"><div><h2>异常分类</h2><p>按当前时间范围</p></div></div>
          <div v-if="exceptions.length" class="panel-body list">
            <div v-for="item in exceptions" :key="item.code" class="item">
              <div class="item-main"><strong>{{ exceptionLabel(item.code) }}</strong></div>
              <span class="item-end tag off">{{ item.count }}</span>
            </div>
          </div>
          <div v-else class="empty">暂无异常</div>
        </article>
      </aside>
    </div>
  </section>
</template>
