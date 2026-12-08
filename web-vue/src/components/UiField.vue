<script setup lang="ts">
withDefaults(defineProps<{ label?: string; hint?: string; span?: boolean }>(), {
  label: '',
  hint: '',
  span: false,
})
</script>

<template>
  <label class="ui-field" :class="{ span }">
    <span v-if="label" class="ui-field-label">{{ label }}</span>
    <slot />
    <span v-if="hint" class="ui-field-hint">{{ hint }}</span>
  </label>
</template>
