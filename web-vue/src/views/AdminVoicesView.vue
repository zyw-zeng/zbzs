<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { request } from '../api';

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

function key(): string {
  return crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
}
function providerLabel(provider: string): string {
  return provider === 'minimax' ? 'MiniMax' : provider === 'aliyun_cosyvoice' ? '阿里云 CosyVoice' : provider === 'qwen_tts' ? 'Qwen-Audio-TTS' : provider;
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
  try {
    await ElMessageBox.confirm(`${row.enabled ? '停用' : '启用'}音色「${row.label}」？`, '确认操作', { type: row.enabled ? 'warning' : 'info' });
    await request(`/admin/voices/${row.id}`, {
      method: 'PATCH',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ enabled: !row.enabled }),
    }, false);
    ElMessage.success('音色状态已更新。');
    await load();
  } catch {
    /* 用户取消 */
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

    <el-dialog v-model="createOpen" title="录入音色" width="520px" destroy-on-close>
      <div class="form-field">
        <label class="form-label">供应商</label>
        <select v-model="form.provider" class="form-input" @change="voiceList = []; form.provider_voice_id = ''">
          <option value="minimax">MiniMax</option>
          <option value="aliyun_cosyvoice">阿里云 CosyVoice</option>
          <option value="qwen_tts">Qwen-Audio-TTS</option>
        </select>
      </div>
      <div class="form-field">
        <label class="form-label">音色</label>
        <div class="voice-picker">
          <select v-model="form.provider_voice_id" class="form-input">
            <option value="" disabled>选择音色（先点「获取音色」）</option>
            <option v-for="v in voiceList" :key="v.voice_id" :value="v.voice_id">{{ v.name }} · {{ v.voice_id }}</option>
          </select>
          <button class="btn ghost small" :disabled="fetching" @click="fetchVoices">{{ fetching ? '获取中…' : '获取音色' }}</button>
        </div>
        <p class="hint">也可手动填入供应商音色 ID：</p>
        <input v-model="form.provider_voice_id" class="form-input" placeholder="供应商音色 ID（可覆盖上面的选择）" />
      </div>
      <div class="form-field">
        <label class="form-label">展示名称</label>
        <input v-model="form.label" class="form-input" placeholder="例如：温和女声" />
      </div>
      <div class="form-field">
        <label class="form-label">模型（可选）</label>
        <input v-model="form.model" class="form-input" placeholder="例如：cosyvoice-v1" />
      </div>
      <template #footer>
        <button class="btn" :disabled="previewing" @click="previewVoice(form.provider, form.provider_voice_id, form.model)">{{ previewing ? '试听中…' : '试听' }}</button>
        <button class="btn" @click="createOpen = false">取消</button>
        <button class="btn primary" :disabled="createLoading" @click="createVoice">{{ createLoading ? '录入中' : '录入' }}</button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
.voice-picker {
  display: flex;
  gap: 8px;
  align-items: center;
}
.voice-picker .form-input {
  flex: 1;
}
.hint {
  margin: 8px 0 4px;
  color: var(--muted);
  font-size: 12px;
}
</style>
