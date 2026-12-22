import { mount, flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ElementPlus, { ElMessage } from 'element-plus'
import { createMemoryHistory, createRouter } from 'vue-router'
import Login from '../../src/views/Login.vue'
import Identities from '../../src/views/admin/Identities.vue'
import Policies from '../../src/views/admin/Policies.vue'
import { clearSession, session } from '../../src/utils/session'
import * as auth from '../../src/api/auth'
import * as identity from '../../src/api/identity'
import * as policy from '../../src/api/policy'

vi.mock('../../src/api/auth')
vi.mock('../../src/api/identity')
vi.mock('../../src/api/policy')

const wrappers = []
let router
beforeEach(async () => {
  vi.resetAllMocks()
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} })
  clearSession()
  router = createRouter({
    history: createMemoryHistory(),
    routes: ['/login', '/admin', '/portal'].map(path => ({ path, component: { template: '<div />' } })),
  })
  await router.push('/login')
})
afterEach(() => {
  for (const wrapper of wrappers.splice(0)) wrapper.unmount()
  ElMessage.closeAll()
  clearSession()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})
function render(component) {
  const wrapper = mount(component, { global: { plugins: [ElementPlus, router] } })
  wrappers.push(wrapper)
  return wrapper
}
const button = (wrapper, label) => wrapper.findAll('button').find(element => element.text().trim() === label)

it('validates credentials, submits a trimmed identity and routes the admin session', async () => {
  auth.login.mockResolvedValue({ status: 'success', token: 'token', user_id: 'admin', role: 'admin' })
  const wrapper = render(Login)
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(auth.login).not.toHaveBeenCalled()
  await wrapper.get('input[placeholder="输入账号 ID"]').setValue(' admin ')
  await wrapper.get('input[placeholder="输入访问密码"]').setValue('password')
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(auth.login).toHaveBeenCalledWith({ id: 'admin', password: 'password' })
  expect(session.value.role).toBe('admin')
  expect(router.currentRoute.value.path).toBe('/admin')
})

it('returns to sign-in after registration and shows login failure without a session', async () => {
  auth.register.mockResolvedValue({ status: 'success', message: '注册完成' })
  auth.login.mockRejectedValue(new Error('凭证错误'))
  const wrapper = render(Login)
  await button(wrapper, '申请注册').trigger('click')
  await wrapper.get('input[placeholder="输入账号 ID"]').setValue('new')
  await wrapper.get('input[placeholder="输入访问密码"]').setValue('password')
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(auth.register).toHaveBeenCalledWith({ id: 'new', password: 'password' })
  expect(wrapper.text()).toContain('欢迎回来')
  expect(wrapper.get('input[placeholder="输入访问密码"]').element.value).toBe('')
  await wrapper.get('input[placeholder="输入访问密码"]').setValue('invalid')
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(wrapper.text()).toContain('凭证错误')
  expect(session.value).toBeNull()
})

it('requests a bounded directory page and debounces search while cancelling obsolete requests', async () => {
  identity.getVouches.mockResolvedValue([])
  identity.getUsers.mockResolvedValue({ items: [], total: 1000, directory_total: 1000, departments: ['IT'], page: 1 })
  const wrapper = render(Identities)
  await flushPromises()
  expect(identity.getUsers.mock.calls[0][0].params).toEqual({ page: 1, page_size: 20, q: '', role: '', department: '' })
  expect(wrapper.text()).toContain('共 1000 个身份')
  const original = identity.getUsers.mock.calls[0][0].signal
  vi.useFakeTimers()
  const search = wrapper.get('input[placeholder="搜索账号、角色、部门"]')
  await search.setValue('SY')
  await search.setValue('SYN-000001 ')
  expect(identity.getUsers).toHaveBeenCalledTimes(1)
  expect(original.aborted).toBe(true)
  identity.getUsers.mockResolvedValue({ items: [], total: 1, directory_total: 1000, departments: ['IT'], page: 1 })
  await vi.advanceTimersByTimeAsync(200)
  expect(identity.getUsers).toHaveBeenCalledTimes(2)
  expect(identity.getUsers.mock.calls[1][0].params.q).toBe('SYN-000001')
  expect(wrapper.text()).toContain('匹配 1 条记录')
})

it('shows a directory request failure and recovers via refresh', async () => {
  identity.getVouches.mockResolvedValue([])
  identity.getUsers.mockRejectedValueOnce(new Error('目录不可用'))
  const wrapper = render(Identities)
  await flushPromises()
  expect(wrapper.text()).toContain('目录不可用')
  expect(button(wrapper, '新增身份').element.disabled).toBe(true)
  identity.getUsers.mockResolvedValue({ items: [], total: 0, directory_total: 0, departments: [], page: 1 })
  await button(wrapper, '刷新').trigger('click')
  await flushPromises()
  expect(wrapper.text()).not.toContain('目录不可用')
  expect(button(wrapper, '新增身份').element.disabled).toBe(false)
})

const weights = [ ['role','dept'], ['role','history'], ['dept','history'] ].map(([factor_row,factor_col]) => ({ factor_row, factor_col, weight_value: 2 }))
it('loads both policy types and submits normalized AHP weights', async () => {
  policy.getAHP.mockResolvedValue(weights)
  policy.getAttributes.mockResolvedValue([{ attribute_type: 'role', attribute_value: 'employee', score: '60' }])
  policy.saveAHP.mockResolvedValue({ message: '保存成功' })
  policy.saveAttributes.mockResolvedValue({ message: '保存成功' })
  const wrapper = render(Policies)
  await flushPromises()
  await wrapper.get('form').trigger('submit')
  await flushPromises()
  expect(policy.saveAHP).toHaveBeenCalledWith(weights)
  await button(wrapper, '保存全局规则').trigger('click')
  await flushPromises()
  expect(policy.saveAttributes).toHaveBeenCalledWith([{ attribute_type: 'role', attribute_value: 'employee', score: 60 }])
})

it('isolates policy loading errors and blocks invalid or incomplete rules', async () => {
  policy.getAHP.mockRejectedValue(new Error('AHP 不可用'))
  policy.getAttributes.mockResolvedValue([])
  const wrapper = render(Policies)
  await flushPromises()
  expect(wrapper.text()).toContain('AHP 不可用')
  expect(button(wrapper, '保存 AHP 权重').element.disabled).toBe(true)
  await button(wrapper, '新增规则').trigger('click')
  await button(wrapper, '保存全局规则').trigger('click')
  expect(policy.saveAttributes).not.toHaveBeenCalled()
})
