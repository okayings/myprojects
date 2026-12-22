import { mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { usePolling } from '../../src/composables/usePolling'
import { nextTick } from 'vue'

const mounted = []
let hidden
function createPolling(task, interval=100) {
  let poll
  const wrapper = mount({setup(){ poll=usePolling(task,interval); return () => null }})
  mounted.push(wrapper)
  return {poll,wrapper}
}
function deferred() {
  let resolve, reject
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no})
  return {promise,resolve,reject}
}
const tick = async (ms=0) => {
  await vi.advanceTimersByTimeAsync(ms)
  await nextTick()
}

beforeEach(() => {
  vi.useFakeTimers()
  hidden=false
  Object.defineProperty(document, 'hidden', {configurable:true,get:()=>hidden})
})
afterEach(() => {
  for (const wrapper of mounted.splice(0)) if (wrapper.exists()) wrapper.unmount()
  vi.useRealTimers()
  delete document.hidden
})

describe('usePolling lifecycle and concurrency', () => {
  it('waits for each request to complete before scheduling another', async () => {
    const pending=deferred()
    const task=vi.fn().mockImplementationOnce(()=>pending.promise).mockResolvedValue(undefined)
    const {poll}=createPolling(task)
    expect(task).toHaveBeenCalledTimes(1)
    expect(poll.loading.value).toBe(true)
    await tick(500)
    expect(task).toHaveBeenCalledTimes(1)
    pending.resolve()
    await tick()
    expect(poll.updatedAt.value).toBeInstanceOf(Date)
    await tick(100)
    expect(task).toHaveBeenCalledTimes(2)
  })

  it('cancels a stale request on refresh and waits before starting the replacement', async () => {
    const pending=deferred()
    const task=vi.fn().mockImplementationOnce(()=>pending.promise).mockResolvedValue(undefined)
    const {poll}=createPolling(task)
    const original=task.mock.calls[0][0]
    poll.refresh()
    expect(original.aborted).toBe(true)
    expect(task).toHaveBeenCalledTimes(1)
    pending.resolve()
    await tick()
    expect(task).toHaveBeenCalledTimes(2)
    expect(task.mock.calls[1][0].aborted).toBe(false)
  })

  it('pauses and resumes, and removes the timer on unmount', async () => {
    const task=vi.fn().mockResolvedValue(undefined)
    const {poll,wrapper}=createPolling(task)
    await tick()
    poll.pause()
    await tick(1000)
    expect(task).toHaveBeenCalledTimes(1)
    poll.resume()
    await tick()
    expect(task).toHaveBeenCalledTimes(2)
    const remove=vi.spyOn(document,'removeEventListener')
    wrapper.unmount()
    await tick(1000)
    expect(task).toHaveBeenCalledTimes(2)
    expect(remove).toHaveBeenCalledWith('visibilitychange',expect.any(Function))
    remove.mockRestore()
  })

  it('pauses hidden documents and refreshes on visibility restoration', async () => {
    const task=vi.fn().mockResolvedValue(undefined)
    createPolling(task)
    await tick()
    hidden=true
    document.dispatchEvent(new Event('visibilitychange'))
    await tick(500)
    expect(task).toHaveBeenCalledTimes(1)
    hidden=false
    document.dispatchEvent(new Event('visibilitychange'))
    await tick()
    expect(task).toHaveBeenCalledTimes(2)
  })

  it('reports failures, retries and clears the error when successful', async () => {
    const task=vi.fn().mockRejectedValueOnce(new Error('故障')).mockResolvedValue(undefined)
    const {poll}=createPolling(task)
    await tick()
    expect(poll.error.value).toBe('故障')
    expect(poll.loading.value).toBe(false)
    await tick(100)
    expect(poll.error.value).toBe('')
    expect(poll.updatedAt.value).toBeInstanceOf(Date)
  })

  it('aborts active requests on unmount and does not apply late results', async () => {
    const pending=deferred()
    const task=vi.fn().mockReturnValue(pending.promise)
    const {poll,wrapper}=createPolling(task)
    wrapper.unmount()
    expect(task.mock.calls[0][0].aborted).toBe(true)
    pending.reject(new Error('late error'))
    await tick(500)
    expect(task).toHaveBeenCalledTimes(1)
    expect(poll.error.value).toBe('')
    expect(poll.updatedAt.value).toBe(null)
  })
})
