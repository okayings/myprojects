import { shallowRef } from 'vue'

const prefix = import.meta.env.MODE === 'demo' ? 'trustscope_demo_' : ''
const key = (name) => prefix + name

function readSession() {
  const token = localStorage.getItem(key('jwt_token'))
  const id = localStorage.getItem(key('current_user'))
  const role = localStorage.getItem(key('user_role'))
  return token && id && role ? { token, id, role } : null
}

export const session = shallowRef(readSession())

export function setSession(data) {
  if (!data.token || !data.user_id || !data.role) throw new Error('服务器未返回完整认证信息')
  localStorage.setItem(key('jwt_token'), data.token)
  localStorage.setItem(key('current_user'), data.user_id)
  localStorage.setItem(key('user_role'), data.role)
  session.value = readSession()
}

export function clearSession() {
  for (const name of ['jwt_token', 'current_user', 'user_role']) localStorage.removeItem(key(name))
  session.value = null
}

export function homeRoute() {
  return session.value?.role === 'admin' ? '/admin' : '/portal'
}
