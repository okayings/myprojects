import { mount, shallowMount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import Radar from '../../src/components/TrustRadarChart.vue'
import TrustStatusPanel from '../../src/components/TrustStatusPanel.vue'
import DeviceContext from '../../src/components/DeviceContext.vue'
import StatusFeedback from '../../src/components/StatusFeedback.vue'

const {chart,init} = vi.hoisted(()=>{
  const chart={setOption:vi.fn(),resize:vi.fn(),dispose:vi.fn()}
  return {chart,init:vi.fn(()=>chart)}
})
vi.mock('echarts/core',()=>({init,use:vi.fn()}))
vi.mock('echarts/charts',()=>({RadarChart:{}}))
vi.mock('echarts/components',()=>({RadarComponent:{},TooltipComponent:{}}))
vi.mock('echarts/renderers',()=>({CanvasRenderer:{}}))
let callback, observe, disconnect
beforeEach(()=>{
  vi.clearAllMocks()
  observe=vi.fn();disconnect=vi.fn()
  vi.stubGlobal('ResizeObserver',class {constructor(cb){callback=cb}observe(...args){observe(...args)}disconnect(){disconnect()}})
})
afterEach(()=>vi.unstubAllGlobals())
const stubs={'el-tag':{template:'<span><slot /></span>'},'el-alert':{template:'<div><slot /></div>'},'el-button':{template:'<button><slot /></button>'}}

it('initializes, updates, responds to resize and disposes the chart once', async () => {
  const wrapper=mount(Radar,{props:{scores:{behavior:70,network:80,device:90}}})
  expect(init).toHaveBeenCalledOnce()
  expect(observe).toHaveBeenCalledOnce()
  expect(chart.setOption.mock.calls[0][0].series[0].data[0].value).toEqual([70,80,90])
  await wrapper.setProps({scores:{behavior:10,network:20,device:30}})
  expect(chart.setOption.mock.calls.at(-1)[0].series[0].data[0].value).toEqual([10,20,30])
  expect(init).toHaveBeenCalledOnce()
  callback()
  expect(chart.resize).toHaveBeenCalledOnce()
  await wrapper.setProps({scores:{behavior:null}})
  expect(chart.setOption.mock.calls.at(-1)[0].series[0].data).toEqual([])
  wrapper.unmount()
  expect(disconnect).toHaveBeenCalledOnce()
  expect(chart.dispose).toHaveBeenCalledOnce()
})

it('renders the trust thresholds and unknown score correctly', async () => {
  const wrapper=shallowMount(TrustStatusPanel,{props:{status:null,dimensions:{}},global:{stubs}})
  expect(wrapper.text()).toContain('待评估')
  for (const [score,label] of [[80,'高信任分'],[75,'需关注'],[74,'低信任分']]){
    await wrapper.setProps({status:{score}})
    expect(wrapper.text()).toContain(label)
  }
  wrapper.unmount()
})

it('renders device presence, protection and MFA states', async () => {
  const wrapper=mount(DeviceContext,{props:{status:null},global:{stubs}})
  expect(wrapper.text()).toContain('等待同步')
  await wrapper.setProps({status:{attributes:{role:'employee',department:'IT'},mfa_bound:true,device_info:{os:'Windows',firewall:'ON',disk:'OFF'}}})
  expect(wrapper.text()).toContain('探针在线')
  expect(wrapper.text()).toContain('已开启')
  expect(wrapper.text()).toContain('未加密')
  expect(wrapper.text()).toContain('已绑定')
  await wrapper.setProps({status:{device_info:{}}})
  expect(wrapper.text()).toContain('探针未连入')
  wrapper.unmount()
})

it('renders async status and emits retry', async () => {
  const wrapper=mount(StatusFeedback,{props:{loading:true},global:{stubs}})
  expect(wrapper.text()).toContain('正在同步')
  await wrapper.setProps({loading:false,updatedAt:new Date()})
  expect(wrapper.text()).toContain('更新于')
  await wrapper.setProps({error:'网络异常'})
  await wrapper.find('button').trigger('click')
  expect(wrapper.emitted('retry')).toHaveLength(1)
  wrapper.unmount()
})
