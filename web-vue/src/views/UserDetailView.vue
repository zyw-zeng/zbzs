<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { confirmAction } from '../composables/uiDialog';
import UiModal from '../components/UiModal.vue';
import UiField from '../components/UiField.vue';
import UiInput from '../components/UiInput.vue';

interface UserDetail {
  id: string;
  username: string;
  workspace_name?: string;
  status?: string;
  valid_until?: string;
  qualification_version: number;
}
interface VoicePoolItem {
  id: string;
  label: string;
  provider: string;
  provider_voice_id: string;
  model?: string | null;
  enabled: boolean;
}
interface AuditItem {
  id: string;
  actor: string;
  action: string;
  reason?: string;
  changes?: Record<string, unknown>;
  created_at: string;
}
interface ModelData {
  id: string;
  name: string;
  provider: string;
  model: string;
  enabled: boolean;
}

const route = useRoute();
const router = useRouter();
const userId = route.params.userId as string;

const loading = ref(true);
const user = ref<UserDetail | null>(null);
const assignedVoices = ref<VoicePoolItem[]>([]);
const voicePool = ref<VoicePoolItem[]>([]);
const voiceOpen = ref(false);
const voiceSaving = ref(false);
const voiceForm = reactive({ voice_ids: [] as string[] });
const model = ref<ModelData | null>(null);
const models = ref<ModelData[]>([]);
const modelOpen = ref(false);
const modelSaving = ref(false);
const modelForm = reactive({ model_id: '' });
const audit = ref<AuditItem[]>([]);

const validityOpen = ref(false);
const validityLoading = ref(false);
const validityForm = reactive({ valid_until: '' });

const passwordOpen = ref(false);
const newPassword = ref('');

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
    const [u, w, a] = await Promise.all([
      request<UserDetail>(`/admin/users/${userId}`),
      request<ModelData | null>(`/admin/users/${userId}/model`),
      request<{ items: AuditItem[] }>(`/admin/users/${userId}/audit?limit=40`),
    ]);
    user.value = u;
    model.value = w;
    audit.value = a.items || [];
    await loadVoicePool();
  } catch (error: any) {
    ElMessage.error(error?.message || '用户详情读取失败。');
  } finally {
    loading.value = false;
  }
}

async function loadModels(): Promise<void> {
  try {
    const data = await request<{ items: ModelData[] }>('/admin/models');
    models.value = data.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '大模型列表读取失败。');
  }
}

function openModelDialog(): void {
  modelForm.model_id = model.value?.id || '';
  loadModels();
  modelOpen.value = true;
}

async function loadVoicePool(): Promise<void> {
  try {
    const [pool, assigned] = await Promise.all([
      request<{ items: VoicePoolItem[] }>('/admin/voices'),
      request<{ voice_ids: string[] }>(`/admin/users/${userId}/voice-assignments`),
    ]);
    voicePool.value = pool.items || [];
    const ids = new Set(assigned.voice_ids || []);
    assignedVoices.value = voicePool.value.filter((v) => ids.has(v.id));
  } catch (error: any) {
    ElMessage.error(error?.message || '音色分配读取失败。');
  }
}

function openVoiceDialog(): void {
  voiceForm.voice_ids = assignedVoices.value.map((v) => v.id);
  loadVoicePool();
  voiceOpen.value = true;
}

async function saveVoices(): Promise<void> {
  voiceSaving.value = true;
  try {
    await request(`/admin/users/${userId}/voice-assignments`, {
      method: 'PUT',
      body: JSON.stringify({ voice_ids: voiceForm.voice_ids }),
    }, false);
    ElMessage.success('音色分配已更新。');
    voiceOpen.value = false;
    await loadVoicePool();
  } catch (error: any) {
    ElMessage.error(error?.message || '音色分配失败。');
  } finally {
    voiceSaving.value = false;
  }
}

