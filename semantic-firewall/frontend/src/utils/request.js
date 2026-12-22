import axios from 'axios'
import { MessageBox, Message } from 'element-ui'
import store from '@/store'
import { getToken } from '@/utils/auth'

const service = axios.create({
  baseURL: process.env.VUE_APP_BASE_API || '/api',
  timeout: 20000
})

let loginPrompt = null

function requestError(message, config) {
  if (!(config && config.silent)) {
    Message({ message, type: 'error', duration: 4000 })
  }
}

function handleExpiredSession() {
  if (loginPrompt) return
  loginPrompt = MessageBox.confirm('登录状态已失效，请重新登录。', '会话过期', {
    confirmButtonText: '重新登录',
    showCancelButton: false,
    showClose: false,
    closeOnClickModal: false,
    closeOnPressEscape: false,
    type: 'warning'
  }).then(() => store.dispatch('user/resetToken')).then(() => {
    location.reload()
  }).catch(() => {}).finally(() => {
    loginPrompt = null
  })
}

service.interceptors.request.use(config => {
  const token = getToken()
  if (token) config.headers['X-Token'] = token
  return config
})

service.interceptors.response.use(response => {
  const result = response.data
  if (result && result.code === 20000) return result

  const message = result && result.message ? result.message : '接口返回异常'
  if (result && [50008, 50012, 50014].includes(result.code)) {
    handleExpiredSession()
  } else {
    requestError(message, response.config)
  }
  return Promise.reject(new Error(message))
}, error => {
  if (axios.isCancel(error)) return Promise.reject(error)
  const status = error.response && error.response.status
  if (status === 401 && getToken()) handleExpiredSession()
  else requestError(error.message === 'Network Error' ? '无法连接服务，请检查 API 地址及运行状态。' : error.message, error.config)
  return Promise.reject(error)
})

export default service
