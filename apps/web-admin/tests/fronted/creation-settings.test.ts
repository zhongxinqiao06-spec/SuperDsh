import { afterEach, expect, it, vi } from 'vitest'
import { useCreationSettings } from '@/composables/products/use-creation-settings'

afterEach(() => {
  vi.unstubAllGlobals()
})

it('产品变更只通知本产品，平台变更通知两边，不发送模型或账号数据', () => {
  const events: [string, unknown][] = []
  const closed = vi.fn()
  vi.stubGlobal(
    'BroadcastChannel',
    class {
      constructor(readonly name: string) {}
      postMessage(data: unknown) {
        events.push([this.name, data])
      }
      close = closed
    },
  )
  const notify = useCreationSettings()
  notify('office')
  notify('entertainment')
  notify('platform')
  expect(events).toEqual([
    ['starbridge.office.settings', null],
    ['starbridge.entertainment.settings', null],
    ['starbridge.office.settings', null],
    ['starbridge.entertainment.settings', null],
  ])
  expect(closed).toHaveBeenCalledTimes(4)
})

it('禁用跨页通道不影响保存结果', () => {
  vi.stubGlobal('BroadcastChannel', undefined)
  expect(() => useCreationSettings()('platform')).not.toThrow()
})
