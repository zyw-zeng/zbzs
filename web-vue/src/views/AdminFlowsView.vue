<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { request } from '../api';

interface Workflow {
  id: string;
  name: string;
  app_id: string;
  enabled: boolean;
}

const rows = ref<Workflow[]>([]);
const loading = ref(false);
const createOpen = ref(false);
const createLoading = ref(false);
const form = reactive({ name: '', app_id: '' });

function key(): string {
  return crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const data = await request<{ items: Workflow[] }>('/admin/workflows');
    rows.value = data.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '工作流读取失败。');
  } finally {
    loading.value = false;
  }
}

async function createWorkflow(): Promise<void> {
  if (!form.name || !form.app_id) {
    ElMessage.warning('请填写工作流名称和百炼应用 ID。');
    return;
  }
  createLoading.value = true;
  try {
    await request('/admin/workflows', {
      method: 'POST',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify(form),
    }, false);
    ElMessage.success('工作流已录入。');
    createOpen.value = false;
    form.name = '';
    form.app_id = '';
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '录入失败。');
  } finally {
    createLoading.value = false;
  }
}

async function toggleWorkflow(row: Workflow): Promise<void> {
  try {
    await ElMessageBox.confirm(`${row.enabled ? '停用' : '启用'}工作流「${row.name}」？`, '确认操作', { type: row.enabled ? 'warning' : 'info' });
    await request(`/admin/workflows/${row.id}`, {
      method: 'PATCH',
      headers: { 'Idempotency-Key': key() },
      body: JSON.stringify({ enabled: !row.enabled }),
    }, false);
    ElMessage.success('工作流状态已更新。');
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
        <h1>工作流配置</h1>
        <p>全局工作流由平台统一维护，分配后商户只读使用。</p>
      </div>
      <button class="btn primary" @click="createOpen = true">录入工作流</button>
    </div>

    <article class="panel">
      <div v-if="rows.length" class="table-wrap">
        <table class="table">
          <thead><tr><th>名称</th><th>百炼应用 ID</th><th>状态</th><th></th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td><strong>{{ row.name }}</strong></td>
              <td><span style="font-family: ui-monospace, monospace">{{ row.app_id }}</span></td>
              <td><span class="tag" :class="row.enabled ? 'ok' : 'gray'">{{ row.enabled ? '已启用' : '已停用' }}</span></td>
              <td><button class="btn ghost small" :class="row.enabled ? 'danger' : ''" @click="toggleWorkflow(row)">{{ row.enabled ? '停用' : '启用' }}</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-else class="empty">{{ loading ? '加载中…' : '暂无工作流，请先录入' }}</div>
    </article>

    <el-dialog v-model="createOpen" title="录入工作流" width="460px" destroy-on-close>
      <div class="form-field"><label class="form-label">名称</label><input v-model="form.name" class="form-input" placeholder="例如：直播问答工作流" /></div>
      <div class="form-field"><label class="form-label">百炼应用 ID</label><input v-model="form.app_id" class="form-input" placeholder="例如：app_live_reply" /></div>
      <template #footer>
        <button class="btn" @click="createOpen = false">取消</button>
        <button class="btn primary" :disabled="createLoading" @click="createWorkflow">{{ createLoading ? '录入中' : '录入' }}</button>
      </template>
    </el-dialog>
  </section>
</template>
