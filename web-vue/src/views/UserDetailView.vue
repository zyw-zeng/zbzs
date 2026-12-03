<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import { request } from '../api';

interface UserDetail {
  id: string;
  username: string;
  workspace_name?: string;
  status?: string;
  valid_until?: string;
  qualification_version: number;
}
interface Voice {
  id: string;
  label: string;
  provider: string;
  provider_voice_id: string;
  model?: string | null;
}
interface AuditItem {
  id: string;
  actor: string;
  action: string;
  reason?: string;
  changes?: Record<string, unknown>;
  created_at: string;
}
interface WorkflowData {
  id: string;
  name: string;
  app_id: string;
}

const route = useRoute();
const router = useRouter();
const userId = route.params.userId as string;

const loading = ref(true);
const user = ref<UserDetail | null>(null);
const voices = ref<Voice[]>([]);
const workflow = ref<WorkflowData | null>(null);
const audit = ref<AuditItem[]>([]);

const validityOpen = ref(false);
const validityLoading = ref(false);
const validityForm = reactive({ valid_until: '' });

function key(): string {
  return crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
}
function date(value?: string): string {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.valueOf()) ? '—' : d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}
function day(value?: string): string {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.valueOf()) ? '—' : d.toLocaleDateString('zh-CN');
}
function statusTag(status?: string): string {
  return status === 'active' ? 'ok' : status === 'expired' ? 'off' : status === 'due_soon' ? 'warn' : 'gray';
}
function statusLabel(status?: string): string {
  return status === 'active' ? '有效' : status === 'expired' ? '已过期' : status === 'due_soon' ? '待续期' : status === 'disabled' ? '已停用' : status || '未知';
}
function actionLabel(action: string): string {
  const map: Record<string, string> = {
    create_user: '创建账号', change_validity: '修改有效期', disable: '停用账号', reactivate: '恢复账号',
    reset_password: '重置密码', create_room_grant: '录入房间授权', update_room_grant: '修改房间授权', revoke_room_grant: '撤销房间授权',
  };
  return map[action] || action;
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [u, v, w, a] = await Promise.all([
      request<UserDetail>(`/admin/users/${userId}`),
      request<{ items: Voice[] }>(`/admin/users/${userId}/voice-profiles?limit=50`),
      request<WorkflowData | null>(`/admin/users/${userId}/workflow`),
      request<{ items: AuditItem[] }>(`/admin/users/${userId}/audit?limit=40`),
    ]);
    user.value = u;
    voices.value = v.items || [];
    workflow.value = w;
    audit.value = a.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '用户详情读取失败。');
  } finally {
    loading.value = false;
  }
}

async function saveValidity(): Promise<void> {
  if (!validityForm.valid_until) {
    ElMessage.warning('请选择新的有效期。');
    return;
  }
  validityLoading.value = true;
  try {
    await request(`/admin/users/${userId}`, {
      method: 'PATCH',
      body: JSON.stringify({
        valid_until: validityForm.valid_until,
        expected_qualification_version: user.value?.qualification_version ?? null,
        expected_workspace_id: null,
      }),
    }, false);
    ElMessage.success('有效期已更新。');
    validityOpen.value = false;
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '更新失败。');
  } finally {
    validityLoading.value = false;
  }
}

async function resetPassword(): Promise<void> {
  try {
    await ElMessageBox.confirm(`确定重置 ${user.value?.username} 的密码吗？`, '重置密码', { type: 'warning' });
    const data = await request<{ initial_password?: string }>(`/admin/users/${userId}/reset-password`, {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ reason: '管理员操作' }),
    }, false);
    if (data.initial_password) {
      ElMessageBox.alert(`新密码：${data.initial_password}`, '密码已重置', { confirmButtonText: '我已保存' });
    }
  } catch {
    /* 取消 */
  }
}

onMounted(load);
</script>

<template>
  <section v-loading="loading">
    <div class="head">
      <div>
        <button class="btn ghost small" @click="router.push('/users')">← 返回用户列表</button>
        <h1 style="margin-top:12px">{{ user?.workspace_name || user?.username || '用户详情' }}</h1>
        <p v-if="user">账号：{{ user.username }} · <span class="tag" :class="statusTag(user.status)">{{ statusLabel(user.status) }}</span> · 有效期至 {{ day(user.valid_until) }}</p>
      </div>
      <div class="head-actions">
        <button class="btn" @click="validityOpen = true">修改有效期</button>
        <button class="btn" @click="resetPassword">重置密码</button>
      </div>
    </div>

    <div class="grid">
      <div class="stack">
        <article class="panel">
          <div class="panel-head"><div><h2>基本信息</h2><p>账号、资格与最近活动。</p></div></div>
          <div class="panel-body list">
            <div class="item"><div class="item-main"><strong>登录账号</strong></div><span class="item-end">{{ user?.username }}</span></div>
            <div class="item"><div class="item-main"><strong>工作区</strong></div><span class="item-end">{{ user?.workspace_name || '—' }}</span></div>
            <div class="item"><div class="item-main"><strong>资格状态</strong></div><span class="item-end tag" :class="statusTag(user?.status)">{{ statusLabel(user?.status) }}</span></div>
            <div class="item"><div class="item-main"><strong>有效期至</strong></div><span class="item-end">{{ day(user?.valid_until) }}</span></div>
          </div>
        </article>
      </div>

      <aside class="stack">
        <article class="panel">
          <div class="panel-head"><div><h2>能力分配</h2><p>音色、工作流与额度。</p></div></div>
          <div class="panel-body list">
            <div class="item"><div class="item-main"><strong>绑定工作流</strong></div><span class="item-end">{{ workflow?.name || '未分配' }}</span></div>
            <div class="item"><div class="item-main"><strong>工作流应用 ID</strong></div><span class="item-end mono">{{ workflow?.app_id || '—' }}</span></div>
            <div class="item"><div class="item-main"><strong>已分配音色</strong></div><span class="item-end tag blue">{{ voices.length }} 个</span></div>
            <div v-for="v in voices.slice(0, 6)" :key="v.id" class="item">
              <div class="item-main"><strong>{{ v.label }}</strong><p>{{ v.provider }} · {{ v.provider_voice_id }}</p></div>
            </div>
          </div>
        </article>

        <article class="panel">
          <div class="panel-head"><div><h2>审计日志</h2><p>账号与配置变更记录。</p></div></div>
          <div v-if="audit.length" class="panel-body list">
            <div v-for="item in audit" :key="item.id" class="item">
              <span class="avatar">{{ actionLabel(item.action).slice(0, 1) }}</span>
              <div class="item-main"><strong>{{ actionLabel(item.action) }}</strong><p>操作人 {{ item.actor }} · {{ date(item.created_at) }}</p></div>
            </div>
          </div>
          <div v-else class="empty">暂无审计记录</div>
        </article>
      </aside>
    </div>

    <el-dialog v-model="validityOpen" title="修改有效期" width="420px" destroy-on-close>
      <div class="form-field"><label class="form-label">有效期至</label><el-date-picker v-model="validityForm.valid_until" type="date" value-format="YYYY-MM-DD" style="width: 100%" /></div>
      <template #footer>
        <button class="btn" @click="validityOpen = false">取消</button>
        <button class="btn primary" :disabled="validityLoading" @click="saveValidity">保存</button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
</style>
