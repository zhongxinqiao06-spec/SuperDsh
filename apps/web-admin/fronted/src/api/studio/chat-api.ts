import { request } from '@/utils/request'
import type { ChatFile, ChatPreview } from '@/types/studio/chat'
import type {
  Candidate,
  ChatDetail,
  ChatRender,
  RenderRequest,
  ChatSummary,
  Delivery,
} from '@/types/studio/chat'
import type { UploadedAttachment } from '@/types/workbench/models'

const base = '/studio/chat'
const threads = base + '/threads'
const thread = (id: string) => threads + '/' + encodeURIComponent(id)
const work = (id: string) => base + '/works/' + encodeURIComponent(id)
const delivery = (id: string) => thread(id) + '/deliveries'
const post = <T>(path: string, body: unknown, signal: AbortSignal) =>
  request<T>(path, { method: 'POST', body, signal, timeoutMs: 120000 })

/** 对话只提交候选标识和操作意图，绑定、校验、审批及落库在后端完成。 */
export const chatApi = {
  capabilities: (signal: AbortSignal) =>
    request<{ enabled: boolean; delivery?: boolean }>(base + '/capabilities', {
      signal,
    }),
  recent: (signal: AbortSignal) =>
    request<{ items: ChatSummary[] }>(threads, { signal }),
  create: (requestKey: string, signal: AbortSignal) =>
    post<{ sessionId: string }>(threads, { requestKey }, signal),
  detail: (id: string, signal: AbortSignal) =>
    request<ChatDetail>(thread(id), { signal }),
  render: (id: string, body: RenderRequest, signal: AbortSignal) =>
    post<ChatRender>(thread(id) + '/renders', body, signal),
  renders: (id: string, signal: AbortSignal) =>
    request<{ items: ChatRender[] }>(thread(id) + '/renders', { signal }),
  work: (id: string, signal: AbortSignal) =>
    request<ChatDetail>(work(id), { signal }),
  runtime: (id: string, prepare: boolean, signal: AbortSignal) =>
    request<{ agent: { status: string; error?: string } }>(
      thread(id) + '/runtime' + (prepare ? '/prepare' : ''),
      { method: prepare ? 'POST' : 'GET', signal },
    ),
  preview: (id: string, c: Candidate, role: ChatPreview = 'cover') =>
    thread(id) +
    '/candidates/' +
    encodeURIComponent(c.ref) +
    (role === 'cover' && c.ref.startsWith('image_')
      ? '/preview'
      : '/media/' + role),
  file: (id: string, version: string, role: ChatFile) =>
    work(id) + '/versions/' + encodeURIComponent(version) + '/' + role,
  blob: (path: string, signal: AbortSignal) =>
    request<Blob>(path, { signal, responseType: 'blob', timeoutMs: 90000 }),
  attach: (
    id: string,
    file: File,
    contentBase64: string,
    signal: AbortSignal,
  ) =>
    post<{ attachment: UploadedAttachment }>(
      '/sessions/' + encodeURIComponent(id) + '/attachments',
      { name: file.name, mediaType: file.type, contentBase64 },
      signal,
    ),
  prepare: (
    id: string,
    body: Pick<Delivery, 'requestKey' | 'title' | 'revision'> & { ref: string },
    signal: AbortSignal,
  ) => post<Delivery>(delivery(id), body, signal),
  resolve: (order: Delivery, confirm: boolean, signal: AbortSignal) =>
    post<Delivery>(
      delivery(order.threadId) +
        '/' +
        encodeURIComponent(order.id) +
        (confirm ? '/confirm' : '/cancel'),
      confirm ? { planHash: order.planHash } : undefined,
      signal,
    ),
}
