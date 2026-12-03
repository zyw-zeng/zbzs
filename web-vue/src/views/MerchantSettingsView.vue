<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { ElMessage } from 'element-plus';
import { request, requestWithMeta } from '../api';
import type { Room, VoiceProfile } from '../types';

interface SettingsState {
  default_room_id: string | null;
  voice_profile_id: string | null;
  reply_model_mode: 'off' | 'observe' | 'assist';
  bound_workflow?: { id: string; name: string; app_id: string } | null;
  revision: number;
}

const loading = ref(true);
const saving = ref(false);
const etag = ref('');
const rooms = ref<Room[]>([]);
const voices = ref<VoiceProfile[]>([]);
const form = reactive<SettingsState>({ default_room_id: null, voice_profile_id: null, reply_model_mode: 'off', revision: 0 });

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
  } catch (error: any) {
    ElMessage.error(error?.message || '配置读取失败。');
  } finally {
    loading.value = false;
  }
}

async function save(): Promise<void> {
  saving.value = true;
  try {
    const result = await requestWithMeta<SettingsState>('/settings', {
      method: 'PATCH',
      headers: { 'If-Match': etag.value },
      body: JSON.stringify({ default_room_id: form.default_room_id, voice_profile_id: form.voice_profile_id, reply_model_mode: form.reply_model_mode }),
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

onMounted(load);
</script>

<template>
  <section>
    <div class="head">
      <div>
        <h1>直播配置</h1>
        <p>只保留影响直播效果的关键选项，保存后 Android 端会自动同步。</p>
      </div>
      <button class="btn primary" :disabled="saving" @click="save">{{ saving ? '保存中' : '保存配置' }}</button>
    </div>

    <div v-loading="loading" class="grid">
      <article class="panel">
        <div class="panel-head"><div><h2>直播基础</h2><p>默认房间与播放音色</p></div></div>
        <div class="panel-body">
          <div class="form-field">
            <label class="form-label">默认直播间</label>
            <select v-model="form.default_room_id" class="form-input">
              <option :value="null" disabled>选择直播间</option>
              <option v-for="room in rooms" :key="room.id" :value="room.id">{{ room.label || room.room_key }}</option>
            </select>
          </div>
          <div class="form-field">
            <label class="form-label">默认音色</label>
            <select v-model="form.voice_profile_id" class="form-input">
              <option :value="null" disabled>选择音色</option>
              <option v-for="voice in voices" :key="voice.id" :value="voice.id">{{ voice.label }} · {{ voice.provider }}</option>
            </select>
          </div>
          <div class="form-field">
            <label class="form-label">回复模式</label>
            <select v-model="form.reply_model_mode" class="form-input">
              <option value="off">仅 FAQ</option>
              <option value="observe">观察</option>
              <option value="assist">智能回复</option>
            </select>
          </div>
        </div>
      </article>

      <article class="panel">
        <div class="panel-head"><div><h2>工作流</h2><p>由平台管理员分配，全程无人介入。</p></div></div>
        <div class="panel-body list">
          <div class="item">
            <div class="item-main"><strong>绑定工作流</strong></div>
            <span class="item-end">{{ form.bound_workflow ? form.bound_workflow.name : '未分配' }}</span>
          </div>
          <div class="item">
            <div class="item-main"><strong>应用 ID</strong></div>
            <span class="item-end" style="font-family: ui-monospace, monospace">{{ form.bound_workflow?.app_id || '—' }}</span>
          </div>
        </div>
      </article>
    </div>
  </section>
</template>
