<script setup lang="ts">
withDefaults(defineProps<{
  modelValue: string | number | null | undefined
  rows?: number
  placeholder?: string
  type?: string
  maxlength?: number
  disabled?: boolean
}>(), {
  rows: 0,
  placeholder: '',
  type: 'text',
  maxlength: undefined,
  disabled: false,
})

const emit = defineEmits<{ 'update:modelValue': [string] }>()

function onInput(event: Event) {
  const target = event.target as HTMLInputElement | HTMLTextAreaElement
  emit('update:modelValue', target.value)
}
</script>

<template>
  <textarea
    v-if="rows > 0"
    class="ui-input"
    :rows="rows"
    :value="modelValue ?? ''"
    :placeholder="placeholder"
    :maxlength="maxlength"
    :disabled="disabled"
    @input="onInput"
  ></textarea>
  <input
    v-else
    class="ui-input"
    :type="type"
    :value="modelValue ?? ''"
    :placeholder="placeholder"
    :maxlength="maxlength"
    :disabled="disabled"
    @input="onInput"
  />
</template>
