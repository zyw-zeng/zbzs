import { reactive } from 'vue'

type DialogKind = 'confirm' | 'prompt'

interface DialogState {
  open: boolean
  kind: DialogKind
  title: string
  message: string
  value: string
  danger: boolean
  resolve: ((value: unknown) => void) | null
}

export const uiDialog = reactive<DialogState>({
  open: false,
  kind: 'confirm',
  title: '',
  message: '',
  value: '',
  danger: false,
  resolve: null,
})

/** 原生确认框，返回是否确认。 */
export function confirmAction(message: string, title = '请确认', options: { danger?: boolean } = {}): Promise<boolean> {
  return new Promise((resolve) => {
    Object.assign(uiDialog, {
      open: true,
      kind: 'confirm',
      title,
      message,
      value: '',
      danger: Boolean(options.danger),
      resolve: (result: unknown) => resolve(Boolean(result)),
    })
  })
}

/** 原生输入框，确认返回文本，取消返回 null。 */
export function promptAction(message: string, title = '请输入', defaultValue = ''): Promise<string | null> {
  return new Promise((resolve) => {
    Object.assign(uiDialog, {
      open: true,
      kind: 'prompt',
      title,
      message,
      value: defaultValue,
      danger: false,
      resolve: (result: unknown) => resolve(typeof result === 'string' ? result : null),
    })
  })
}

export function settleDialog(ok: boolean): void {
  const resolver = uiDialog.resolve
  const value = uiDialog.kind === 'prompt' ? (ok ? uiDialog.value : null) : ok
  uiDialog.open = false
  uiDialog.resolve = null
  resolver?.(value)
}
