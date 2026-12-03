<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { useAuth } from '../auth';
import { useRealtime } from '../composables/useRealtime';
import type { DashboardData, OperationSnapshot, RealtimeEvent, SessionSummary } from '../types';

const router = useRouter();
const auth = useAuth();
const loading = ref(true);
const refreshing = ref(false);
const dashboard = ref<DashboardData>({});
const operations = ref<OperationSnapshot>({});
const resources = ref({ voices: 0, workflows: 0 });
let fallbackTimer: number | undefined;

const isAdmin = computed(() => auth.role.value === 'platform_admin');
const sessions = computed<SessionSummary[]>(() => dashboard.value.sessions?.items || dashboard.value.items || []);
const summary = computed(() => dashboard.value.summary || {});
const accountStatus = computed<Record<string, number>>(() => (summary.value.account_status as Record<string, number>) || {});
const trends = computed(() => (dashboard.value.trends?.items || []) as Array<Record<string, string | number>>);

const connectedLabel = computed(() =>
  realtime.state.value === 'connected' ? '实时连接' : realtime.state.value === 'reconnecting' ? '连接重试中' : '正在连接',
);

const metrics = computed(() =>
  isAdmin.value
    ? [
        { label: '当前有效用户', value: summary.value.active_users ?? accountStatus.value.active ?? 0 },
        { label: '活跃场次', value: summary.value.active_sessions ?? 0 },
        { label: '在线设备', value: summary.value.online_devices ?? 0 },
        { label: '异常场次', value: summary.value.incident_session_count ?? 0, warn: true },
      ]
    : [
        { label: '助播场次', value: summary.value.session_count ?? 0 },
        { label: '已播答复', value: summary.value.reply_count ?? 0 },
        { label: '异常次数', value: summary.value.incident_count ?? 0, warn: true },
        { label: '设备在线', value: summary.value.online_devices ?? 0 },
      ],
);

const pendingItems = computed(() => {
  if (!isAdmin.value) return [];
  const due = (accountStatus.value.due_soon ?? 0) + (accountStatus.value.expired ?? 0);
  const commentAlerts = (operations.value.alerts || []).filter((a) => String(a.code).includes('comment'));
  const items: Array<{ key: string; text: string; sub: string; tag: string; action: string; to: string }> = [];
  if (due > 0) {
    items.push({ key: 'renew', text: `${due} 个账号待续期`, sub: '到期或已过期，需续期', tag: 'warn', action: '处理', to: '/users' });
  }
  if (commentAlerts.length) {
    const count = commentAlerts.reduce((s, a) => s + (Number(a.count) || 0), 0);
    items.push({ key: 'comment', text: `评论源异常 · ${count} 个场次`, sub: '影响答复收取', tag: 'off', action: '诊断', to: '/operations' });
  }
  const incidents = Number(summary.value.incident_session_count) || 0;
  if (incidents > 0) {
    items.push({ key: 'incident', text: `异常场次 ${incidents} 个`, sub: '近 7 天累计', tag: 'warn', action: '查看', to: '/analytics' });
  }
  return items;
});

const trendMax = computed(() => {
  let max = 0;
  for (const t of trends.value) max = Math.max(max, Number(t.reply_count || t.session_count || 0));
  return max;
});
function barHeight(value: unknown): string {
  const n = Number(value) || 0;
  if (!trendMax.value) return '8px';
  return `${Math.max(8, Math.round((n / trendMax.value) * 100))}%`;
}

async function load(): Promise<void> {
  refreshing.value = true;
  try {
    const dashboardPath = isAdmin.value ? '/admin/analytics/dashboard?range_days=7&overview=true' : '/reports/dashboard?range_days=7';
    dashboard.value = await request<DashboardData>(dashboardPath);
    if (isAdmin.value) {
      const [ops, voiceData, workflowData] = await Promise.all([
        request<OperationSnapshot>('/admin/operations?limit=30'),
        request<{ items: unknown[] }>('/admin/voices'),
        request<{ items: unknown[] }>('/admin/workflows'),
      ]);
      operations.value = ops;
      resources.value = { voices: (voiceData.items || []).length, workflows: (workflowData.items || []).length };
    }
  } catch (error: any) {
    ElMessage.error(error?.message || '读取总览失败。');
  } finally {
    loading.value = false;
    refreshing.value = false;
  }
}

const realtime = useRealtime((event: RealtimeEvent) => {
  if (event.event === 'change' || event.event === 'snapshot') void load();
});

function scheduleFallback(): void {
  window.clearInterval(fallbackTimer);
  if (realtime.state.value === 'connected') return;
  fallbackTimer = window.setInterval(() => { if (!document.hidden) void load(); }, 15_000);
}
watch(realtime.state, scheduleFallback);
onMounted(() => { void load(); scheduleFallback(); });
onUnmounted(() => window.clearInterval(fallbackTimer));