async function saveModel(): Promise<void> {
  modelSaving.value = true;
  try {
    await request(`/admin/users/${userId}/model`, {
      method: 'PUT',
      body: JSON.stringify({ model_id: modelForm.model_id || null }),
    }, false);
    ElMessage.success('大模型绑定已更新。');
    modelOpen.value = false;
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '绑定失败。');
  } finally {
    modelSaving.value = false;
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
  if (!(await confirmAction(`确定重置 ${user.value?.username} 的密码吗？`, '重置密码', { danger: true }))) return;
  try {
    const data = await request<{ initial_password?: string }>(`/admin/users/${userId}/reset-password`, {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ reason: '管理员操作' }),
    }, false);
    if (data.initial_password) {
      newPassword.value = data.initial_password;
      passwordOpen.value = true;
    }
  } catch {
    /* 请求失败静默处理（与原逻辑一致） */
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
          <div class="panel-head"><div><h2>能力分配</h2><p>音色、大模型与额度。</p></div><div style="display:flex;gap:8px"><button class="btn ghost small" @click="openVoiceDialog">分配音色</button><button class="btn ghost small" @click="openModelDialog">绑定大模型</button></div></div>
          <div class="panel-body list">
            <div class="item"><div class="item-main"><strong>绑定大模型</strong></div><span class="item-end">{{ model?.name || '未分配' }}</span></div>
            <div class="item"><div class="item-main"><strong>大模型标识</strong></div><span class="item-end mono">{{ model?.model || '—' }}</span></div>
            <div class="item"><div class="item-main"><strong>已分配音色</strong></div><span class="item-end tag blue">{{ assignedVoices.length }} 个</span></div>
            <div v-for="v in assignedVoices.slice(0, 8)" :key="v.id" class="item">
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

    <UiModal v-model="validityOpen" title="修改有效期" size="narrow">
      <UiField label="有效期至">
        <UiInput v-model="validityForm.valid_until" type="date" />
      </UiField>
      <template #footer>
        <button class="btn small" @click="validityOpen = false">取消</button>
        <button class="btn small primary" :disabled="validityLoading" @click="saveValidity">保存</button>
      </template>
    </UiModal>

    <UiModal v-model="modelOpen" title="绑定大模型" size="narrow">
      <UiField label="大模型" hint="选择「解绑」则不分配；已停用的大模型不可选。">
        <!-- UiSelect 不支持逐项禁用与可选空值，故保留原生 select 并套用统一的 .ui-select 样式 -->
        <select v-model="modelForm.model_id" class="ui-select">
          <option value="">解绑（不分配）</option>
          <option v-for="m in models" :key="m.id" :value="m.id" :disabled="!m.enabled">{{ m.name }} · {{ m.model }}</option>
        </select>
      </UiField>
      <template #footer>
        <button class="btn small" @click="modelOpen = false">取消</button>
        <button class="btn small primary" :disabled="modelSaving" @click="saveModel">保存</button>
      </template>
    </UiModal>

    <UiModal v-model="voiceOpen" title="分配音色" subtitle="勾选要分配给该工作区的音色，可多选。" size="medium">
      <div v-if="voicePool.length" class="voice-check-list">
        <label v-for="v in voicePool" :key="v.id" class="voice-check-item">
          <input type="checkbox" :value="v.id" v-model="voiceForm.voice_ids" :disabled="!v.enabled" />
          <span class="voice-check-meta">
            <strong>{{ v.label }}</strong>
            <small>{{ v.provider }} · {{ v.provider_voice_id }}</small>
          </span>
          <span v-if="!v.enabled" class="tag off">已停用</span>
        </label>
      </div>
      <div v-else class="empty">暂无音色，请先到「音色管理」录入。</div>
      <template #footer>
        <button class="btn small" @click="voiceOpen = false">取消</button>
        <button class="btn small primary" :disabled="voiceSaving" @click="saveVoices">保存</button>
      </template>
    </UiModal>

    <UiModal v-model="passwordOpen" title="密码已重置" subtitle="请立即保存，关闭后不会再显示。" size="narrow">
      <UiField label="新密码">
        <UiInput :model-value="newPassword" disabled />
      </UiField>
      <template #footer>
        <button class="btn small primary" @click="passwordOpen = false">我已保存</button>
      </template>
    </UiModal>
  </section>
</template>

<style scoped>
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.voice-check-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 320px;
  overflow: auto;
}
.voice-check-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line, #dae5de);
  border-radius: 8px;
  cursor: pointer;
}
.voice-check-item:hover {
  background: var(--soft, #eef7f0);
}
.voice-check-meta {
  display: flex;
  flex-direction: column;
  line-height: 1.4;
}
.voice-check-meta small {
  color: var(--muted, #50645b);
}
</style>
