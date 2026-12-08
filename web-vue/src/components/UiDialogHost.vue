<script setup lang="ts">
import { uiDialog, settleDialog } from '../composables/uiDialog'

function ok() {
  settleDialog(true)
}

function cancel() {
  settleDialog(false)
}
</script>

<template>
  <div v-if="uiDialog.open" class="ui-mask" @click.self="cancel">
    <div class="ui-card narrow">
      <header class="ui-head">
        <h3>{{ uiDialog.title }}</h3>
      </header>
      <div class="ui-body">
        <p style="margin: 0 0 12px;">{{ uiDialog.message }}</p>
        <input
          v-if="uiDialog.kind === 'prompt'"
          v-model="uiDialog.value"
          class="ui-input"
          @keyup.enter="ok"
        />
      </div>
      <footer class="ui-foot">
        <button class="btn small" type="button" @click="cancel">取消</button>
        <button class="btn small" :class="uiDialog.danger ? 'danger' : 'primary'" type="button" @click="ok">确定</button>
      </footer>
    </div>
  </div>
</template>
