<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { request } from '../api';
import { confirmAction } from '../composables/uiDialog';
import UiModal from '../components/UiModal.vue';
import UiField from '../components/UiField.vue';
import UiInput from '../components/UiInput.vue';
import UiSelect from '../components/UiSelect.vue';

interface Voice {
  id: string;
  provider: string;
  provider_voice_id: string;
  label: string;
  model?: string | null;
  enabled?: boolean;
}
interface FetchedVoice {
  voice_id: string;
  name: string;
}

const rows = ref<Voice[]>([]);
const loading = ref(false);
const createOpen = ref(false);
const createLoading = ref(false);
const fetching = ref(false);
const previewing = ref(false);
const voiceList = ref<FetchedVoice[]>([]);
const form = reactive({ provider: 'minimax', provider_voice_id: '', label: '', model: '' });

const providerOptions = [
  { value: 'minimax', label: 'MiniMax' },
  { value: 'aliyun_cosyvoice', label: '阿里云 CosyVoice' },
  { value: 'qwen_tts', label: 'Qwen-Audio-TTS' },
];
const voiceOptions = computed(() => voiceList.value.map((voice) => ({
  value: voice.voice_id,
  label: `${voice.name} · ${voice.voice_id}`,
})));

function key(): string {
  return crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
}
function providerLabel(provider: string): string {
  return provider === 'minimax' ? 'MiniMax' : provider === 'aliyun_cosyvoice' ? '阿里云 CosyVoice' : provider === 'qwen_tts' ? 'Qwen-Audio-TTS' : provider;
}

function onProviderChange(value: string): void {
  form.provider = value;
  voiceList.value = [];
  form.provider_voice_id = '';
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await request<{ items: Voice[] }>('/admin/voices');
    rows.value = data.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '音色读取失败。');
  } finally {
    loading.value = false;
  }
}

async function createVoice(): Promise<void> {
  if (!form.provider_voice_id || !form.label) {
    ElMessage.warning('请先获取并选择音色，再填写名称。');
    return;
  }
  createLoading.value = true;
  try {
    await request('/admin/voices', {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify(form),
    }, false);
    ElMessage.success('音色已录入。');
    createOpen.value = false;
    form.provider_voice_id = '';
    form.label = '';
    form.model = '';
    voiceList.value = [];
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '录入失败。');
  } finally {
    createLoading.value = false;
  }
}

async function fetchVoices(): Promise<void> {
  fetching.value = true;
  voiceList.value = [];
  try {
    const data = await request<{ items: FetchedVoice[] }>(`/admin/provider-config/${form.provider}/voices`, { method: 'POST' }, false);
    voiceList.value = data.items || [];
    if (!voiceList.value.length) {
      ElMessage.warning('未获取到音色，请确认该供应商已配置 API Key。');
    } else {
      ElMessage.success(`获取到 ${voiceList.value.length} 个音色。`);
    }
  } catch (error: any) {
    ElMessage.error(error?.message || '获取音色失败，请先配置该供应商的 API Key。');
  } finally {
    fetching.value = false;
  }
}

function playBase64Wav(b64: string): void {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  const url = URL.createObjectURL(new Blob([bytes], { type: 'audio/wav' }));
  const audio = new Audio(url);
  audio.onended = () => URL.revokeObjectURL(url);
  void audio.play();
}

async function previewVoice(provider: string, voiceId: string, model?: string | null): Promise<void> {
  if (!voiceId) {
    ElMessage.warning('请先选择或填写音色。');
    return;
  }
  previewing.value = true;
  try {
    const data = await request<{ wav_base64: string }>('/admin/provider-config/preview', {
      method: 'POST',
      body: JSON.stringify({ provider, voice_id: voiceId, model: model || '' }),
    }, false);
    playBase64Wav(data.wav_base64);
  } catch (error: any) {
    ElMessage.error(error?.message || '试听失败。');
  } finally {
    previewing.value = false;
  }
}

async function toggleVoice(row: Voice): Promise<void> {
  const verb = row.enabled ? '停用' : '启用';
  if (!(await confirmAction(`${verb}音色「${row.label}」？`, '确认操作', { danger: Boolean(row.enabled) }))) return;
  try {
    await request(`/admin/voices/${row.id}`, {
      method: 'PATCH',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ enabled: !row.enabled }),
    }, false);
    ElMessage.success('音色状态已更新。');
    await load();
  } catch {
    /* 请求失败静默处理（与原逻辑一致） */
  }
}

onMounted(load);
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>音色管理</h1>
        <p>全局维护音色池，可自动拉取供应商音色并试听，用户详情只负责分配。</p>
      </div>
      <button class="btn primary" @click="createOpen = true">录入音色</button>
    </div>

    <article class="panel">
      <div v-if="rows.length" class="table-wrap">
        <table class="table">
          <thead><tr><th>音色</th><th>供应商</th><th>供应商音色 ID</th><th>模型</th><th>状态</th><th></th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td><strong>{{ row.label }}</strong></td>
              <td>{{ providerLabel(row.provider) }}</td>
              <td>{{ row.provider_voice_id }}</td>
              <td>{{ row.model || '—' }}</td>
              <td><span class="tag" :class="row.enabled ? 'ok' : 'gray'">{{ row.enabled ? '启用' : '停用' }}</span></td>
              <td>
                <button class="btn ghost small" @click="previewVoice(row.provider, row.provider_voice_id, row.model)">试听</button>
                <button class="btn ghost small" :class="row.enabled ? 'danger' : ''" @click="toggleVoice(row)">{{ row.enabled ? '停用' : '启用' }}</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">{{ loading ? '加载中…' : '暂无音色，请先录入' }}</div>
    </article>

    <UiModal v-model="createOpen" title="录入音色" subtitle="可自动拉取供应商音色，也可手动填写音色 ID。" size="medium">
      <div class="ui-grid">
        <UiField label="供应商">
          <UiSelect :model-value="form.provider" :options="providerOptions" placeholder="请选择供应商" @update:model-value="onProviderChange" />
        </UiField>
        <UiField label="展示名称">
          <UiInput v-model="form.label" placeholder="例如：温和女声" />
        </UiField>
        <UiField label="音色" span>
          <div class="voice-picker">
            <UiSelect v-model="form.provider_voice_id" :options="voiceOptions" placeholder="选择音色（先点「获取音色」）" />
            <button class="btn ghost small" :disabled="fetching" @click="fetchVoices">{{ fetching ? '获取中…' : '获取音色' }}</button>
          </div>
          <p class="hint">也可手动填入供应商音色 ID：</p>
          <UiInput v-model="form.provider_voice_id" placeholder="供应商音色 ID（可覆盖上面的选择）" />
        </UiField>
        <UiField label="模型（可选）" span>
          <UiInput v-model="form.model" placeholder="例如：cosyvoice-v1" />
        </UiField>
      </div>
      <template #footer>
        <button class="btn small" :disabled="previewing" @click="previewVoice(form.provider, form.provider_voice_id, form.model)">{{ previewing ? '试听中…' : '试听' }}</button>
        <button class="btn small" @click="createOpen = false">取消</button>
        <button class="btn small primary" :disabled="createLoading" @click="createVoice">{{ createLoading ? '录入中' : '录入' }}</button>
      </template>
    </UiModal>
  </section>
</template>

<style scoped>
.voice-picker {
  display: flex;
  gap: 8px;
  align-items: center;
}
.voice-picker .ui-select {
  flex: 1;
  min-width: 0;
}
.hint {
  margin: 8px 0 4px;
  color: var(--muted);
  font-size: 12px;
}
</style>
