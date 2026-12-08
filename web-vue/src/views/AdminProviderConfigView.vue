<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import UiModal from '../components/UiModal.vue';
import UiField from '../components/UiField.vue';
import UiInput from '../components/UiInput.vue';

interface ProviderConfigItem {
  provider: string;
  label: string;
  kind: string;
  configured: boolean;
  api_key_masked: string;
  has_key: boolean;
  endpoint: string;
}

const rows = ref<ProviderConfigItem[]>([]);
const loading = ref(false);
const editing = ref<ProviderConfigItem | null>(null);
const editOpen = ref(false);
const saving = ref(false);
const form = reactive({ api_key: '', endpoint: '' });

const sections = computed(() => [
  { key: 'tts', title: '语音合成', rows: rows.value.filter((r) => r.kind === 'tts') },
  { key: 'model', title: '大模型', rows: rows.value.filter((r) => r.kind === 'model') },
]);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await request<{ items: ProviderConfigItem[] }>('/admin/provider-config');
    rows.value = data.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '供应商配置读取失败。');
  } finally {
    loading.value = false;
  }
}

function openEdit(row: ProviderConfigItem): void {
  editing.value = row;
  form.api_key = '';
  form.endpoint = row.endpoint;
  editOpen.value = true;
}

async function save(): Promise<void> {
  if (!editing.value) return;
  saving.value = true;
  try {
    await request(`/admin/provider-config/${editing.value.provider}`, {
      method: 'PUT',
      body: JSON.stringify(form),
    }, false);
    ElMessage.success('配置已保存。');
    editOpen.value = false;
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '保存失败。');
  } finally {
    saving.value = false;
  }
}

onMounted(load);
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>供应商配置</h1>
        <p>维护各供应商的 API Key 与端点，随时可更换，无需重启服务。</p>
      </div>
      <button class="btn ghost" @click="load">刷新</button>
    </div>

    <article v-for="sec in sections" :key="sec.key" class="panel">
      <h2 class="section-title">{{ sec.title }}</h2>
      <div v-if="sec.rows.length" class="table-wrap">
        <table class="table">
          <thead><tr><th>供应商</th><th>状态</th><th>API Key</th><th>端点</th><th></th></tr></thead>
          <tbody>
            <tr v-for="row in sec.rows" :key="row.provider">
              <td><strong>{{ row.label }}</strong></td>
              <td>
                <span class="tag" :class="row.configured ? 'ok' : (row.has_key ? 'warn' : 'off')">
                  {{ row.configured ? '已配置' : (row.has_key ? '待校验' : '未配置') }}
                </span>
              </td>
              <td><span style="font-family: ui-monospace, monospace">{{ row.api_key_masked || '—' }}</span></td>
              <td><span style="font-family: ui-monospace, monospace; font-size: 12px">{{ row.endpoint || '—' }}</span></td>
              <td><button class="btn ghost small" @click="openEdit(row)">配置</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">{{ loading ? '加载中…' : '暂无供应商' }}</div>
    </article>

    <UiModal v-model="editOpen" :title="`配置 ${editing?.label || ''}`" size="medium">
      <UiField label="API Key" hint="留空 = 不修改；已保存的 Key 不会回显，仅显示掩码。">
        <UiInput v-model="form.api_key" type="password" placeholder="留空则保持现有 Key" />
      </UiField>
      <UiField label="端点（可选）">
        <UiInput v-model="form.endpoint" placeholder="留空则使用默认端点" />
        <p v-if="editing?.provider === 'qwen_tts'" class="hint">
          Qwen-Audio-TTS 需用业务空间域名，留空默认走 dashscope.aliyuncs.com（可能报 url error）。正确格式：
          <code>https://{"{WorkspaceId}"}.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer</code>
        </p>
      </UiField>
      <template #footer>
        <button class="btn small" @click="editOpen = false">取消</button>
        <button class="btn small primary" :disabled="saving" @click="save">{{ saving ? '保存中' : '保存' }}</button>
      </template>
    </UiModal>
  </section>
</template>

<style scoped>
.section-title {
  margin: 0 0 12px;
  font-size: 15px;
  font-weight: 600;
  color: var(--muted);
}

.hint {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 12px;
}
</style>
