<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { request, requestWithMeta } from '../api';
import type { Room, VoiceProfile } from '../types';
import MerchantProductsView from './MerchantProductsView.vue';

interface SettingsState {
  default_room_id: string | null;
  voice_profile_id: string | null;
  bound_model?: { id: string; name: string; provider: string; model: string } | null;
  revision: number;
}

interface DeviceStatus {
  online_devices: number;
  usb_ready_devices: number;
  latest_online_at: string | null;
}

interface ProviderUsage {
  minimax?: { used: number; limit: number | null };
  deepseek?: { used: number; limit: number | null };
}

interface AudioReadiness {
  status: string;
  faq: { published: number; prepared: number };
  narration: { published: number; prepared: number };
}

const loading = ref(true);
const saving = ref(false);
const auditioning = ref<string | null>(null);
const roomLink = ref('');
const connecting = ref(false);
const etag = ref('');
const rooms = ref<Room[]>([]);
const voices = ref<VoiceProfile[]>([]);
const form = reactive<SettingsState>({ default_room_id: null, voice_profile_id: null, revision: 0 });
const device = ref<DeviceStatus | null>(null);
const usage = ref<ProviderUsage | null>(null);
const readiness = ref<AudioReadiness | null>(null);
const activeTab = ref('setup');

const selectedRoom = computed(() => rooms.value.find((r) => r.id === form.default_room_id) || null);

const authStatus = computed(() => {
  const room = selectedRoom.value;
  if (!room) return null;
  if (room.authorized === false) return { text: '未授权', tone: 'off' };
  const playback = room.allow_playback ? '可送音' : '仅观察';
  return { text: `已授权 · ${playback}`, tone: room.allow_playback ? 'ok' : 'warn' };
});

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [settings, voiceData, roomData] = await Promise.all([
      requestWithMeta<SettingsState>('/settings'),
      request<{ items: VoiceProfile[] }>('/voice-profiles'),
      request<{ items: Room[] }>('/rooms'),
    ]);
    Object.assign(form, settings.data);
    etag.value = settings.headers.get('ETag') || '';
    voices.value = voiceData.items || [];
    rooms.value = roomData.items || [];
    if (!form.voice_profile_id && voices.value.length) {
      form.voice_profile_id = voices.value[0].id;
    }
  } catch (error: any) {
    ElMessage.error(error?.message || '配置读取失败。');
  } finally {
    loading.value = false;
  }
  void loadRuntime();
}

async function save(): Promise<void> {
  saving.value = true;
  try {
    const result = await requestWithMeta<SettingsState>('/settings', {
      method: 'PATCH',
      headers: { 'If-Match': etag.value },
      body: JSON.stringify({ voice_profile_id: form.voice_profile_id, reply_model_mode: 'assist' }),
    });
    Object.assign(form, result.data);
    etag.value = result.headers.get('ETag') || etag.value;
    ElMessage.success('配置已保存，Android 下次同步时会自动生效。');
  } catch (error: any) {
    ElMessage.error(error?.message || '保存失败，请刷新后重试。');
  } finally {
    saving.value = false;
  }
}

async function connectRoom(): Promise<void> {
  const link = roomLink.value.trim();
  if (!link) { ElMessage.warning('请输入直播间链接或房间号。'); return; }
  connecting.value = true;
  try {
    await request('/rooms/connect', { method: 'POST', body: JSON.stringify({ link }) }, false);
    ElMessage.success('直播间已连接并设为默认。');
    roomLink.value = '';
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '连接直播间失败。');
  } finally {
    connecting.value = false;
  }
}

async function audition(voiceId: string | null): Promise<void> {
  if (!voiceId) return;
  auditioning.value = voiceId;
  try {
    const data = await request<{ format: string; wav_base64: string; duration_ms: number }>(
      `/voice-profiles/${voiceId}/preview`, { method: 'POST', body: '{}' }, false);
    const bytes = Uint8Array.from(atob(data.wav_base64), (c) => c.charCodeAt(0));
    const blob = new Blob([bytes], { type: 'audio/wav' });
    const url = URL.createObjectURL(blob);
    const audio = new Audio(url);
    audio.onended = () => URL.revokeObjectURL(url);
    audio.onerror = () => URL.revokeObjectURL(url);
    await audio.play();
  } catch (error: any) {
    ElMessage.error(error?.message || '试听失败。');
  } finally {
    auditioning.value = null;
  }
}

async function loadRuntime(): Promise<void> {
  try {
    const [d, u] = await Promise.all([
      request<DeviceStatus>('/reports/device-status'),
      request<ProviderUsage>('/provider-usage'),
    ]);
    device.value = d;
    usage.value = u;
  } catch {
    device.value = null;
    usage.value = null;
  }
  const roomId = form.default_room_id;
  if (!roomId) {
    readiness.value = null;
    return;
  }
  try {
    readiness.value = await request<AudioReadiness>(`/rooms/${roomId}/audio-readiness`);
  } catch {
    readiness.value = null;
  }
}

