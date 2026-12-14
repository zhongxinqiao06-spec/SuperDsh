import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { mount, flushPromises } from '@vue/test-utils'
import { useStudioChat } from '@/composables/studio/use-studio-chat'
import { chatApi } from '@/api/studio/chat-api'
import { chatFormat } from '@/utils/studio/chat-media'
import { conversationApi } from '@/api/workbench/conversation-api'
import type { Candidate, ChatDetail, Delivery } from '@/types/studio/chat'

const replace = vi.hoisted(() => vi.fn())
vi.mock('vue-router', () => ({ useRouter: () => ({ replace }) }))
vi.mock('@/store/modules/auth-store', () => ({
  useAuthStore: () => ({ generation: 1, can: () => true }),
}))
vi.mock('@/api/workbench/conversation-api', () => ({
  conversationApi: {
    ticket: vi.fn(async () => ({ ticket: 'test' })),
    snapshot: vi.fn(async () => ({
      session: { status: 'idle' },
      timeline: { items: [] },
    })),
    send: vi.fn(),
  },
}))
vi.mock('@/api/studio/chat-api', () => ({
  chatApi: {
    capabilities: vi.fn(async () => ({ enabled: true, delivery: true })),
    recent: vi.fn(async () => ({ items: [] })),
    runtime: vi.fn(async () => ({ agent: { status: 'running' } })),
    preview: vi.fn(
      (_id: string, c: Candidate, role?: string) => c.ref + '/' + role,
    ),
    file: vi.fn((work: string, version: string, role: string) =>
      [work, version, role].join('/'),
    ),
    detail: vi.fn(),
    render: vi.fn(),
    renders: vi.fn(),
    prepare: vi.fn(),
    resolve: vi.fn(),
  },
}))
const choices: Candidate[] = ['a', 'b'].map((letter) => ({
  ref: 'image_' + letter.repeat(64),
  sha256: letter.repeat(64),
  width: 100,
  height: 120,
  checked: true,
  parentRef: null,
}))
const detail: ChatDetail = {
  threadId: 'first',
  workId: null,
  title: '海报',
  lifecycle: 'active',
  revision: 0,
  version: 0,
  updated: '',
  candidates: choices,
  versions: [],
  pending: null,
}
const pending: Delivery = {
  ...detail,
  id: 'order',
  requestKey: 'save',
  version: null,
  state: 'pending',
  candidate: choices[0]!,
  planHash: 'digest',
  includesBase: false,
}
let chat: ReturnType<typeof useStudioChat>
let release: () => void

