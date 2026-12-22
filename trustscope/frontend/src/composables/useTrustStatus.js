import { computed, ref } from 'vue'
import { getStatus } from '../api/trust'
import { usePolling } from './usePolling'

export function useTrustStatus(getHeaders = () => ({})) {
  const status = ref(null)
  const poll = usePolling(async (signal) => {
    const result = await getStatus({ signal, headers: getHeaders() })
    if (result.status !== 'success') throw new Error('信任状态返回异常')
    if (!signal.aborted) status.value = result
  }, 2000)
  const dimensions = computed(() => status.value?.sub_scores || {})
  return { status, dimensions, ...poll }
}
