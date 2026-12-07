<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue';
import { ElMessage } from 'element-plus';
import { request, requestWithMeta } from '../api';
import { confirmAction, promptAction } from '../composables/uiDialog';
import UiModal from '../components/UiModal.vue';
import UiField from '../components/UiField.vue';
import UiInput from '../components/UiInput.vue';
import UiSelect from '../components/UiSelect.vue';
import ProductSteps from '../components/ProductSteps.vue';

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
  narration_total: number;
  narration_confirmed: number;
  narration_segments: number;
  audio_ready: number;
}

interface NarrationLine {
  id: string;
  position: number;
  text: string;
  angle: string | null;
  emotion: string | null;
  emotion_segments: Array<{ text: string; emotion: string | null }>;
  status: string;
  audio_ready: boolean;
}

const loading = ref(true);
const products = ref<ProductFact[]>([]);
const rooms = ref<Array<{ id: string; label: string }>>([]);
const roomOptions = computed(() => rooms.value.map((room) => ({ value: room.id, label: room.label })));

const editVisible = ref(false);
const editForm = reactive({ id: '', room_id: '', product: '', fact: '', expires_at: '' });

const narrationLines = ref<NarrationLine[]>([]);
const narrationLoading = ref(false);
const narrationCount = ref(15);
const generatingNarration = ref(false);
const narrationProgress = ref({ completed: 0, total: 0 });
const regeneratingNarrationId = ref<string | null>(null);

function idempotencyKey(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

async function load(): Promise<void> {
  loading.value = true;
  try {
    const [p, r] = await Promise.all([
      request<{ items: ProductFact[] }>('/products?limit=100'),
      request<{ items: Array<{ id: string; label: string }> }>('/rooms'),
    ]);
    products.value = p.items || [];
    rooms.value = r.items || [];
    selected.value = selected.value.filter((id) => products.value.some((item) => item.id === id));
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
  let created: ProductFact | null = null;
  try {
    if (editForm.id) {
      const { headers } = await requestWithMeta<ProductFact>(`/products/${editForm.id}`);
      await request(`/products/${editForm.id}`, {
        method: 'PATCH',
        body: JSON.stringify(body),
        headers: { 'If-Match': headers.get('etag') || '', 'Idempotency-Key': idempotencyKey('product-edit') },
      });
    } else {
      created = await request<ProductFact>('/products', {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey('product-create') },
        body: JSON.stringify({ ...body, room_id: editForm.room_id }),
      });
    }
    ElMessage.success(created ? '商品已创建，开始生成知识库。' : '商品已保存。');
    editVisible.value = false;
    await load();
    if (created) await openDetail(created, 'knowledge');
  } catch (error: any) {
    ElMessage.error(error?.message || '保存失败。');
  }
}

async function publishProduct(product: ProductFact): Promise<void> {
  if (!(await confirmAction(`确定发布商品「${product.product}」？请确认知识库、讲解话术与音频均已生成并确认。`, '发布商品'))) return;
  try {
    const { headers } = await requestWithMeta<ProductFact>(`/products/${product.id}`);
    await request(`/products/${product.id}/publish`, {
      method: 'POST',
      body: '{}',
      headers: { 'If-Match': headers.get('etag') || '', 'Idempotency-Key': idempotencyKey('product-publish') },
    });
    ElMessage.success('商品已发布。');
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '发布失败。');
  }
}

async function deleteProduct(product: ProductFact): Promise<void> {
  if (!(await confirmAction(`确定删除商品「${product.product}」？该商品的话术与问答将一并删除，且不可恢复。`, '删除商品', { danger: true }))) return;
  try {
    await request(`/products/${product.id}`, { method: 'DELETE' });
    ElMessage.success('商品已删除。');
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '删除失败。');
  }
}

const selected = ref<string[]>([]);
const allSelected = computed(() => products.value.length > 0 && selected.value.length === products.value.length);

function toggleAll(): void {
  selected.value = allSelected.value ? [] : products.value.map((p) => p.id);
}

