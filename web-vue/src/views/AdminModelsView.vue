<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { confirmAction } from '../composables/uiDialog';
import UiModal from '../components/UiModal.vue';
import UiField from '../components/UiField.vue';
import UiInput from '../components/UiInput.vue';
import UiSelect from '../components/UiSelect.vue';

interface Model {
  id: string;
  name: string;
  provider: string;
  model: string;
  enabled: boolean;
  revision: number;
}

const rows = ref<Model[]>([]);
const loading = ref(false);
const createOpen = ref(false);
const createLoading = ref(false);
const form = reactive({ name: '', provider: 'bailian', model: '' });
const testing = ref<string | null>(null);

const providers = [
  { value: 'bailian', label: '阿里云百炼' },
  { value: 'deepseek', label: 'DeepSeek' },
];

function key(): string {
  return crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
}

function providerLabel(provider: string): string {
  return providers.find((p) => p.value === provider)?.label || provider;
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await request<{ items: Model[] }>('/admin/models');
    rows.value = data.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '大模型读取失败。');
  } finally {
    loading.value = false;
  }
}

async function createModel(): Promise<void> {
  if (!form.name || !form.model) {
    ElMessage.warning('请填写名称、供应商和模型标识。');
    return;
  }
  createLoading.value = true;
  try {
    await request('/admin/models', {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify(form),
    }, false);
    ElMessage.success('大模型已录入。');
    createOpen.value = false;
    form.name = '';
    form.model = '';
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '录入失败。');
  } finally {
    createLoading.value = false;
  }
}

async function toggleModel(row: Model): Promise<void> {
  const verb = row.enabled ? '停用' : '启用';
  if (!(await confirmAction(`${verb}大模型「${row.name}」？`, '确认操作', { danger: Boolean(row.enabled) }))) return;
  try {
    await request(`/admin/models/${row.id}`, {
      method: 'PATCH',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ enabled: !row.enabled }),
    }, false);
    ElMessage.success('大模型状态已更新。');
    await load();
  } catch {
    /* 请求失败静默处理（与原逻辑一致） */
  }
}

async function testModel(row: Model): Promise<void> {
  testing.value = row.provider;
  try {
    const data = await request<{ ok: boolean; reply: string }>(
      `/admin/provider-config/${row.provider}/test`, {
        method: 'POST',
        body: JSON.stringify({ model: row.model }),
      }, false);
    ElMessage.success(`连接正常：${data.reply || '模型可用'}`);
  } catch (error: any) {
    ElMessage.error(error?.message || '模型测试失败，请检查 API Key。');
  } finally {
    testing.value = null;
  }
}

onMounted(load);
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>大模型配置</h1>
        <p>全局大模型由平台统一维护（用于候选选择与生成式回复），分配后商户只读使用。</p>
      </div>
      <button class="btn primary" @click="createOpen = true">录入大模型</button>
    </div>

    <article class="panel">
      <div v-if="rows.length" class="table-wrap">
        <table class="table">
          <thead><tr><th>名称</th><th>供应商</th><th>模型标识</th><th>状态</th><th></th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td><strong>{{ row.name }}</strong></td>
              <td>{{ providerLabel(row.provider) }}</td>
              <td><span style="font-family: ui-monospace, monospace">{{ row.model }}</span></td>
              <td><span class="tag" :class="row.enabled ? 'ok' : 'gray'">{{ row.enabled ? '已启用' : '已停用' }}</span></td>
              <td>
                <button class="btn ghost small" :disabled="testing === row.provider" @click="testModel(row)">
                  {{ testing === row.provider ? '测试中…' : '测试' }}
                </button>
                <button class="btn ghost small" :class="row.enabled ? 'danger' : ''" @click="toggleModel(row)">{{ row.enabled ? '停用' : '启用' }}</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">{{ loading ? '加载中…' : '暂未录入大模型' }}</div>
    </article>

    <UiModal v-model="createOpen" title="录入大模型" subtitle="录入后可在商户详情中分配使用。" size="narrow">
      <UiField label="名称">
        <UiInput v-model="form.name" placeholder="例如：直播问答大模型" />
      </UiField>
      <UiField label="供应商">
        <UiSelect v-model="form.provider" :options="providers" placeholder="请选择供应商" />
      </UiField>
      <UiField label="模型标识">
        <UiInput v-model="form.model" placeholder="例如：qwen-max 或 deepseek-flash" />
      </UiField>
      <template #footer>
        <button class="btn small" @click="createOpen = false">取消</button>
        <button class="btn small primary" :disabled="createLoading" @click="createModel">{{ createLoading ? '录入中' : '录入' }}</button>
      </template>
    </UiModal>
  </section>
</template>
