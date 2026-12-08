<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { confirmAction } from '../composables/uiDialog';
import UiModal from '../components/UiModal.vue';
import UiField from '../components/UiField.vue';
import UiInput from '../components/UiInput.vue';

const router = useRouter();

interface ManagedUser {
  id: string;
  username: string;
  workspace_name?: string;
  status?: string;
  valid_until?: string;
  last_activity_at?: string;
  created_at?: string;
}

const rows = ref<ManagedUser[]>([]);
const loading = ref(false);
const query = ref('');
const statusFilter = ref('all');
const createOpen = ref(false);
const createLoading = ref(false);
const form = reactive({ username: '', workspace_name: '', valid_until: '' });
const initialPassword = ref('');

function key(): string {
  return crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
}
function date(value?: string): string {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.valueOf()) ? '—' : d.toLocaleDateString('zh-CN');
}
function lastActivity(value?: string): string {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.valueOf())) return '—';
  return d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}
function statusTag(status?: string): string {
  return status === 'active' ? 'ok' : status === 'expired' ? 'off' : status === 'due_soon' ? 'warn' : 'gray';
}
function statusLabel(status?: string): string {
  return status === 'active' ? '有效' : status === 'expired' ? '已过期' : status === 'due_soon' ? '待续期' : status === 'disabled' ? '已停用' : status || '未知';
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const params = new URLSearchParams({ limit: '100' });
    if (query.value) params.set('q', query.value);
    if (statusFilter.value !== 'all') params.set('status', statusFilter.value);
    const data = await request<{ items: ManagedUser[] }>(`/admin/users?${params}`);
    rows.value = data.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '用户列表读取失败。');
  } finally {
    loading.value = false;
  }
}

async function createUser(): Promise<void> {
  if (!form.username || !form.workspace_name || !form.valid_until) {
    ElMessage.warning('请填写账号、工作区和有效期。');
    return;
  }
  createLoading.value = true;
  try {
    const data = await request<ManagedUser & { initial_password?: string }>('/admin/users', {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify(form),
    }, false);
    rows.value.unshift(data);
    initialPassword.value = data.initial_password || '';
    ElMessage.success('商户账号已创建。');
    if (!initialPassword.value) closeCreate();
  } catch (error: any) {
    ElMessage.error(error?.message || '创建失败。');
  } finally {
    createLoading.value = false;
  }
}

function openCreate(): void {
  form.username = '';
  form.workspace_name = '';
  form.valid_until = '';
  initialPassword.value = '';
  createOpen.value = true;
}
function closeCreate(): void {
  createOpen.value = false;
  initialPassword.value = '';
}

async function resetPassword(row: ManagedUser): Promise<void> {
  if (!(await confirmAction(`确定重置 ${row.username} 的密码吗？`, '重置密码'))) return;
  try {
    const data = await request<{ initial_password?: string }>(`/admin/users/${row.id}/reset-password`, {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ reason: '管理员操作' }),
    }, false);
    if (data.initial_password) {
      initialPassword.value = data.initial_password;
      createOpen.value = true;
    }
    ElMessage.success('密码已重置。');
  } catch (error: any) {
    ElMessage.error(error?.message || '重置密码失败。');
  }
}

async function toggleStatus(row: ManagedUser): Promise<void> {
  const action = row.status === 'disabled' ? 'reactivate' : 'disable';
  const label = action === 'disable' ? '停用' : '恢复';
  if (!(await confirmAction(`确定${label}账号「${row.username}」吗？`, `${label}账号`, { danger: action === 'disable' }))) return;
  try {
    await request(`/admin/users/${row.id}/${action}`, {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ reason: '管理员操作' }),
    }, false);
    ElMessage.success(`账号已${label}。`);
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || `${label}失败。`);
  }
}

onMounted(load);
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>用户管理</h1>
        <p>账号、资格、资源分配和审计记录集中管理。</p>
      </div>
      <div class="toolbar">
        <input v-model="query" placeholder="搜索账号或工作区" @keyup.enter="load" />
        <select v-model="statusFilter" @change="load">
          <option value="all">全部状态</option>
          <option value="active">有效</option>
          <option value="due_soon">待续期</option>
          <option value="expired">已过期</option>
          <option value="disabled">已停用</option>
        </select>
        <button class="btn" @click="load">查询</button>
        <button class="btn primary" @click="openCreate">创建用户</button>
      </div>
    </div>

    <article class="panel">
      <div v-if="rows.length" class="table-wrap">
        <table class="table">
          <thead><tr><th>账号</th><th>工作区</th><th>状态</th><th>有效期至</th><th>最近活动</th><th></th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td><strong>{{ row.username }}</strong></td>
              <td>{{ row.workspace_name || '未命名工作区' }}</td>
              <td><span class="tag" :class="statusTag(row.status)">{{ statusLabel(row.status) }}</span></td>
              <td>{{ date(row.valid_until) }}</td>
              <td>{{ lastActivity(row.last_activity_at) }}</td>
              <td><button class="btn ghost small" @click="router.push(`/users/${row.id}`)">管理</button> <button class="btn ghost small" :class="row.status === 'disabled' ? '' : 'danger'" @click="toggleStatus(row)">{{ row.status === 'disabled' ? '恢复' : '停用' }}</button> <button class="btn ghost small" @click="resetPassword(row)">重置密码</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">{{ loading ? '加载中…' : '暂无商户账号' }}</div>
    </article>

    <UiModal v-model="createOpen" title="创建商户工作区" size="narrow">
      <div v-if="!initialPassword">
        <UiField label="登录账号">
          <UiInput v-model="form.username" placeholder="例如：shop_demo" />
        </UiField>
        <UiField label="工作区名称">
          <UiInput v-model="form.workspace_name" placeholder="例如：春日旗舰店" />
        </UiField>
        <UiField label="有效期至">
          <UiInput v-model="form.valid_until" type="date" />
        </UiField>
      </div>
      <div v-else>
        <p>账号已创建，请将初始密码安全地交给商户，关闭后不会再次显示。</p>
        <UiField label="初始密码">
          <UiInput :model-value="initialPassword" disabled />
        </UiField>
      </div>
      <template #footer>
        <button class="btn small" @click="closeCreate">取消</button>
        <button v-if="!initialPassword" class="btn small primary" :disabled="createLoading" @click="createUser">{{ createLoading ? '创建中' : '创建账号' }}</button>
        <button v-else class="btn small primary" @click="closeCreate">我已保存</button>
      </template>
    </UiModal>
  </section>
</template>
