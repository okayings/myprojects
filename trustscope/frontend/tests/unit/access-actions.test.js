import { mount } from '@vue/test-utils'
import { beforeEach, afterEach, expect, it, vi } from 'vitest'
import { accessResource } from '../../src/api/trust'
import { setupMfa, verifyMfa } from '../../src/api/auth'
import { useAccessActions } from '../../src/composables/useAccessActions'
import { ElMessage } from 'element-plus'

vi.mock('../../src/api/trust',()=>({accessResource:vi.fn()}))
vi.mock('../../src/api/auth',()=>({setupMfa:vi.fn(),verifyMfa:vi.fn()}))
vi.mock('element-plus',()=>({ElMessage:{warning:vi.fn(),success:vi.fn(),error:vi.fn()}}))
vi.mock('qrcode',()=>({default:{toDataURL:vi.fn().mockResolvedValue('data:image/png;base64,stub')}}))
const resource={path:'/api/normal_data',label:'业务'}
let wrapper
function mountAccess(bound=false) {
  let actions
  const poll={pause:vi.fn(),resume:vi.fn()}
  const onAdmin=vi.fn()
  wrapper=mount({setup(){actions=useAccessActions({headers:()=>({'X-Simulate-IP':'test'}),poll,isMfaBound:()=>bound,onAdmin});return ()=>null}})
  return {actions,poll,onAdmin}
}
const challenge = (error)=>({response:{status:401,data:{error}}})
beforeEach(()=>{vi.clearAllMocks();vi.useFakeTimers()})
afterEach(()=>{wrapper?.unmount();vi.useRealTimers()})

it('records access success, pauses and resumes status polling', async () => {
  accessResource.mockResolvedValueOnce({data:'hello'})
  const {actions,poll}=mountAccess()
  await actions.request(resource)
  expect(actions.events.value[0].message).toContain('hello')
  expect(poll.pause).toHaveBeenCalledOnce()
  expect(poll.resume).toHaveBeenCalledOnce()
  expect(actions.busy.value).toBe(false)
})

it('routes administrators after successful permission check', async () => {
  accessResource.mockResolvedValueOnce({})
  const {actions,onAdmin}=mountAccess()
  await actions.request({...resource,admin:true})
  expect(onAdmin).toHaveBeenCalledOnce()
})

it('rechecks vouching, loads MFA binding and verifies code', async () => {
  accessResource.mockRejectedValueOnce(challenge('Vouch Required')).mockRejectedValueOnce(challenge('MFA Required'))
  setupMfa.mockResolvedValueOnce({secret_key:'fixture-secret',uri:'otpauth://test'})
  verifyMfa.mockResolvedValueOnce({})
  const {actions}=mountAccess()
  await actions.request(resource)
  expect(actions.challenge.value).toBe('vouch')
  await vi.advanceTimersByTimeAsync(1000)
  expect(actions.countdown.value).toBe(119)
  await actions.retry()
  expect(actions.challenge.value).toBe('mfa')
  expect(actions.setup.value.secret).toBe('fixture-secret')
  await actions.submitMfa()
  expect(ElMessage.warning).toHaveBeenCalled()
  actions.code.value='123456'
  await actions.submitMfa()
  expect(verifyMfa).toHaveBeenCalledWith('123456',expect.any(Object))
  expect(actions.dialog.value).toBe(false)
})

it('does not load a binding for an existing MFA, shows access refusal and failed verification', async () => {
  accessResource.mockRejectedValueOnce(challenge('MFA Required')).mockRejectedValueOnce({response:{status:403,data:{message:'拒绝'}}})
  verifyMfa.mockRejectedValueOnce(new Error('验证码错误'))
  const {actions}=mountAccess(true)
  await actions.request(resource)
  expect(setupMfa).not.toHaveBeenCalled()
  actions.code.value='123456'
  await actions.submitMfa()
  expect(ElMessage.error).toHaveBeenCalledWith('验证码错误')
  await actions.request(resource)
  expect(actions.events.value[0].message).toContain('拒绝')
})

it('expires the vouch timer and clears it on unmount', async () => {
  accessResource.mockRejectedValueOnce(challenge('Vouch Required'))
  const {actions}=mountAccess()
  await actions.request(resource)
  await vi.advanceTimersByTimeAsync(120000)
  expect(actions.dialog.value).toBe(false)
  expect(actions.events.value[0].message).toContain('超时')
  expect(vi.getTimerCount()).toBe(0)
})