async function batchDelete(): Promise<void> {
  if (!selected.value.length) return;
  if (!(await confirmAction(`确定删除选中的 ${selected.value.length} 个商品？其话术与问答将一并删除，且不可恢复。`, '批量删除', { danger: true }))) return;
  try {
    const data = await request<{ deleted: number; requested: number }>('/products/batch-delete', {
      method: 'POST',
      body: JSON.stringify({ ids: selected.value }),
    });
    ElMessage.success(`已删除 ${data.deleted} 个商品。`);
    selected.value = [];
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '批量删除失败。');
  }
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
  if (narrationProduct.value.knowledge_status !== 'confirmed') {
    ElMessage.warning('请先确认知识库。');
    return;
  }
  const count = narrationCount.value;
  if (!Number.isInteger(count) || count < 1 || count > 50) { ElMessage.warning('条数须为 1 至 50 的整数。'); return; }
  generatingNarration.value = true;
  narrationProgress.value = { completed: 0, total: count };
  detailTab.value = 'narration';
  narrationLines.value = [];
  try {
    const existingMax = append ? Math.max(0, ...narrationLines.value.map((line) => line.position)) : 0;
    if (!append) narrationLines.value = [];
    for (let index = 0; index < count; index += 1) {
      const position = existingMax + index + 1;
      const item = await request<NarrationLine>(`/products/${narrationProduct.value.id}/narration/generate-one`, {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey(`narration-one-${position}`) },
        body: JSON.stringify({ position, replace: !append && index === 0 }),
      });
      narrationLines.value = [...narrationLines.value.filter((line) => line.position !== item.position), item]
        .sort((a, b) => a.position - b.position);
      narrationProgress.value.completed = index + 1;
      if (index === 0) selectLine(item);
    }
    ElMessage.success(append ? `已追加 ${count} 条话术。` : `已生成 ${count} 条话术。`);
    await loadNarration(narrationProduct.value.id);
    if (narrationLines.value.length) selectLine(narrationLines.value[0]);
  } catch (error: any) {
    ElMessage.error(error?.message || '生成失败。');
  } finally {
    generatingNarration.value = false;
  }
}

async function confirmLine(line: NarrationLine): Promise<void> {
  if (!narrationProduct.value) return;
  try {
    await request(`/products/${narrationProduct.value.id}/narration/confirm`, {
      method: 'POST',
      headers: { 'Idempotency-Key': idempotencyKey('narration-confirm') },
      body: JSON.stringify({ line_ids: [line.id] }),
    });
    await loadNarration(narrationProduct.value.id);
  } catch (error: any) {
    ElMessage.error(error?.message || '确认失败。');
  }
}

async function confirmAll(): Promise<void> {
  if (!narrationProduct.value) return;
  if (!narrationLines.value.length) { ElMessage.warning('还没有话术，请先批量生成。'); return; }
  generatingNarration.value = true;
  try {
    await request(`/products/${narrationProduct.value.id}/narration/confirm`, {
      method: 'POST',
      headers: { 'Idempotency-Key': idempotencyKey('narration-confirm-all') },
      body: JSON.stringify({ confirm_all: true }),
    });
    await loadNarration(narrationProduct.value.id);
    ElMessage.success('已确认全部话术，正在为每条话术生成音频…');
    await generateAudioSequential(narrationProduct.value, true);
    await loadNarration(narrationProduct.value.id);
  } catch (error: any) {
    ElMessage.error(error?.message || '确认失败。');
  } finally {
    generatingNarration.value = false;
  }
}

async function regenerate(line: NarrationLine): Promise<void> {
  try {
    const value = await promptAction('填写不满意点（选填），AI 将针对性重写。', `重新生成第 ${line.position} 条`, '');
    if (value === null) return;
    regeneratingNarrationId.value = line.id;
    await request(`/narration-lines/${line.id}/regenerate`, {
      method: 'POST',
      headers: { 'Idempotency-Key': idempotencyKey('narration-regenerate') },
      body: JSON.stringify({ feedback: value || null }),
    });
    if (narrationProduct.value) await loadNarration(narrationProduct.value.id);
  } catch (error: any) {
    ElMessage.error(error?.message || '重新生成失败。');
  } finally {
    regeneratingNarrationId.value = null;
  }
}

