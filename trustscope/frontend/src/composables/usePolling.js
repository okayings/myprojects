import { ref, onMounted, onBeforeUnmount } from 'vue'
import { errorMessage, isCanceled } from '../utils/http'

// Fetch completion schedules the next tick; resume waits for any aborted request to settle.
export function usePolling(task, interval = 2000) {
  const loading = ref(false)
  const error = ref('')
  const updatedAt = ref(null)
  let timer
  let controller
  let active = false
  let pending = false
  let paused = false

  function clearTimer() {
    clearTimeout(timer)
  }
  function schedule() {
    clearTimer()
    if (active && !paused && !document.hidden) timer = setTimeout(run, interval)
  }

  async function run() {
    clearTimer()
    if (!active || paused || document.hidden) return
    if (controller) {
      pending = true
      return
    }
    const request = new AbortController()
    controller = request
    loading.value = true
    try {
      await task(request.signal)
      if (!request.signal.aborted) {
        error.value = ''
        updatedAt.value = new Date()
      }
    } catch (cause) {
      if (!request.signal.aborted && !isCanceled(cause)) error.value = errorMessage(cause)
    } finally {
      controller = undefined
      loading.value = false
      if (pending) {
        pending = false
        run()
      } else schedule()
    }
  }

  function refresh() {
    controller?.abort()
    return run()
  }
  function pause() {
    paused = true
    clearTimer()
    controller?.abort()
  }
  function resume() {
    paused = false
    return run()
  }
  function visibilityChanged() {
    if (document.hidden) {
      clearTimer()
      controller?.abort()
    } else run()
  }
  onMounted(() => {
    active = true
    document.addEventListener('visibilitychange', visibilityChanged)
    run()
  })
  onBeforeUnmount(() => {
    active = false
    pending = false
    clearTimer()
    controller?.abort()
    document.removeEventListener('visibilitychange', visibilityChanged)
  })
  return { loading, error, updatedAt, refresh, pause, resume }
}
