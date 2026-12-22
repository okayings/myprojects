import axios from 'axios'
import { session, clearSession } from './session'

export const demoMode = import.meta.env.MODE === 'demo'
const baseURL = demoMode
  ? import.meta.env.VITE_DEMO_API_BASE || 'http://127.0.0.1:5001'
  : import.meta.env.VITE_API_BASE || 'http://127.0.0.1:5000'
const http = axios.create({ baseURL, timeout: 10000 })

let onExpired = () => {}
export function setSessionExpiredHandler(handler) {
  onExpired = handler
}

http.interceptors.request.use((config) => {
  if (session.value?.token && !config.publicRequest)
    config.headers.Authorization = 'Bearer ' + session.value.token
  return config
})

http.interceptors.response.use(
  (response) => {
    if (response.data?.status === 'error' || response.data?.status === 'fail') {
      throw new Error(response.data.error || response.data.message || '请求失败')
    }
    return response.data
  },
  (error) => {
    const challenge = ['MFA Required', 'Vouch Required'].includes(error.response?.data?.error)
    const sentToken = error.config?.headers?.Authorization
    if (
      error.response?.status === 401 &&
      !challenge &&
      !error.config?.publicRequest &&
      !error.config?.preserveSession &&
      sentToken &&
      sentToken === 'Bearer ' + session.value?.token
    ) {
      clearSession()
      onExpired()
    }
    return Promise.reject(error)
  }
)

export function errorMessage(error) {
  if (error?.response?.status === 403)
    return error.response.data?.message || error.response.data?.error || '权限不足'
  if (error?.code === 'ECONNABORTED') return '请求超时，请稍后重试'
  if (axios.isAxiosError(error) && !error.response) return '网络连接失败，请检查 API 服务'
  return (
    error?.response?.data?.message || error?.response?.data?.error || error?.message || '操作失败'
  )
}

export function isCanceled(error) {
  return axios.isCancel(error)
}
export default http