const generatingAudio = ref(false);
const audioGeneratingLineId = ref<string | null>(null);
const audioProgress = ref({ completed: 0, total: 0 });

async function generateAudioLine(productId: string, line: NarrationLine, force = false): Promise<boolean> {
  audioGeneratingLineId.value = line.id;
  try {
    const data = await request<{ line_id: string; generated: number; total: number; new: number; audio_ready: boolean }>(
      `/products/${productId}/narration-lines/${line.id}/audio`,
      { method: 'POST', body: JSON.stringify({ force }) },
    );
    line.audio_ready = data.audio_ready;
    return data.audio_ready;
  } catch (error: any) {
    ElMessage.error(error?.message || `第 ${line.position} 条音频生成失败。`);
    return false;
  } finally {
    audioGeneratingLineId.value = null;
  }
}

async function generateAudioSequential(product: ProductFact, quiet = false): Promise<void> {
  const confirmed = narrationLines.value.filter((line) => line.status === 'confirmed');
  if (!confirmed.length) { ElMessage.warning('请先确认至少一条话术。'); return; }
  generatingAudio.value = true;
  audioProgress.value = { completed: 0, total: confirmed.length };
  try {
    for (const line of confirmed) {
      const ready = await generateAudioLine(product.id, line);
      if (ready) audioProgress.value.completed += 1;
      await loadNarration(product.id);
    }
    await load();
    if (!quiet) ElMessage.success(`讲解音频已完成：${audioProgress.value.completed}/${audioProgress.value.total} 条。`);
  } catch (error: any) {
    ElMessage.error(error?.message || '生成音频失败。');
  } finally {
    generatingAudio.value = false;
    audioGeneratingLineId.value = null;
  }
}

async function generateAudio(): Promise<void> {
  if (!narrationProduct.value) return;
  await generateAudioSequential(narrationProduct.value);
}

async function generateSelectedAudio(): Promise<void> {
  if (!narrationProduct.value || !selectedLine.value) return;
  if (selectedLine.value.status !== 'confirmed') {
    ElMessage.warning('请先确认这条话术，再生成音频。');
    return;
  }
  const line = selectedLine.value;
  const ready = await generateAudioLine(narrationProduct.value.id, line, line.audio_ready);
  await loadNarration(narrationProduct.value.id);
  await load();
  if (ready) ElMessage.success(`第 ${line.position} 条音频已就绪。`);
}

const KNOWLEDGE_KEYS = ['category', 'brand_origin', 'specs', 'selling_points', 'audience_scenes',
                        'material', 'care', 'usage', 'objections', 'differentiation'];
const KNOWLEDGE_LABELS: Record<string, string> = {
  category: '类目', brand_origin: '品牌 / 产地', specs: '规格参数', selling_points: '卖点',
  audience_scenes: '适用人群 / 场景', material: '材质 / 工艺', care: '使用注意',
  usage: '使用方法 / 步骤', objections: '常见疑虑与回应', differentiation: '差异化对比',
};
const KNOWLEDGE_LIST_KEYS = ['selling_points', 'objections'];

function knowledgeLabel(key: string): string {
  return KNOWLEDGE_LABELS[key] || key;
}

const selectedLineId = ref<string | null>(null);
const selectedLine = computed(() => narrationLines.value.find((l) => l.id === selectedLineId.value) || null);
const audioUrl = ref('');
const audioLoading = ref(false);

function selectLine(line: NarrationLine): void {
  selectedLineId.value = line.id;
  void loadLineAudio(line);
}

async function loadLineAudio(line: NarrationLine): Promise<void> {
  if (audioUrl.value) { URL.revokeObjectURL(audioUrl.value); audioUrl.value = ''; }
  audioLoading.value = true;
  try {
    const token = window.sessionStorage.getItem('zbzs.vue.access') || '';
    const response = await fetch(`/api/v1/live/narration-lines/${line.id}/audio`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!response.ok) throw new Error('audio missing');
    audioUrl.value = URL.createObjectURL(await response.blob());
  } catch {
    audioUrl.value = '';
  } finally {
    audioLoading.value = false;
  }
}

