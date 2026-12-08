<script setup lang="ts">
import { computed } from 'vue'

export interface StepProduct {
  knowledge_status: string
  knowledge: unknown
  narration_total: number
  narration_confirmed: number
  narration_segments: number
  audio_ready: number
  published_revision: number | null
}

const props = withDefaults(defineProps<{ product: StepProduct; current?: string; compact?: boolean }>(), {
  current: '',
  compact: false,
})

const emit = defineEmits<{ select: [string] }>()

type StepState = 'done' | 'current' | 'pending'

const steps = computed(() => {
  const p = props.product
  const knowledgeDone = p.knowledge_status === 'confirmed'
  const narrationDone = p.narration_total > 0 && p.narration_confirmed >= p.narration_total
  const publishDone = p.published_revision != null
  const states: Array<{ key: string; label: string; done: boolean }> = [
    { key: 'knowledge', label: '知识库', done: knowledgeDone },
    { key: 'narration', label: '话术', done: narrationDone },
    { key: 'publish', label: '发布', done: publishDone },
  ]
  // 指定了 current 就只高亮它；否则以第一个未完成步骤作为「当前」，形成层层递进
  const firstPending = states.find((step) => !step.done)
  const currentKey = props.current || firstPending?.key || ''
  return states.map((step) => {
    let state: StepState = step.done ? 'done' : 'pending'
    if (state === 'pending' && step.key === currentKey) state = 'current'
    return { ...step, state }
  })
})

function select(key: string) {
  emit('select', key)
}
</script>

<template>
  <div class="progress-steps" :class="{ compact }">
    <button
      v-for="(step, index) in steps"
      :key="step.key"
      type="button"
      class="progress-step"
      :class="step.state"
      :title="step.state === 'done' ? `${step.label}已完成，可点击查看/更新` : `去完成${step.label}`"
      @click="select(step.key)"
    >
      <span class="step-dot">
        <svg v-if="step.state === 'done'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round">
          <path d="M5 13l4 4L19 7" />
        </svg>
        <template v-else>{{ index + 1 }}</template>
      </span>
      <span class="step-name">{{ step.label }}</span>
      <span v-if="index < steps.length - 1" class="step-line" aria-hidden="true"></span>
    </button>
  </div>
</template>

<style scoped>
.progress-steps {
  display: flex;
  align-items: center;
  gap: 0;
}

.progress-step {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 0;
  margin-right: 0;
  border: 0;
  background: none;
  color: #94a3b8;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.progress-step:disabled { cursor: default; }

.step-dot {
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  border-radius: 9999px;
  display: grid;
  place-items: center;
  font-size: 11px;
  font-weight: 800;
  background: #f1f5f9;
  color: #94a3b8;
  border: 1px solid #e2e8f0;
  transition: all .18s ease;
}
.step-dot svg { width: 12px; height: 12px; }

.step-name { white-space: nowrap; }

.step-line {
  width: 22px;
  height: 2px;
  margin: 0 6px;
  border-radius: 2px;
  background: #e2e8f0;
}

.progress-step.done { color: var(--ok); }
.progress-step.done .step-dot { background: #22c55e; border-color: #22c55e; color: #fff; }
.progress-step.done .step-line { background: #86efac; }

.progress-step.current { color: var(--brand); }
.progress-step.current .step-dot {
  background: #eff6ff;
  border-color: var(--brand);
  color: var(--brand);
  box-shadow: 0 0 0 4px rgba(37, 99, 235, .14);
  animation: pulse 2s ease-in-out infinite;
}
@keyframes pulse {
  0%, 100% { box-shadow: 0 0 0 4px rgba(37, 99, 235, .14); }
  50% { box-shadow: 0 0 0 7px rgba(37, 99, 235, .06); }
}

.progress-step.pending:hover .step-dot { border-color: var(--brand); color: var(--brand); }
.progress-step:hover .step-name { color: var(--ink); }

/* 表格里的紧凑版：只显示点 + 名称 */
.progress-steps.compact .step-line { width: 14px; margin: 0 4px; }
</style>
