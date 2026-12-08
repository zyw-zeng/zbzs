<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { useRealtime } from '../composables/useRealtime';
import type { DashboardData, RealtimeEvent, SessionSummary } from '../types';

const loading = ref(true);
const range = ref(7);
const roomId = ref<string | null>(null);
const source = ref<string | null>(null);
const rooms = ref<Array<{ id: string; label: string }>>([]);
const report = ref<DashboardData>({});
let fallbackTimer: number | undefined;

const summary = computed(() => report.value.summary || {});
const sessions = computed<SessionSummary[]>(() => report.value.sessions?.items || []);
const exceptions = computed(() => (report.value.exceptions?.items || []) as Array<{ code: string; count: number }>);
const trends = computed(() => (report.value.trends?.items || []) as Array<Record<string, string | number>>);

const commentOutcomes = computed(() => report.value.comment_outcomes?.items || []);
const commentTotal = computed(() => commentOutcomes.value.reduce((sum, item) => sum + (item.received || 0), 0));
const playedTotal = computed(() => commentOutcomes.value.reduce((sum, item) => sum + (item.played || 0), 0));
const replyRate = computed(() => {
  const total = commentTotal.value;
  if (!total) return '—';
  return `${((playedTotal.value / total) * 100).toFixed(1)}%`;
});
const avgLatency = computed(() => {
  const items = (report.value.playback_latency?.items || []).filter((i) => i.p50_ms != null && (i.sample_count || 0) > 0);
  if (!items.length) return '—';
  const total = items.reduce((sum, i) => sum + (i.sample_count || 0), 0);
  const weighted = items.reduce((sum, i) => sum + (i.p50_ms || 0) * (i.sample_count || 0), 0);
  const ms = weighted / total;
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`;
});

async function load(): Promise<void> {
  try {
    const params = new URLSearchParams({ range_days: String(range.value) });
    if (roomId.value) params.set('room_id', roomId.value);
    if (source.value) params.set('source', source.value);
    report.value = await request<DashboardData>(`/reports/dashboard?${params.toString()}`);
  } catch (error: any) {
    ElMessage.error(error?.message || '数据统计读取失败。');
  } finally {
    loading.value = false;
  }
}

async function loadRooms(): Promise<void> {
  try {
    const data = await request<{ items: Array<{ id: string; label: string }> }>('/rooms');
    rooms.value = data.items || [];
  } catch {
    rooms.value = [];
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
onMounted(() => { void load(); void loadRooms(); scheduleFallback(); });
onUnmounted(() => window.clearInterval(fallbackTimer));

function number(value: unknown): string {
  return typeof value === 'number' ? value.toLocaleString('zh-CN') : '0';
}
function date(value?: string | null): string {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.valueOf()) ? '—' : d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}
function statusTag(status?: string): string {
  return status === 'active' ? 'ok' : status === 'paused' ? 'warn' : 'gray';
}
function statusLabel(status?: string): string {
  return status === 'active' ? '进行中' : status === 'paused' ? '已暂停' : status === 'ended' ? '已结束' : status || '未知';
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
        <h1>数据统计</h1>
        <p>按场次、评论和送音结果判断助播是否稳定。</p>
      </div>
      <div class="toolbar">
        <select v-model="range" @change="load">
          <option :value="7">近 7 天</option>
          <option :value="30">近 30 天</option>
        </select>
        <select v-model="roomId" @change="load">
          <option :value="null">全部房间</option>
          <option v-for="room in rooms" :key="room.id" :value="room.id">{{ room.label || room.id }}</option>
        </select>
        <select v-model="source" @change="load">
          <option :value="null">全部来源</option>
          <option value="douyinlive">抖音直播</option>
          <option value="fixture">本地联调</option>
        </select>
        <button class="btn ghost" @click="load">刷新</button>
      </div>
    </div>

    <div v-loading="loading" class="metrics" style="grid-template-columns: repeat(6, 1fr);">
      <div class="panel metric"><small>助播场次</small><strong>{{ number(summary.session_count) }}</strong></div>
      <div class="panel metric"><small>评论</small><strong>{{ number(commentTotal) }}</strong></div>
      <div class="panel metric"><small>已播答复</small><strong>{{ number(summary.reply_count) }}</strong></div>
      <div class="panel metric"><small>答复率</small><strong>{{ replyRate }}</strong></div>
      <div class="panel metric"><small>平均送音</small><strong>{{ avgLatency }}</strong></div>
      <div class="panel metric"><small>异常次数</small><strong style="color:var(--warn)">{{ number(summary.incident_count) }}</strong></div>
    </div>

    <div class="grid">
      <article class="panel">
        <div class="panel-head">
          <div><h2>助播趋势</h2><p>评论与场次按天统计</p></div>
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
          <div class="panel-head"><div><h2>异常分类</h2><p>可从场次详情继续定位</p></div></div>
          <div v-if="exceptions.length" class="panel-body list">
            <div v-for="item in exceptions" :key="item.code" class="item">
              <div class="item-main"><strong>{{ exceptionLabel(item.code) }}</strong></div>
              <span class="item-end tag warn">{{ item.count }} 次</span>
            </div>
          </div>
          <div v-else class="empty">当前范围没有异常</div>
        </article>
      </aside>
    </div>

    <article class="panel" style="margin-top:16px">
      <div class="panel-head"><div><h2>场次明细</h2><p>最近 {{ sessions.length }} 场</p></div></div>
      <div v-if="sessions.length" class="table-wrap">
        <table class="table">
          <thead><tr><th>直播间</th><th>来源</th><th>开始时间</th><th>状态</th><th>已播答复</th><th>异常</th></tr></thead>
          <tbody>
            <tr v-for="s in sessions" :key="s.id">
              <td>{{ s.room_label || '未命名直播间' }}</td>
              <td>{{ s.source === 'douyinlive' ? '抖音直播' : s.source === 'fixture' ? '本地联调' : s.source || '—' }}</td>
              <td>{{ date(s.started_at) }}</td>
              <td><span class="tag" :class="statusTag(s.status)">{{ statusLabel(s.status) }}</span></td>
              <td>{{ s.reply_count }}</td>
              <td :style="s.incident_count ? 'color:var(--warn)' : ''">{{ s.incident_count }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">暂无场次记录</div>
    </article>
  </section>
</template>