describe('对话创作', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    vi.stubGlobal(
      'WebSocket',
      class {
        close() {}
      },
    )
    vi.mocked(chatApi.detail).mockImplementation(async () => ({ ...detail }))
    const wrapper = mount(
      defineComponent({
        setup() {
          chat = useStudioChat('first', '')
          return () => h('div')
        },
      }),
    )
    release = () => wrapper.unmount()
    await flushPromises()
  })
  afterEach(() => release())
  it('后台结果进入候选，保留已选画面和输入，结束后停止查询', async () => {
    vi.useFakeTimers()
    try {
      const selected = choices[0]!
      chat.choose(selected)
      chat.text = '保留这条输入'
      const job = {
        id: 'job',
        threadId: 'first',
        revision: 1,
        baseRevision: 0,
        state: 'queued' as const,
        sourceRef: selected.ref,
        ref: null,
        error: null,
        summary: '短片',
        updated: '',
        frames: 12,
        completed: 0,
      }
      const result = {
        ...selected,
        ref: 'video_' + 'c'.repeat(64),
        kind: 'video' as const,
        renderId: 'job',
      }
      const done = {
        ...job,
        state: 'ready' as const,
        ref: result.ref,
        completed: 12,
      }
      vi.mocked(chatApi.render).mockResolvedValue(job)
      vi.mocked(chatApi.renders).mockResolvedValue({ items: [done] })
      vi.mocked(chatApi.detail).mockResolvedValue({
        ...detail,
        candidates: [...choices, result],
        renders: [done],
      })
      await chat.startRender({
        ref: selected.ref,
        revision: 0,
        seconds: 2,
        fps: 6,
        confirmed: true,
        requestKey: 'a',
      })
      expect(chat.rendering).toBe(true)
      await vi.advanceTimersByTimeAsync(6000)
      expect(chatApi.renders).toHaveBeenCalledTimes(1)
      expect(chat.shown?.ref).toBe(selected.ref)
      expect(chat.text).toBe('保留这条输入')
      expect(chat.candidates.at(-1)?.ref).toBe(result.ref)
      expect(chat.rendering).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
  it('显示独立媒体，后续局改同时传父稿及所选视频的摘要', async () => {
    const scene: Candidate = { ...choices[0]!, kind: 'scene' }
    const video: Candidate = {
      ...choices[1]!,
      kind: 'video',
      ref: 'video_' + 'c'.repeat(64),
      parentRef: scene.ref,
    }
    vi.mocked(chatApi.detail).mockResolvedValue({
      ...detail,
      candidates: [scene, video],
    })
    await chat.sync()
    expect(chat.mediaPath('video')).toBe(video.ref + '/video')
    chat.text = '把推进改为后退'
    chat.local = true
    await chat.send()
    for (const text of [scene.ref, scene.sha256, video.ref, video.sha256])
      expect(vi.mocked(conversationApi.send).mock.calls[0]![1].text).toContain(
        text,
      )
    expect(chatFormat('video').extension).toBe('.mp4')
    expect(chatFormat('interaction').role).toBe('interaction')
    expect(chatFormat().extension).toBe('.png')
  })
  it('重开已保存漫游时从专属版本读取场景、封面与离线巡游', async () => {
    const saved: Delivery = {
      ...pending,
      state: 'committed',
      workId: 'work',
      version: 2,
      candidate: { ...choices[1]!, kind: 'interaction' },
    }
    vi.mocked(chatApi.detail).mockResolvedValue({
      ...detail,
      candidates: [],
      versions: [saved],
    })
    await chat.sync()
    expect(chat.mediaPath('viewer')).toBe('work/order/viewer')
    expect(chat.mediaPath('page')).toBe('work/order/page')
    expect(chat.path).toBe('work/order/cover')
  })
  it('恢复草稿只读状态，不会预热模型。退回前稿局改，网络失败重试复用消息身份', async () => {
    expect(chatApi.runtime).not.toHaveBeenCalled()
    expect(chat.selected?.ref).toBe(choices[1]!.ref)
    chat.choose(choices[0]!)
    chat.local = true
    chat.text = '只改颜色'
    vi.mocked(conversationApi.send).mockRejectedValueOnce(new Error('连接中断'))
    await chat.send()
    expect(chat.text).toBe('只改颜色')
    await chat.send()
    const [first, retry] = vi.mocked(conversationApi.send).mock.calls
    expect(first![1].text).toContain(choices[0]!.ref)
    expect(first![1].text).not.toContain(choices[1]!.ref)
    expect(retry![1].clientMessageId).toBe(first![1].clientMessageId)
    expect(chat.text).toBe('')
  })
  it('只在提交成功后跳转，确认期间不可换稿', async () => {
    chat.choose(choices[0]!)
    vi.mocked(chatApi.prepare).mockResolvedValue(pending)
    await chat.save()
    chat.choose(choices[1]!)
    expect(chat.selected?.ref).toBe(choices[0]!.ref)
    expect(replace).not.toHaveBeenCalled()
    vi.mocked(chatApi.resolve).mockResolvedValue({
      ...pending,
      state: 'committed',
      version: 1,
      workId: 'saved',
    })
    await chat.confirm(true)
    expect(replace).toHaveBeenCalledWith({
      path: '/entertainment/works',
      query: { focus: 'saved' },
    })
  })
  it('离开页面后不允许迟到的保存结果劫持导航', async () => {
    vi.mocked(chatApi.prepare).mockResolvedValue(pending)
    await chat.save()
    vi.mocked(chatApi.resolve).mockResolvedValue({
      ...pending,
      state: 'committed',
      workId: 'saved',
    })
    const result = chat.confirm(true)
    release()
    await result
    expect(replace).not.toHaveBeenCalled()
  })
})