const detailVisible = ref(false);
const detailProduct = ref<ProductFact | null>(null);
// 话术相关操作始终读取详情里的最新商品，避免确认知识库后仍用旧快照
const narrationProduct = computed(() => detailProduct.value);
const detailTab = ref<string>('knowledge');
const detailStatusText = computed(() => {
  const item = detailProduct.value;
  if (!item) return '';
  const parts: string[] = [];
  parts.push(item.knowledge_status === 'confirmed' ? '知识库已确认' : item.knowledge ? '知识库待核对' : '知识库未补全');
  parts.push(item.narration_total ? `话术 ${item.narration_confirmed}/${item.narration_total}` : '话术未生成');
  if (item.narration_segments) parts.push(item.audio_ready >= item.narration_segments ? '音频已就绪' : '音频待生成');
  parts.push(item.published_revision != null ? `已发布 v${item.published_revision}` : '未发布');
  return parts.join(' · ');
});
const knowledgeForm = ref<Record<string, string> | null>(null);
const enhancePrompt = ref('');
const enhancing = ref(false);
const savingKnowledge = ref(false);

function knowledgeToForm(knowledge: Record<string, unknown> | null): Record<string, string> {
  const form: Record<string, string> = {};
  for (const key of KNOWLEDGE_KEYS) {
    const value = knowledge?.[key];
    form[key] = Array.isArray(value) ? value.join('\n') : (value ? String(value) : '');
  }
  return form;
}

function formToKnowledge(form: Record<string, string>): Record<string, unknown> {
  const knowledge: Record<string, unknown> = {};
  for (const key of KNOWLEDGE_KEYS) {
    const value = form[key]?.trim() || '';
    knowledge[key] = KNOWLEDGE_LIST_KEYS.includes(key)
      ? value.split('\n').map((s) => s.trim()).filter(Boolean)
      : value;
  }
  return knowledge;
}

async function openDetail(product: ProductFact, tab: string = 'knowledge'): Promise<void> {
  let fresh = product;
  try {
    fresh = await request<ProductFact>(`/products/${product.id}`);
  } catch {
    fresh = product;
  }
  detailProduct.value = fresh;
  knowledgeForm.value = knowledgeToForm(fresh.knowledge);
  enhancePrompt.value = '';
  detailTab.value = tab;
  detailVisible.value = true;
  selectedLineId.value = null;
  await loadNarration(fresh.id);
  if (narrationLines.value.length) selectLine(narrationLines.value[0]);
}

const STEP_ORDER = ['knowledge', 'narration', 'publish'];

function stepBack(): void {
  const index = STEP_ORDER.indexOf(detailTab.value);
  if (index > 0) detailTab.value = STEP_ORDER[index - 1];
}

function stepForward(): void {
  const index = STEP_ORDER.indexOf(detailTab.value);
  if (index >= 0 && index < STEP_ORDER.length - 1) detailTab.value = STEP_ORDER[index + 1];
}

async function enhanceKnowledge(): Promise<void> {
  if (!detailProduct.value || !knowledgeForm.value) return;
  enhancing.value = true;
  try {
    const updated = await request<ProductFact>(`/products/${detailProduct.value.id}/enrich`, {
      method: 'POST',
      body: JSON.stringify({
        prompt: enhancePrompt.value.trim() || null,
        current: formToKnowledge(knowledgeForm.value),
      }),
    });
    detailProduct.value = updated;
    knowledgeForm.value = knowledgeToForm(updated.knowledge);
    const hasContent = Object.values(updated.knowledge || {}).some((value) =>
      Array.isArray(value) ? value.length > 0 : String(value ?? '').trim() !== '');
    if (hasContent) {
      ElMessage.success('AI 已补全空白字段，已填内容保持不变。');
    } else {
      ElMessage.warning('AI 没有获得足够信息。请把「商品事实」写得更具体（用途、材质、卖点、适用人群），或直接手动填写字段。');
    }
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || 'AI 补充失败。');
  } finally {
    enhancing.value = false;
  }
}

