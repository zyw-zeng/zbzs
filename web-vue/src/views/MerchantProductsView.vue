<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { ElMessage, ElMessageBox } from 'element-plus';
import { request } from '../api';

interface ProductFact {
  id: string;
  room_id: string;
  product: string;
  fact: string;
  knowledge: Record<string, unknown> | null;
  knowledge_status: string;
  expires_at: string | null;
  draft_revision: number;
  published_revision: number | null;
}

interface NarrationLine {
  id: string;
  position: number;
  text: string;
  angle: string | null;
  status: string;
}

const loading = ref(true);
const products = ref<ProductFact[]>([]);
const rooms = ref<Array<{ id: string; label: string }>>([]);

const editVisible = ref(false);
const editForm = reactive({ id: '', room_id: '', product: '', fact: '', expires_at: '' });

const narrationVisible = ref(false);
const narrationProduct = ref<ProductFact | null>(null);
const narrationLines = ref<NarrationLine[]>([]);
const narrationLoading = ref(false);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [p, r] = await Promise.all([
      request<{ items: ProductFact[] }>('/products?limit=100'),
      request<{ items: Array<{ id: string; label: string }> }>('/rooms'),
    ]);
    products.value = p.items || [];
    rooms.value = r.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '商品读取失败。');
  } finally {
    loading.value = false;
  }
}

function openEdit(product?: ProductFact): void {
  if (product) {
    Object.assign(editForm, { id: product.id, room_id: product.room_id, product: product.product, fact: product.fact, expires_at: product.expires_at || '' });
  } else {
    Object.assign(editForm, { id: '', room_id: rooms.value[0]?.id || '', product: '', fact: '', expires_at: '' });
  }
  editVisible.value = true;
}

async function saveProduct(): Promise<void> {
  if (!editForm.product.trim() || !editForm.fact.trim()) { ElMessage.warning('请填写商品名和商品事实。'); return; }
  const body = { product: editForm.product.trim(), fact: editForm.fact.trim(), expires_at: editForm.expires_at || null };
  try {
    if (editForm.id) {
      await request(`/products/${editForm.id}`, { method: 'PATCH', body: JSON.stringify(body) });
    } else {
      await request('/products', { method: 'POST', body: JSON.stringify({ ...body, room_id: editForm.room_id }) });
    }
    ElMessage.success('商品已保存。');
    editVisible.value = false;
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '保存失败。');
  }
}

async function enrich(product: ProductFact): Promise<void> {
  try {
    await request(`/products/${product.id}/enrich`, { method: 'POST', body: '{}' });
    ElMessage.success('知识库已补全，请核对后确认。');
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '补全失败。');
  }
}

async function confirmKnowledge(product: ProductFact): Promise<void> {
  try {
    await request(`/products/${product.id}/knowledge`, { method: 'POST', body: '{}' });
    ElMessage.success('知识库已确认。');
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '确认失败。');
  }
}

async function openNarration(product: ProductFact): Promise<void> {
  narrationProduct.value = product;
  narrationVisible.value = true;
  await loadNarration(product.id);
}

async function loadNarration(productId: string): Promise<void> {
  narrationLoading.value = true;
  try {
    const data = await request<{ items: NarrationLine[] }>(`/products/${productId}/narration`);
    narrationLines.value = data.items || [];
  } catch (error: any) {
    ElMessage.error(error?.message || '话术读取失败。');
  } finally {
    narrationLoading.value = false;
  }
}

async function generateNarration(append: boolean): Promise<void> {
  if (!narrationProduct.value) return;
  const { value } = await ElMessageBox.prompt('本次生成条数（1~50）', append ? '追加话术' : '生成话术', { inputValue: '15' });
  const count = Number(value);
  if (!Number.isInteger(count) || count < 1 || count > 50) { ElMessage.warning('条数须为 1 至 50 的整数。'); return; }
  const path = append ? 'append' : 'generate';
  try {
    await request(`/products/${narrationProduct.value.id}/narration/${path}`, { method: 'POST', body: JSON.stringify({ count }) });
    ElMessage.success(append ? '已追加话术。' : '已生成话术。');
    await loadNarration(narrationProduct.value.id);
  } catch (error: any) {
    ElMessage.error(error?.message || '生成失败。');
  }
}

async function confirmLine(line: NarrationLine): Promise<void> {
  if (!narrationProduct.value) return;
  try {
    await request(`/products/${narrationProduct.value.id}/narration/confirm`, { method: 'POST', body: JSON.stringify({ line_ids: [line.id] }) });
    await loadNarration(narrationProduct.value.id);
  } catch (error: any) {
    ElMessage.error(error?.message || '确认失败。');
  }
}

async function confirmAll(): Promise<void> {
  if (!narrationProduct.value) return;
  try {
    await request(`/products/${narrationProduct.value.id}/narration/confirm`, { method: 'POST', body: JSON.stringify({ confirm_all: true }) });
    ElMessage.success('已一键确认全部话术。');
    await loadNarration(narrationProduct.value.id);
  } catch (error: any) {
    ElMessage.error(error?.message || '确认失败。');
  }
}

