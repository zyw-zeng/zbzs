<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue'

const props = withDefaults(defineProps<{
  modelValue: boolean
  title?: string
  subtitle?: string
  size?: 'narrow' | 'medium' | 'wide'
}>(), {
  title: '',
  subtitle: '',
  size: 'wide',
})

const emit = defineEmits<{ 'update:modelValue': [boolean] }>()

function close() {
  emit('update:modelValue', false)
}

function onKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && props.modelValue) close()
}

onMounted(() => window.addEventListener('keydown', onKey))
onUnmounted(() => window.removeEventListener('keydown', onKey))
</script>

<template>
  <div v-if="modelValue" class="ui-mask" @click.self="close">
    <div class="ui-card" :class="size">
      <header class="ui-head">
        <div style="min-width: 0;">
          <h3>{{ title }}</h3>
          <p v-if="subtitle" class="muted small">{{ subtitle }}</p>
        </div>
        <button class="ui-x" type="button" aria-label="关闭" @click="close">×</button>
      </header>
      <div class="ui-body">
        <slot />
      </div>
      <footer v-if="$slots.footer" class="ui-foot">
        <slot name="footer" />
      </footer>
    </div>
  </div>
</template>
