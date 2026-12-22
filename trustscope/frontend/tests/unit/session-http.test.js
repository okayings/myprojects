import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import axios from 'axios'
import { session, clearSession, setSession, homeRoute } from '../../src/utils/session'
import http, { errorMessage, isCanceled, setSessionExpiredHandler } from '../../src/utils/http'
import * as auth from '../../src/api/auth'
import * as identity from '../../src/api/identity'
import * as policy from '../../src/api/policy'
import * as trust from '../../src/api/trust'

const oldAdapter = http.defaults.adapter
const user = { token: 'fake-token', user_id: 'staff', role: 'employee' }

function reject(config, status, data) {
  return Promise.reject(new axios.AxiosError('HTTP error', 'ERR_BAD_REQUEST', config, {}, {
    status, data, config, headers: {},
  }))
}

beforeEach(() => {
  clearSession()
  localStorage.clear()
  setSessionExpiredHandler(() => {})
})
afterEach(() => {
  http.defaults.adapter = oldAdapter
  clearSession()
})

describe('session', () => {
  it('persists complete sessions, chooses role-dependent home and clears only session keys', () => {
    localStorage.setItem('theme', 'dark')
    expect(homeRoute()).toBe('/portal')
    setSession(user)
    expect(session.value).toEqual({token: 'fake-token', id: 'staff', role: 'employee'})
    expect(localStorage.getItem('jwt_token')).toBe('fake-token')
    setSession({...user, role:'admin'})
    expect(homeRoute()).toBe('/admin')
    clearSession()
    expect(session.value).toBeNull()
    expect(localStorage.getItem('theme')).toBe('dark')
  })

  it('rejects incomplete login data', () => {
    expect(() => setSession({token:'x',user_id:'staff'})).toThrow('服务器未返回完整认证信息')
    expect(session.value).toBeNull()
  })
})

describe('unified API client', () => {
  it('attaches the current bearer in protected requests and unwraps data', async () => {
    setSession(user)
    const adapter = vi.fn(async config => ({
      data: {status:'success', score:82}, status:200, config, headers:{}
    }))
    http.defaults.adapter = adapter
    const result = await trust.getStatus()
    expect(result.score).toBe(82)
    expect(adapter.mock.calls[0][0].headers.Authorization).toBe('Bearer fake-token')
    await auth.login({ id: 'staff', password: 'fixture' })
    expect(adapter.mock.calls[1][0].headers.Authorization).toBeUndefined()
  })

  it('rejects domain error payloads', async () => {
    http.defaults.adapter = async config => ({ status:200, data:{status:'error', error:'业务失败'},config,headers:{} })
    await expect(http.get('/failure')).rejects.toThrow('业务失败')
  })

  it('preserves a session on MFA and vouch challenges and failed public login', async () => {
    setSession(user)
    const expiry = vi.fn()
    setSessionExpiredHandler(expiry)
    for (const error of ['MFA Required', 'Vouch Required']) {
      http.defaults.adapter = config => reject(config, 401, { error })
      await expect(trust.accessResource('/resource')).rejects.toBeTruthy()
      expect(session.value.id).toBe('staff')
    }
    http.defaults.adapter = config => reject(config, 401, { error:'登录失败' })
    await expect(auth.login({})).rejects.toBeTruthy()
    await expect(auth.verifyMfa('123456')).rejects.toBeTruthy()
    expect(expiry).not.toHaveBeenCalled()
  })

  it('expires the matching session on 401 but leaves a newer session intact', async () => {
    const expiry = vi.fn()
    setSessionExpiredHandler(expiry)
    setSession(user)
    http.defaults.adapter = config => {
      setSession({...user, token:'new-token'})
      return reject(config, 401,{error:'invalid'})
    }
    await expect(http.get('/private')).rejects.toBeTruthy()
    expect(session.value.token).toBe('new-token')
    http.defaults.adapter = config => reject(config, 401,{error:'invalid'})
    await expect(http.get('/private')).rejects.toBeTruthy()
    expect(session.value).toBeNull()
    expect(expiry).toHaveBeenCalledOnce()
  })

  it('maps timeout, forbidden, network and backend messages', () => {
    expect(errorMessage({response:{status:403,data:{message:'越权'}}})).toBe('越权')
    expect(errorMessage({code:'ECONNABORTED'})).toContain('请求超时')
    expect(errorMessage(new axios.AxiosError('Network Error'))).toContain('网络连接失败')
    expect(errorMessage({response:{data:{error:'业务异常'}}})).toBe('业务异常')
    expect(errorMessage({})).toBe('操作失败')
    expect(isCanceled(new axios.CanceledError())).toBe(true)
  })

  it('preserves methods, paths, encoded identities and query parameters in the domain APIs', async () => {
    const calls = []
    http.defaults.adapter = async config => {
      calls.push([config.method,config.url,config.params,config.data])
      return {status:200, data:{status:'success'},config,headers:{}}
    }
    await identity.getUsers({params:{page:2,page_size:50}})
    await identity.createUser({ id:'u/a' })
    await identity.updateUser('u/a',{})
    await identity.deleteUser('u/a')
    await identity.unblockUser('u/a')
    await identity.getVouches()
    await identity.approveVouch('u/a')
    await auth.register({})
    await auth.setupMfa({})
    await policy.getAHP({})
    await policy.saveAHP([])
    await policy.getAttributes({})
    await policy.saveAttributes([])
    await trust.getSummary({})
    await trust.getAuditLogs({})
    expect(calls[0][2]).toEqual({page:2,page_size:50})
    expect(calls.slice(1,5).map(c=>c.slice(0,2))).toEqual([
      ['post','/api/admin/users'],['put','/api/admin/users/u%2Fa'],
      ['delete','/api/admin/users/u%2Fa'],['post','/api/admin/unblock/u%2Fa'],
    ])
    expect(calls.slice(5).map(c=>c[0])).toEqual(['get','post','post','get','get','post','get','post','get','get'])
  })
})