async function regenerate(line: NarrationLine): Promise<void> {
  try {
    const { value } = await ElMessageBox.prompt('填写不满意点（选填），AI 将针对性重写。', `重新生成第 ${line.position} 条`, { inputValue: '' });
    await request(`/narration-lines/${line.id}/regenerate`, { method: 'POST', body: JSON.stringify({ feedback: value || null }) });
    if (narrationProduct.value) await loadNarration(narrationProduct.value.id);
  } catch (error: any) {
    ElMessage.error(error?.message || '重新生成失败。');
  }
}

function knowledgeText(knowledge: Record<string, unknown> | null): string {
  if (!knowledge) return '未补全';
  const parts: string[] = [];
  for (const value of Object.values(knowledge)) {
    if (Array.isArray(value)) { if (value.length) parts.push(value.join('；')); }
    else if (value) parts.push(String(value));
  }
  return parts.join(' · ') || '空';
}

function roomLabel(id: string): string {
  return rooms.value.find((r) => r.id === id)?.label || id;
}

onMounted(load);
</script>

<template>
  <section v-loading="loading">
    <div class="head">
      <div>
        <h1>商品</h1>
        <p>录入商品名 + 卖点 → AI 补全核实知识库 → 生成 1~50 条讲解话术并逐条确认。</p>
      </div>
      <button class="btn primary" @click="openEdit()">新增商品</button>
    </div>

    <article class="panel">
      <div class="panel-head"><div><h2>商品列表</h2><p>{{ products.length }} 个商品</p></div></div>
      <div class="table-wrap">
        <table class="table">
          <thead><tr><th>商品</th><th>直播间</th><th>知识库</th><th>版本</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="item in products" :key="item.id">
              <td><strong>{{ item.product }}</strong><div class="muted">{{ item.fact }}</div></td>
              <td>{{ roomLabel(item.room_id) }}</td>
              <td>
                <span class="tag" :class="item.knowledge_status === 'confirmed' ? 'ok' : ''">
                  {{ item.knowledge_status === 'confirmed' ? '已确认' : item.knowledge_status === 'draft' ? '待核对' : '未补全' }}
                </span>
                <div class="muted small">{{ knowledgeText(item.knowledge) }}</div>
              </td>
              <td>草稿 v{{ item.draft_revision }}<span v-if="item.published_revision != null"> · 已发布 v{{ item.published_revision }}</span></td>
              <td>
                <div class="actions">
                  <button class="btn small" @click="openEdit(item)">编辑</button>
                  <button class="btn small" @click="enrich(item)">补全核实</button>
                  <button class="btn small" @click="confirmKnowledge(item)" :disabled="!item.knowledge">确认知识库</button>
                  <button class="btn small" @click="openNarration(item)">话术</button>
                </div>
              </td>
            </tr>
            <tr v-if="!products.length"><td colspan="5" class="muted">暂无商品，点击右上角「新增商品」。</td></tr>
          </tbody>
        </table>
      </div>
    </article>

    <el-dialog v-model="editVisible" :title="editForm.id ? '编辑商品' : '新增商品'" width="520px">
      <el-form label-width="96px">
        <el-form-item label="直播间">
          <el-select v-model="editForm.room_id" :disabled="!!editForm.id" style="width: 100%">
            <el-option v-for="room in rooms" :key="room.id" :label="room.label" :value="room.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="商品名">
          <el-input v-model="editForm.product" placeholder="如：轻行折叠椅" maxlength="80" />
        </el-form-item>
        <el-form-item label="商品事实">
          <el-input v-model="editForm.fact" type="textarea" :rows="3" maxlength="200" placeholder="写清楚用途、材质、卖点、适用人群等，便于 AI 补全核实。" />
        </el-form-item>
        <el-form-item label="到期时间">
          <el-input v-model="editForm.expires_at" placeholder="选填，留空表示无固定到期时间" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="editVisible = false">取消</el-button>
        <el-button type="primary" @click="saveProduct">保存</el-button>
      </template>
    </el-dialog>

    <el-dialog v-model="narrationVisible" :title="`讲解话术 · ${narrationProduct?.product || ''}`" width="680px">
      <div v-loading="narrationLoading">
        <p class="muted">已确认 {{ narrationLines.filter((l) => l.status === 'confirmed').length }} / {{ narrationLines.length }} 条</p>
        <div v-for="line in narrationLines" :key="line.id" class="narration-line">
          <div class="line-head">
            <span class="small muted">#{{ line.position }} · {{ line.angle || '无角度' }}</span>
            <span class="tag" :class="line.status === 'confirmed' ? 'ok' : ''">{{ line.status === 'confirmed' ? '已确认' : '待确认' }}</span>
          </div>
          <p>{{ line.text }}</p>
          <div class="actions">
            <button v-if="line.status !== 'confirmed'" class="btn small" @click="confirmLine(line)">确认</button>
            <button class="btn small" @click="regenerate(line)">重新生成</button>
          </div>
        </div>
        <p v-if="!narrationLines.length" class="muted">该商品尚未生成话术。</p>
      </div>
      <template #footer>
        <el-button @click="generateNarration(true)">追加</el-button>
        <el-button @click="generateNarration(false)">生成话术</el-button>
        <el-button type="primary" @click="confirmAll" :disabled="!narrationLines.some((l) => l.status !== 'confirmed')">一键确认</el-button>
      </template>
    </el-dialog>
  </section>
</template>