async function saveKnowledgeDraft(): Promise<void> {
  if (!detailProduct.value || !knowledgeForm.value) return;
  savingKnowledge.value = true;
  try {
    const { headers } = await requestWithMeta<ProductFact>(`/products/${detailProduct.value.id}`);
    const updated = await request<ProductFact>(`/products/${detailProduct.value.id}/knowledge`, {
      method: 'PATCH',
      body: JSON.stringify({ knowledge: formToKnowledge(knowledgeForm.value) }),
      headers: { 'If-Match': headers.get('etag') || '' },
    });
    detailProduct.value = updated;
    ElMessage.success('知识库已保存。');
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '保存失败。');
  } finally {
    savingKnowledge.value = false;
  }
}

async function confirmKnowledgeCurrent(): Promise<void> {
  if (!detailProduct.value || !knowledgeForm.value) return;
  try {
    const updated = await request<ProductFact>(`/products/${detailProduct.value.id}/knowledge`, {
      method: 'POST',
      body: JSON.stringify({ knowledge: formToKnowledge(knowledgeForm.value) }),
    });
    detailProduct.value = updated;
    ElMessage.success('知识库已确认。');
    await load();
  } catch (error: any) {
    ElMessage.error(error?.message || '确认失败。');
  }
}

watch(detailVisible, (visible) => {
  if (!visible) {
    if (audioUrl.value) { URL.revokeObjectURL(audioUrl.value); audioUrl.value = ''; }
    selectedLineId.value = null;
  }
});

