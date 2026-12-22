import { ref, watch, onBeforeUnmount } from 'vue'
import { ElMessage } from 'element-plus'
import { accessResource } from '../api/trust'
import { setupMfa, verifyMfa } from '../api/auth'
import { errorMessage, isCanceled } from '../utils/http'
import QRCode from 'qrcode'

export function useAccessActions({ headers, poll, isMfaBound, onAdmin }) {
  const events = ref([])
  const busy = ref(false)
  const challenge = ref(null)
  const dialog = ref(false)
  const countdown = ref(120)
  const setup = ref(null)
  const code = ref('')
  const setupError = ref('')
  let timer, controller, lastResource, deadline
  let disposed = false
  function log(message, type = 'info') {
    events.value.unshift({
      id: Date.now() + Math.random(),
      time: new Date().toLocaleTimeString('zh-CN'),
      message,
      type,
    })
    if (events.value.length > 100) events.value.pop()
  }
  function resetTimer() {
    clearInterval(timer)
  }
  function close() {
    dialog.value = false
    resetTimer()
    challenge.value = null
    setup.value = null
    code.value = ''
    setupError.value = ''
  }
  watch(dialog, (value) => {
    if (!value) close()
  })
  function startCountdown() {
    resetTimer()
    deadline = Date.now() + 120000
    countdown.value = 120
    timer = setInterval(() => {
      countdown.value = Math.max(0, Math.ceil((deadline - Date.now()) / 1000))
      if (!countdown.value) {
        close()
        log('辅助认证等待超时，请重新发起访问。', 'error')
      }
    }, 1000)
  }
  async function loadSetup(signal) {
    try {
      const result = await setupMfa({ signal, headers: headers() })
      if (signal.aborted) return
      if (!result.secret_key || !result.uri) throw new Error(result.message || '未获取到 MFA 配置')
      const qr = await QRCode.toDataURL(result.uri, { width: 176, margin: 1 })
      if (!signal.aborted && dialog.value) setup.value = { qr, secret: result.secret_key }
    } catch (error) {
      if (!isCanceled(error) && !signal.aborted) setupError.value = errorMessage(error)
    }
  }
  async function run(operation) {
    if (busy.value || disposed) return
    busy.value = true
    poll.pause()
    const current = new AbortController()
    controller = current
    try {
      await operation(current.signal)
    } finally {
      controller = undefined
      busy.value = false
      if (!disposed) poll.resume()
    }
  }
  async function request(resource) {
    await run(async (signal) => {
      lastResource = resource
      log('请求访问：' + resource.label)
      try {
        const result = await accessResource(resource.path, { signal, headers: headers() })
        if (signal.aborted) return
        close()
        if (resource.admin) {
          log('管理员权限校验通过', 'success')
          onAdmin()
          return
        }
        log(
          '访问放行：' +
            (typeof result.data === 'string'
              ? result.data
              : JSON.stringify(result.data ?? result.message ?? '请求成功')),
          'success'
        )
      } catch (error) {
        if (signal.aborted || isCanceled(error)) return
        const kind = error.response?.data?.error
        if (error.response?.status === 401 && ['Vouch Required', 'MFA Required'].includes(kind)) {
          const wasVouch = challenge.value === 'vouch' && dialog.value
          challenge.value = kind === 'Vouch Required' ? 'vouch' : 'mfa'
          dialog.value = true
          setupError.value = ''
          log(challenge.value === 'vouch' ? '需要管理员辅助认证' : '需要 MFA 动态认证', 'warning')
          if (challenge.value === 'vouch') {
            if (!wasVouch) startCountdown()
          } else {
            resetTimer()
            if (!isMfaBound()) await loadSetup(signal)
          }
        } else {
          close()
          log('访问未放行：' + errorMessage(error), 'error')
        }
      }
    })
  }
  async function submitMfa() {
    if (!/^\d{6}$/.test(code.value)) return ElMessage.warning('请输入 6 位动态验证码')
    await run(async (signal) => {
      try {
        await verifyMfa(code.value, { signal, headers: headers() })
        if (signal.aborted) return
        log('动态认证通过，请重新访问资源。', 'success')
        close()
        ElMessage.success('MFA 验证成功')
      } catch (error) {
        if (!isCanceled(error)) ElMessage.error(errorMessage(error))
      }
    })
  }
  function retry() {
    if (lastResource) return request(lastResource)
  }
  function retrySetup() {
    return run(loadSetup)
  }
  onBeforeUnmount(() => {
    disposed = true
    resetTimer()
    controller?.abort()
  })
  return {
    events,
    busy,
    challenge,
    dialog,
    countdown,
    setup,
    code,
    setupError,
    request,
    submitMfa,
    retry,
    retrySetup,
    close,
  }
}
