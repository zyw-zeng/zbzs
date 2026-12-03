<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { request } from '../api';

interface ProviderConfigItem {
  provider: string;
  label: string;
  configured: boolean;
  api_key_masked: string;
  has_key: boolean;
  endpoint: string;
  model: string;
}

const rows = ref<ProviderConfigItem[]>([]);
const loading = ref(false);
const editing = ref<ProviderConfigItem | null>(null);
const editOpen = ref(false);
const saving = ref(false);
const form = reactive({ api_key: '', endpoint: '', model: '' });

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
  form.model = row.model;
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
    ElMessage.success('配置已保存，下次语音合成生效。');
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
        <p>维护各语音合成供应商的 API Key，随时可更换，无需重启服务。</p>
      </div>
      <button class="btn ghost" @click="load">刷新</button>
    </div>

    <article class="panel">
      <div v-if="rows.length" class="table-wrap">
        <table class="table">
          <thead><tr><th>供应商</th><th>状态</th><th>API Key</th><th>端点</th><th>模型</th><th></th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.provider">
              <td><strong>{{ row.label }}</strong></td>
              <td>
                <span class="tag" :class="row.configured ? 'ok' : (row.has_key ? 'warn' : 'off')">
                  {{ row.configured ? '已配置' : (row.has_key ? '待校验' : '未配置') }}
                </span>
              </td>
              <td><span style="font-family: ui-monospace, monospace">{{ row.api_key_masked || '—' }}</span></td>
              <td><span style="font-family: ui-monospace, monospace; font-size: 12px">{{ row.endpoint || '—' }}</span></td>
              <td><span style="font-family: ui-monospace, monospace">{{ row.model || '—' }}</span></td>
              <td><button class="btn ghost small" @click="openEdit(row)">配置</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">{{ loading ? '加载中…' : '暂无供应商' }}</div>
    </article>

    <el-dialog v-model="editOpen" :title="`配置 ${editing?.label || ''}`" width="480px" destroy-on-close>
      <div class="form-field">
        <label class="form-label">API Key</label>
        <input v-model="form.api_key" class="form-input" placeholder="留空则保持现有 Key" autocomplete="off" />
        <p class="hint">留空 = 不修改；已保存的 Key 不会回显，仅显示掩码。</p>
      </div>
      <div class="form-field">
        <label class="form-label">端点（可选）</label>
        <input v-model="form.endpoint" class="form-input" placeholder="留空则使用默认端点" />
        <p v-if="editing?.provider === 'qwen_tts'" class="hint">
          Qwen-Audio-TTS 需用业务空间域名，留空默认走 dashscope.aliyuncs.com（可能报 url error）。正确格式：
          <code>https://{"{WorkspaceId}"}.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/SpeechSynthesizer</code>
        </p>
      </div>
      <div class="form-field">
        <label class="form-label">模型（可选）</label>
        <input v-model="form.model" class="form-input" placeholder="留空则使用默认模型" />
      </div>
      <template #footer>
        <button class="btn" @click="editOpen = false">取消</button>
        <button class="btn primary" :disabled="saving" @click="save">{{ saving ? '保存中' : '保存' }}</button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.hint {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 12px;
}
</style>