onMounted(load);
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>直播配置</h1>
        <p>配置直播间、商品与运行状态，保存后 Android 端自动同步。</p>
      </div>
    </div>

    <el-tabs v-model="activeTab">
      <el-tab-pane label="直播配置" name="setup">
        <div class="toolbar" style="justify-content: flex-end; margin-bottom: 16px;">
          <button class="btn primary" :disabled="saving" @click="save">{{ saving ? '保存中' : '保存配置' }}</button>
        </div>

        <div v-loading="loading" class="grid">
          <article class="panel">
            <div class="panel-head"><div><h2>直播基础</h2><p>默认房间与播放音色</p></div></div>
            <div class="panel-body">
              <div class="form-field">
                <label class="form-label">直播间链接</label>
                <div style="display:flex; gap:8px;">
                  <input v-model="roomLink" class="form-input" style="flex:1;" placeholder="例如 https://live.douyin.com/123456789 或房间号" />
                  <button class="btn ghost small" :disabled="connecting || !roomLink.trim()" @click="connectRoom">
                    {{ connecting ? '连接中…' : '连接' }}
                  </button>
                </div>
                <p v-if="authStatus" style="margin:6px 0 0; font-size:12px;">
                  当前直播间：<strong>{{ selectedRoom?.label || selectedRoom?.room_key }}</strong>
                  <span class="tag" :class="authStatus.tone" style="margin-left:6px;">{{ authStatus.text }}</span>
                  <span v-if="selectedRoom?.authorization_window?.effective_valid_until" class="muted" style="margin-left:6px;">
                    有效期至 {{ (selectedRoom.authorization_window.effective_valid_until || '').slice(0, 10) }}
                  </span>
                </p>
                <p v-else class="muted" style="margin:6px 0 0; font-size:12px;">输入直播间链接后点击「连接」，通过 douyinLive 验证并设为默认直播间。</p>
              </div>
              <div class="form-field">
                <label class="form-label">默认音色</label>
                <div style="display:flex; gap:8px;">
                  <select v-model="form.voice_profile_id" class="form-input" style="flex:1;">
                    <option :value="null" disabled>选择音色</option>
                    <option v-for="voice in voices" :key="voice.id" :value="voice.id">{{ voice.label }} · {{ voice.provider }}</option>
                  </select>
                  <button class="btn ghost small" :disabled="!form.voice_profile_id || auditioning === form.voice_profile_id" @click="audition(form.voice_profile_id)">
                    {{ auditioning === form.voice_profile_id ? '合成中…' : '试听' }}
                  </button>
                </div>
                <p class="muted" style="margin:6px 0 0; font-size:12px;">管理员下发多个音色时默认使用第一个，你可在此覆盖选择。</p>
              </div>
            </div>
          </article>

          <article class="panel">
            <div class="panel-head"><div><h2>大模型</h2><p>由平台管理员分配，全程无人介入。</p></div></div>
            <div class="panel-body list">
              <div class="item">
                <div class="item-main"><strong>绑定大模型</strong></div>
                <span class="item-end">{{ form.bound_model ? form.bound_model.name : '未分配' }}</span>
              </div>
              <div class="item">
                <div class="item-main"><strong>模型标识</strong></div>
                <span class="item-end" style="font-family: ui-monospace, monospace">{{ form.bound_model?.model || '—' }}</span>
              </div>
            </div>
          </article>
        </div>
      </el-tab-pane>

      <el-tab-pane label="商品" name="products">
        <MerchantProductsView />
      </el-tab-pane>

      <el-tab-pane label="运行状态" name="runtime">
        <article class="panel">
          <div class="panel-head">
            <div><h2>运行状态</h2><p>Android 设备、今日用量与语音准备</p></div>
            <button class="btn ghost small" @click="loadRuntime">刷新</button>
          </div>
          <div class="panel-body list">
            <div class="item">
              <div class="item-main"><strong>Android 设备</strong></div>
              <span class="item-end">{{ device ? `${device.online_devices} 在线 · ${device.usb_ready_devices} USB 就绪` : '—' }}</span>
            </div>
            <div class="item">
              <div class="item-main"><strong>语音合成（今日）</strong></div>
              <span class="item-end">{{ usage?.minimax ? `${usage.minimax.used} / ${usage.minimax.limit ?? '不限'}` : '—' }}</span>
            </div>
            <div class="item">
              <div class="item-main"><strong>大模型调用（今日）</strong></div>
              <span class="item-end">{{ usage?.deepseek ? `${usage.deepseek.used} / ${usage.deepseek.limit ?? '不限'}` : '—' }}</span>
            </div>
            <div class="item">
              <div class="item-main"><strong>FAQ 语音准备</strong><p>{{ readiness ? `已发布 ${readiness.faq.published} · 已合成 ${readiness.faq.prepared}` : '选择默认直播间后可见' }}</p></div>
              <span v-if="readiness" class="item-end"><span class="tag" :class="readiness.faq.prepared === readiness.faq.published ? 'ok' : 'warn'">{{ readiness.faq.prepared === readiness.faq.published ? '已就绪' : '合成中' }}</span></span>
            </div>
            <div class="item">
              <div class="item-main"><strong>讲解话术准备</strong><p>{{ readiness ? `已发布 ${readiness.narration.published} · 已合成 ${readiness.narration.prepared}` : '选择默认直播间后可见' }}</p></div>
              <span v-if="readiness" class="item-end"><span class="tag" :class="readiness.narration.prepared === readiness.narration.published ? 'ok' : 'warn'">{{ readiness.narration.prepared === readiness.narration.published ? '已就绪' : '合成中' }}</span></span>
            </div>
          </div>
        </article>
      </el-tab-pane>
    </el-tabs>
  </section>
</template>
