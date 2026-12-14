/** 对话草稿可独立恢复。只有经过确认的版本才有作品编号。 */
export interface ChatSummary {
  threadId: string
  workId: string | null
  title: string
  lifecycle: 'active' | 'archived'
  revision: number
  version: number
  updated: string
}

export type ChatKind = 'image' | 'scene' | 'video' | 'interaction'
export type ChatPreview = 'cover' | 'video' | 'viewer' | 'page'
export type ChatFile = ChatPreview | 'source' | 'image' | 'interaction'

export interface Candidate {
  renderId?: string
  baseRevision?: number
  kind?: ChatKind
  frames?: number | null
  fps?: number | null
  views?: number | null
  hasVideo?: boolean | null
  movieRef?: string | null
  ref: string
  parentRef: string | null
  sha256: string
  width: number
  height: number
  checked: boolean | null
  issues?: string[]
}

export interface Delivery extends Pick<
  ChatSummary,
  'threadId' | 'workId' | 'title' | 'revision' | 'updated'
> {
  id: string
  version: number | null
  state: 'preparing' | 'pending' | 'approved' | 'cancelled' | 'committed'
  requestKey: string
  candidate: Candidate
  planHash: string | null
  includesBase: boolean
}

export interface ChatDetail extends ChatSummary {
  /** 当前会话的冻结工具名到可展示阶段的映射，不作为授权依据。 */
  toolStages?: Record<string, string>
  renders?: ChatRender[]
  versions: Delivery[]
  pending: Delivery | null
  candidates?: Candidate[]
}

/** 仅传可显示的制作范围和帧进度。任务令牌和缓存路径不离开服务端。 */
export interface ChatRender {
  id: string
  threadId: string
  revision: number
  baseRevision: number
  state: 'queued' | 'rendering' | 'failed' | 'cancelled' | 'ready'
  completed: number
  frames: number
  summary: string
  sourceRef: string
  ref: string | null
  error: string | null
  updated: string
}
export interface RenderRequest {
  requestKey: string
  revision: number
  ref: string
  seconds: number
  fps: number
  confirmed: true
}
