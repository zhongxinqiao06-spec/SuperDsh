import { expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { creationTurns } from '@/utils/studio/creation-steps'
import StudioCreationFlow from '@/views/studio/components/StudioCreationFlow.vue'
import StudioChatPlayer from '@/views/studio/components/StudioChatPlayer.vue'
import { chatApi } from '@/api/studio/chat-api'

vi.mock('@/api/studio/chat-api', () => ({ chatApi: { blob: vi.fn() } }))

it('混合消息在正文到达后保留折叠摘要，隐藏思考块原文', () => {
  const blocks = [
    {
      type: 'thinking',
      text: '内部内容',
      summaries: [{ text: '检查镜头方向' }],
    },
  ]
  const item = {
    id: 'a',
    type: 'message',
    role: 'assistant',
    content: { blocks },
  }
  const first = creationTurns([item], {}).at(-1)!
  expect(first.steps[0]).toMatchObject({
    note: '检查镜头方向',
    state: 'working',
  })
  expect(first.replying).toBe(false)
  const content = {
    blocks: [...blocks, { type: 'text', text: '已经完成调整。' }],
  }
  const final = creationTurns([{ ...item, content }], {}).at(-1)!
  expect(final.steps).toHaveLength(1)
  expect(final.steps[0]?.state).toBe('done')
  expect(final.replying).toBe(true)
  expect(JSON.stringify(final)).not.toContain('内部内容')
})

it('按轮次折叠操作，只展示可读摘要与本会话工具的阶段，不展示原始内容', async () => {
  const turns = creationTurns(
    [
      { id: 'old', type: 'message', role: 'user' },
      {
        id: 't',
        type: 'tool',
        status: 'done',
        content: { toolName: 'bound_a' },
      },
      { id: 'u', type: 'message', role: 'user' },
      {
        id: 'x',
        type: 'tool',
        status: 'failed',
        content: {
          toolName: 'bound_a',
          input: { action: 'patch', param: '不得显示' },
          output: '不得显示',
        },
      },
      {
        id: 's',
        type: 'system',
        role: 'assistant',
        status: 'running',
        content: {
          kind: 'reasoning',
          summaries: [{ text: '核对镜头高度' }],
          rawText: '内部内容',
          text: '内部内容',
        },
      },
    ],
    { bound_a: 'scene' },
  )
  const turn = turns.at(-1)!
  expect(turn.steps).toHaveLength(2)
  const w = mount(StudioCreationFlow, {
    props: { turn, active: true },
    global: { stubs: { ElButton: true } },
  })
  expect(w.text()).toContain('思考中')
  expect(w.get('button').attributes('aria-expanded')).toBe('false')
  await w.get('button').trigger('click')
  expect(w.get('button').attributes('aria-expanded')).toBe('true')
  expect(w.text()).toContain('核对镜头高度')
  expect(w.text()).toContain('调整三维场景')
  expect(w.text()).not.toMatch(/内部内容|不得显示|bound_a/)
  await w.setProps({ active: false })
  expect(w.text()).not.toContain('进行中')
  w.unmount()
})

it('直接从播放器下载 HTML，全屏和退出不替换 iframe 或增加请求', async () => {
  const html = '<!doctype html><html lang="zh-CN">漫游</html>'
  vi.mocked(chatApi.blob).mockResolvedValue({
    type: 'text/plain',
    text: async () => html,
  } as Blob)
  const create = vi.fn(() => 'blob:local')
  const link = vi
    .spyOn(HTMLAnchorElement.prototype, 'click')
    .mockImplementation(() => {})
  vi.stubGlobal(
    'URL',
    Object.assign(class extends URL {}, {
      createObjectURL: create,
      revokeObjectURL: vi.fn(),
    }),
  )
  const w = mount(StudioChatPlayer, {
    props: {
      mode: 'viewer',
      path: 'candidate/viewer',
      label: '三维漫游',
      filename: '观星台',
    },
    attachTo: document.body,
    global: { stubs: { ElButton: { template: '<button><slot/></button>' } } },
  })
  try {
    await flushPromises()
    const frame = w.get('iframe').element
    expect(frame.getAttribute('sandbox')).toBe('allow-scripts')
    expect(frame.getAttribute('srcdoc')).toBe(html)
    const [download, toggle] = w.findAll('button')
    await toggle!.trigger('click')
    expect(w.text()).toContain('退出全屏')
    await download!.trigger('click')
    expect(link.mock.instances[0]).toMatchObject({
      download: '观星台-三维漫游.html',
    })
    expect(create).toHaveBeenCalledTimes(1)
    await toggle!.trigger('click')
    expect(w.get('iframe').element).toBe(frame)
    expect(chatApi.blob).toHaveBeenCalledTimes(1)
  } finally {
    w.unmount()
  }
})