async function detailPublish(): Promise<void> {
  if (!detailProduct.value) return;
  const productId = detailProduct.value.id;
  await publishProduct(detailProduct.value);
  try {
    detailProduct.value = await request<ProductFact>(`/products/${productId}`);
  } catch {
    /* 保持原状态 */
  }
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
      <div class="panel-head"><div><h2>商品列表</h2><p>{{ products.length }} 个商品{{ selected.length ? `，已选 ${selected.length} 个` : '' }}</p></div>
        <div v-if="selected.length" class="actions">
          <button class="btn small danger" @click="batchDelete">批量删除</button>
          <button class="btn small" @click="selected = []">取消选择</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="table">
          <thead>
            <tr>
              <th style="width:32px;"><input type="checkbox" :checked="allSelected" @change="toggleAll" /></th>
              <th>商品</th>
              <th style="width:210px;">进度</th>
              <th style="width:236px;">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="item in products" :key="item.id">
              <td><input type="checkbox" :value="item.id" v-model="selected" /></td>
              <td>
                <a class="product-link" @click="openDetail(item)">{{ item.product }}</a>
                <div v-if="item.published_revision != null" class="muted small">已发布 v{{ item.published_revision }}</div>
              </td>
              <td>
                <ProductSteps :product="item" compact @select="(step: string) => openDetail(item, step)" />
              </td>
              <td>
                <div class="actions">
                  <button class="btn small ghost" @click="openDetail(item, 'knowledge')">知识库</button>
                  <button class="btn small ghost" @click="openDetail(item, 'narration')">话术</button>
                  <button class="btn small danger" @click="deleteProduct(item)">删除</button>
                </div>
              </td>
            </tr>
            <tr v-if="!products.length"><td colspan="4" class="muted">暂无商品，点击右上角「新增商品」。</td></tr>
          </tbody>
        </table>
      </div>
    </article>

    <UiModal v-model="editVisible" :title="editForm.id ? '编辑商品' : '新增商品'" size="medium">
      <UiField label="直播间">
        <UiSelect v-model="editForm.room_id" :disabled="!!editForm.id" :options="roomOptions" placeholder="选择直播间" />
      </UiField>
      <UiField label="商品名">
        <UiInput v-model="editForm.product" placeholder="如：轻行折叠椅" :maxlength="80" />
      </UiField>
      <UiField label="商品事实">
        <UiInput v-model="editForm.fact" :rows="6" placeholder="写清楚用途、材质、规格参数、卖点、适用人群等；内容越具体，AI 补全的知识库越准。不限字数，可粘贴整段商品详情。" />
      </UiField>
      <UiField label="到期时间">
        <UiInput v-model="editForm.expires_at" placeholder="选填，留空表示无固定到期时间" />
      </UiField>
      <template #footer>
        <button class="btn small" @click="editVisible = false">取消</button>
        <button class="btn small primary" @click="saveProduct">保存</button>
      </template>
    </UiModal>

    <UiModal v-model="detailVisible" :title="detailProduct?.product || '商品详情'" :subtitle="detailStatusText">
      <ProductSteps v-if="detailProduct" :product="detailProduct" :current="detailTab" @select="(step: string) => (detailTab = step)" />

      <div v-show="detailTab === 'knowledge'" class="ai-busy" style="margin-top: 18px;">
        <div class="kn-hero">
          <div class="kn-hero-text">
            <strong>AI 生成知识库</strong>
            <span class="muted small">根据商品名与商品事实自动补全下面的结构化字段，已填内容不会被覆盖。</span>
          </div>
          <button class="btn primary kn-hero-btn" :disabled="enhancing" @click="enhanceKnowledge">
            {{ enhancing ? 'AI 生成中…' : 'AI 生成知识库' }}
          </button>
        </div>
        <div class="kn-prompt-row">
          <input v-model="enhancePrompt" class="ui-input" maxlength="400"
                 placeholder="可选：补充要求，例如只补材质和保养方式" />
        </div>
        <div v-if="knowledgeForm" class="ui-grid">
          <UiField v-for="key in KNOWLEDGE_KEYS" :key="key" :label="knowledgeLabel(key)"
                   :span="key === 'specs' || key === 'selling_points' || key === 'differentiation'">
            <UiInput v-model="knowledgeForm[key]" :rows="key === 'selling_points' ? 3 : 2" />
          </UiField>
        </div>
        <p v-else class="muted">该商品还没有知识库，可点上方「AI 生成知识库」，或直接填写字段后保存。</p>
        <div class="kn-actions">
          <button class="btn small" :disabled="savingKnowledge" @click="saveKnowledgeDraft">{{ savingKnowledge ? '保存中…' : '保存' }}</button>
          <button class="btn small primary" @click="confirmKnowledgeCurrent">确认知识库</button>
        </div>
        <div v-if="enhancing" class="ai-overlay">
          <span class="ai-spinner"></span>
          <span>AI 正在补全知识库<span class="ai-dots"></span></span>
          <span class="ai-bar"></span>
        </div>
      </div>

      <div v-show="detailTab === 'narration'" class="ai-busy" style="margin-top: 18px;">
        <div class="kn-hero">
          <div class="kn-hero-text">
            <strong>批量生成话术</strong>
            <span class="muted small">确认知识库后，AI 按条数批量生成讲解话术；全部确认后即可生成音频。</span>
          </div>
          <div class="hero-actions">
            <label class="count-picker">
              条数
              <select v-model.number="narrationCount" class="count-select">
                <option v-for="n in [5, 10, 15, 20, 30, 50]" :key="n" :value="n">{{ n }}</option>
              </select>
            </label>
            <button class="btn primary" :disabled="generatingNarration" @click="generateNarration(false)">{{ generatingNarration ? '生成话术 ' + narrationProgress.completed + '/' + narrationProgress.total : '批量生成' }}</button>
            <button class="btn" :disabled="generatingNarration" @click="generateNarration(true)">{{ generatingNarration ? '生成中…' : '追加' }}</button>
            <button class="btn" :disabled="generatingAudio || !narrationLines.some((l) => l.status === 'confirmed')" @click="generateAudio">{{ generatingAudio ? '生成音频 ' + audioProgress.completed + '/' + audioProgress.total : '重新生成音频' }}</button>
            <button class="btn" :disabled="!narrationLines.some((l) => l.status !== 'confirmed')" @click="confirmAll">确认全部话术</button>
          </div>
        </div>
        <div class="narration-wrap" v-loading="narrationLoading">
          <aside class="narration-nav">
            <button v-for="line in narrationLines" :key="line.id" class="narration-nav-item"
                    :class="{ active: selectedLineId === line.id }" @click="selectLine(line)">
              <span class="nav-line-no">#{{ line.position }}</span>
              <span class="nav-line-tags">
                <span class="tag" :class="line.status === 'confirmed' ? 'ok' : 'gray'">{{ line.status === 'confirmed' ? '已确认' : '待确认' }}</span>
                <span v-if="line.emotion" class="tag violet">{{ line.emotion }}</span>
                <span class="tag" :class="line.audio_ready ? 'blue' : audioGeneratingLineId === line.id ? 'amber' : 'gray'">{{ line.audio_ready ? '有音频' : audioGeneratingLineId === line.id ? '生成中' : '音频待生成' }}</span>
              </span>
            </button>
            <p v-if="!narrationLines.length" class="muted small">尚未生成话术</p>
          </aside>
          <div class="narration-main">
            <template v-if="selectedLine">
              <p class="muted small">#{{ selectedLine.position }} · {{ selectedLine.angle || '无角度' }}</p>
              <div v-if="selectedLine.emotion_segments?.length" class="segment-emotions">
                <span v-for="(segment, index) in selectedLine.emotion_segments" :key="index" class="tag violet">片段 {{ index + 1 }} · {{ segment.emotion || '自然' }}</span>
              </div>
              <p class="narration-text">{{ selectedLine.text }}</p>
              <div class="actions" style="margin-top:10px;">
                <button v-if="selectedLine.status !== 'confirmed'" class="btn small" @click="confirmLine(selectedLine)">确认这条</button>
                <button v-if="selectedLine.status === 'confirmed'" class="btn small"
                        :disabled="generatingAudio || audioGeneratingLineId === selectedLine.id"
                        @click="generateSelectedAudio">
                  {{ audioGeneratingLineId === selectedLine.id ? '音频生成中…' : selectedLine.audio_ready ? '重新生成这条音频' : '生成这条音频' }}
                </button>
                <button class="btn small" :disabled="regeneratingNarrationId === selectedLine.id" @click="regenerate(selectedLine)">{{ regeneratingNarrationId === selectedLine.id ? '话术生成中…' : '重新生成' }}</button>
              </div>
              <div class="audio-box">
                <audio v-if="audioUrl" :src="audioUrl" controls style="width:100%;"></audio>
                <p v-else-if="audioLoading" class="muted small">音频加载中…</p>
                <p v-else class="muted small">该话术还没有生成音频。</p>
              </div>
            </template>
            <p v-else class="muted">在左侧选中一条话术，查看内容与音频。</p>
          </div>
        </div>
        <div v-if="generatingNarration || generatingAudio || regeneratingNarrationId" class="ai-overlay narration-generating-overlay">
          <span class="ai-spinner"></span>
          <span v-if="generatingAudio">正在为每条话术合成音频<span class="ai-dots"></span></span>
          <span v-else-if="regeneratingNarrationId">AI 正在重新生成当前话术<span class="ai-dots"></span></span>
          <span v-else>AI 正在生成第 {{ narrationProgress.completed + 1 }} / {{ narrationProgress.total }} 条完整话术<span class="ai-dots"></span></span>
          <span v-if="generatingNarration" class="generation-pulse">{{ narrationProgress.completed }} / {{ narrationProgress.total }} 已完成</span>
          <span class="ai-bar"></span>
        </div>
      </div>

      <div v-show="detailTab === 'publish'" style="margin-top: 18px;">
        <p class="step-hint">发布后该商品进入现场播报，可先用下面的检查项确认是否就绪。</p>
        <ul class="publish-checks">
          <li :class="detailProduct?.knowledge_status === 'confirmed' ? 'ok' : ''">知识库{{ detailProduct?.knowledge_status === 'confirmed' ? '已确认' : '未确认' }}</li>
          <li :class="detailProduct && detailProduct.narration_confirmed > 0 && detailProduct.narration_confirmed >= detailProduct.narration_total ? 'ok' : ''">话术 {{ detailProduct?.narration_confirmed || 0 }} / {{ detailProduct?.narration_total || 0 }}</li>
          <li :class="detailProduct && detailProduct.narration_segments > 0 && detailProduct.audio_ready >= detailProduct.narration_segments ? 'ok' : ''">音频 {{ detailProduct?.audio_ready || 0 }} / {{ detailProduct?.narration_segments || 0 }} 段</li>
        </ul>
        <div class="step-actions">
          <button class="btn small primary" :disabled="!detailProduct || detailProduct.published_revision != null" @click="detailPublish">{{ detailProduct?.published_revision != null ? '已发布' : '发布' }}</button>
        </div>
      </div>

      <template #footer>
        <button class="btn small" @click="openEdit(detailProduct || undefined)">编辑商品名</button>
        <button class="btn small" :disabled="detailTab === 'knowledge'" @click="stepBack">上一步</button>
        <button class="btn small primary" :disabled="detailTab === 'publish'" @click="stepForward">下一步</button>
      </template>
    </UiModal>
  </section>
</template>

<style scoped>
/* 商品名可点链接 */
.product-link {
  color: var(--ink);
  font-weight: 700;
  cursor: pointer;
  text-decoration: none;
  border-bottom: 1px dashed transparent;
  transition: color .15s ease, border-color .15s ease;
}
.product-link:hover { color: var(--brand); border-bottom-color: var(--brand); }

/* 进度点 */
/* 步骤内容辅助 */
.step-hint { margin: 0 0 14px; color: var(--muted); font-size: 13px; }
.step-stat {
  display: inline-flex;
  gap: 6px;
  padding: 10px 14px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid var(--line);
  font-size: 13px;
}
.step-stat strong { color: var(--brand); }
.step-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-top: 16px; }
.count-picker {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 700;
  color: var(--muted);
}
.count-select {
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: #fff;
  color: var(--ink);
  font-weight: 700;
  font-size: 12px;
}
.publish-checks { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.publish-checks li {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid var(--line);
  font-size: 13px;
  color: var(--muted);
}
.publish-checks li::before { content: "○"; color: #cbd5e1; font-weight: 700; }
.publish-checks li.ok { color: var(--ok); background: #f0fdf4; border-color: #bbf7d0; }
.publish-checks li.ok::before { content: "✓"; color: var(--ok); }

/* 知识库 AI 生成主按钮区 */
.kn-hero {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 18px;
  border-radius: 14px;
  border: 1px solid #dbeafe;
  background: linear-gradient(135deg, #eff6ff 0%, #f8fbff 100%);
  margin-bottom: 12px;
}
.kn-hero-text { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.kn-hero-text strong { font-size: 15px; letter-spacing: -.01em; }
.hero-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; flex: 0 0 auto; }
.kn-hero-btn {
  flex: 0 0 auto;
  font-weight: 800;
  box-shadow: 0 8px 20px -8px rgba(37, 99, 235, .6);
}
.kn-prompt-row { margin-bottom: 14px; }

/* 知识库操作条 */
.kn-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px dashed var(--line);
}
.kn-actions .ui-input { flex: 1; min-width: 220px; }

/* 话术 */
.narration-wrap { display: flex; gap: 18px; min-height: 420px; }
.narration-nav {
  width: 176px;
  flex-shrink: 0;
  border-right: 1px solid var(--line);
  padding-right: 10px;
  overflow: auto;
  max-height: 460px;
}
.narration-nav-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 6px;
  width: 100%;
  border: 0;
  background: none;
  text-align: left;
  padding: 9px 10px;
  border-radius: 10px;
  margin-bottom: 6px;
  color: var(--ink);
}
.nav-line-no { font-weight: 800; color: var(--ink); line-height: 1.5; }
.nav-line-tags { display: flex; flex-direction: column; align-items: flex-end; gap: 4px; }
.nav-line-tags .tag { padding: 3px 8px; font-size: 11px; }
.narration-nav-item:hover { background: #f5f7fb; }
.narration-nav-item.active { background: #eff6ff; box-shadow: inset 0 0 0 1px #dbeafe; }
.narration-main { flex: 1; min-width: 0; }
.narration-text { line-height: 1.85; white-space: pre-wrap; margin: 8px 0 0; }
.audio-box { margin-top: 16px; padding: 14px; border: 1px solid var(--line); border-radius: 12px; background: #fbfdff; }

@media (max-width: 780px) {
  .narration-wrap { flex-direction: column; }
  .narration-nav { width: 100%; border-right: 0; border-bottom: 1px solid var(--line); padding: 0 0 10px; max-height: 200px; }
}
</style>
