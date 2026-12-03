import { onBeforeUnmount, ref } from 'vue'
import { streamEvents } from '../api'
import type { RealtimeEvent } from '../types'

export function useRealtime(onEvent: (event: RealtimeEvent) => void) {
  const state = ref<'connecting' | 'connected' | 'reconnecting' | 'stopped'>('connecting')
  const lastRevision = ref('')
  const stopped = new AbortController()
  let retry = 0
  let timer: number | undefined

  async function connect(): Promise<void> {
    if (stopped.signal.aborted) return
    state.value = retry ? 'reconnecting' : 'connecting'
    try {
      await streamEvents(stopped.signal, (event) => {
        retry = 0
        state.value = 'connected'
        if (event.data.revision) lastRevision.value = event.data.revision
        onEvent(event)
      })
      if (!stopped.signal.aborted) schedule()
    } catch {
      if (!stopped.signal.aborted) schedule()
    }
  }

  function schedule(): void {
    if (stopped.signal.aborted) return
    retry = Math.min(retry + 1, 5)
    state.value = 'reconnecting'
    const delay = Math.min(30_000, 1_000 * (2 ** (retry - 1)))
    window.clearTimeout(timer)
    timer = window.setTimeout(connect, delay)
  }

  function stop(): void {
    window.clearTimeout(timer)
    stopped.abort()
    state.value = 'stopped'
  }

  connect()
  onBeforeUnmount(stop)
  return { state, lastRevision, stop, reconnect: connect }
}