function statusTag(status?: string): string {
  return status === 'active' ? 'ok' : status === 'paused' ? 'warn' : 'gray';
}
function statusLabel(status?: string): string {
  return status === 'active' ? '进行中' : status === 'paused' ? '已暂停' : status === 'ended' ? '已结束' : status || '未知';
}
function sourceLabel(source?: string): string {
  return source === 'douyinlive' ? '抖音直播' : source === 'fixture' ? '本地联调' : source || '—';
}
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>{{ isAdmin ? '平台总览' : '我的直播' }}</h1>
        <p>{{ isAdmin ? '先处理待续期和异常，再查看整体运行情况。' : '今天的直播状态、回复和设备都在这里。' }}</p>
      </div>
      <div class="head-actions">
        <span class="tag ok">{{ connectedLabel }}</span>
        <button class="btn ghost" @click="load">{{ refreshing ? '刷新中' : '刷新' }}</button>
        <button v-if="isAdmin" class="btn primary" @click="router.push('/users')">创建用户</button>
      </div>
    </div>

    <div v-loading="loading" class="metrics">
      <div v-for="m in metrics" :key="m.label" class="panel metric">
        <small>{{ m.label }}</small>
        <strong :style="m.warn ? 'color:var(--warn)' : ''">{{ m.value }}</strong>
      </div>
    </div>

    <div class="grid">
      <div class="stack">
        <article v-if="isAdmin && pendingItems.length" class="panel">
          <div class="panel-head">
            <div><h2>待处理事项</h2><p>按影响程度排序，可直接进入详情。</p></div>
            <span class="tag warn">{{ pendingItems.length }} 项</span>
          </div>
          <div class="panel-body list">
            <div v-for="item in pendingItems" :key="item.key" class="item">
              <span class="avatar">{{ item.text.slice(0, 1) }}</span>
              <div class="item-main"><strong>{{ item.text }}</strong><p>{{ item.sub }}</p></div>
              <span class="item-end"><button class="btn ghost small" @click="router.push(item.to)">{{ item.action }}</button></span>
            </div>
          </div>
        </article>

        <article class="panel">
          <div class="panel-head">
            <div><h2>最近场次</h2><p>最近 7 天 · {{ sessions.length }} 条记录</p></div>
          </div>
          <div v-if="sessions.length" class="table-wrap">
            <table class="table">
              <thead><tr><th>用户</th><th>直播间</th><th>来源</th><th>状态</th><th>答复</th><th>异常</th></tr></thead>
              <tbody>
                <tr v-for="s in sessions" :key="s.id">
                  <td>{{ s.workspace_name || '—' }}</td>
                  <td>{{ s.room_label || '未命名直播间' }}</td>
                  <td class="muted">{{ sourceLabel(s.source) }}</td>
                  <td><span class="tag" :class="statusTag(s.status)">{{ statusLabel(s.status) }}</span></td>
                  <td>{{ s.reply_count }}</td>
                  <td :style="s.incident_count ? 'color:var(--warn)' : ''">{{ s.incident_count }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="empty">暂无场次</div>
        </article>

        <article v-if="isAdmin" class="panel">
          <div class="panel-head">
            <div><h2>7 天运行趋势</h2><p>场次与答复快速对照。</p></div>
          </div>
          <div v-if="trends.length" class="bars">
            <div v-for="t in trends" :key="String(t.day || t.date)" class="bar">
              <i :style="`--h:${barHeight(t.reply_count || t.session_count)}`"></i>
              {{ String(t.day || t.date || '').slice(5) }}
            </div>
          </div>
          <div v-else class="empty">暂无趋势数据</div>
        </article>
      </div>

      <aside class="stack">
        <article v-if="isAdmin" class="panel">
          <div class="panel-head">
            <div><h2>资源概览</h2><p>全局资源分配情况。</p></div>
          </div>
          <div class="panel-body list">
            <div class="item">
              <span class="avatar">♫</span>
              <div class="item-main"><strong>音色池</strong><p>{{ resources.voices }} 个音色 · 全局维护</p></div>
              <span class="item-end tag blue">正常</span>
            </div>
            <div class="item">
              <span class="avatar">流</span>
              <div class="item-main"><strong>工作流</strong><p>{{ resources.workflows }} 个 · 分配后商户只读</p></div>
              <span class="item-end tag blue">正常</span>
            </div>
          </div>
        </article>

        <article v-if="isAdmin" class="panel">
          <div class="panel-head">
            <div><h2>账号状态</h2><p>资格与续期概览</p></div>
          </div>
          <div class="panel-body list">
            <div class="item"><div class="item-main"><strong>有效</strong></div><span class="item-end tag ok">{{ accountStatus.active ?? 0 }}</span></div>
            <div class="item"><div class="item-main"><strong>待续期</strong></div><span class="item-end tag warn">{{ accountStatus.due_soon ?? 0 }}</span></div>
            <div class="item"><div class="item-main"><strong>已过期</strong></div><span class="item-end tag off">{{ accountStatus.expired ?? 0 }}</span></div>
            <div class="item"><div class="item-main"><strong>已停用</strong></div><span class="item-end tag gray">{{ accountStatus.disabled ?? 0 }}</span></div>
          </div>
        </article>

        <article v-if="isAdmin" class="panel">
          <div class="panel-head">
            <div><h2>运行信号</h2><p>后台 worker 与实时源</p></div>
          </div>
          <div class="panel-body list">
            <div v-for="w in (operations.workers || []).slice(0, 5)" :key="String(w.id)" class="item">
              <span class="avatar">W</span>
              <div class="item-main"><strong>{{ w.id || 'Worker' }}</strong><p>最近心跳 · 处理中</p></div>
              <span class="item-end tag ok">在线</span>
            </div>
            <div v-if="!(operations.workers || []).length" class="empty">暂无 worker 上报</div>
          </div>
        </article>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.muted { color: var(--muted); }
</style>
