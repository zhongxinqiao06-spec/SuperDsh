import { computed, onMounted, onScopeDispose, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { conversationApi } from '@/api/workbench/conversation-api'
import { chatApi } from '@/api/studio/chat-api'
import { useAuthStore } from '@/store/modules/auth-store'
import { useCreationSettings } from '@/composables/products/use-creation-settings'
import type {
  Candidate,
  ChatDetail,
  ChatRender,
  RenderRequest,
  ChatSummary,
  Delivery,
} from '@/types/studio/chat'
import type {
  SessionSnapshot,
  UploadedAttachment,
} from '@/types/workbench/models'
import { mergeSessionSnapshot, messageText } from '@/utils/workbench/timeline'
import { useCreationStream } from './use-creation-stream'
import { createUuid } from '@/utils/uuid'
import type { ChatPreview } from '@/types/studio/chat'
import { chatFormat, downloadStudioHtml } from '@/utils/studio/chat-media'

const promptMark = '\n\n【画面操作】'
function readFile(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1] ?? '')
    reader.onerror = () => reject(new Error('参考图读取失败，请重新选择'))
    reader.readAsDataURL(file)
  })
}

/** 一个工作区只跟随一个原生会话。进入页面不启动执行端，不自动提交用户操作。 */
export function useStudioChat(initial: string, workId: string) {
  const auth = useAuthStore(),
    router = useRouter(),
    generation = auth.generation
  const controller = new AbortController(),
    { signal } = controller
  const sid = ref(initial),
    detail = ref<ChatDetail>(),
    snapshot = ref<SessionSnapshot | null>(null)
  const recent = ref<ChatSummary[]>([]),
    writable = ref(false),
    unavailable = ref(''),
    loading = ref(true)
  const text = ref(''),
    file = ref<File>(),
    error = ref(''),
    progress = ref(''),
    title = ref('')
  const selection = ref(''),
    history = ref(''),
    local = ref(false),
    newKey = createUuid()
  const pending = computed(() => detail.value?.pending)
  const renders = ref<ChatRender[]>([])
  const rendering = computed(() =>
    renders.value.some((r) => ['queued', 'rendering'].includes(r.state)),
  )
  let renderTimer: number | undefined,
    renderSeq = 0
  const candidates = computed(() => detail.value?.candidates ?? [])
  const selected = computed(
    () =>
      pending.value?.candidate ??
      candidates.value.find((c) => c.ref === selection.value),
  )
  const version = computed(() =>
    detail.value?.versions.find((row) => row.id === history.value),
  )
  const shown = computed(() => version.value?.candidate ?? selected.value)
  function mediaPath(role: ChatPreview) {
    return version.value?.workId
      ? chatApi.file(version.value.workId, version.value.id, role)
      : selected.value
        ? chatApi.preview(sid.value, selected.value, role)
        : ''
  }
  const path = computed(() => mediaPath('cover'))
  const running = computed(() =>
    ['running', 'starting', 'waiting_input', 'waiting_approval'].includes(
      snapshot.value?.session.status ?? '',
    ),
  )
  const busy = computed(() => Boolean(progress.value) || loading.value)
  const locked = computed(
    () =>
      busy.value ||
      running.value ||
      Boolean(pending.value) ||
      !writable.value ||
      Boolean(unavailable.value),
  )
  const messages = computed(() =>
    (snapshot.value?.timeline.items ?? [])
      .filter(
        (row) =>
          row.type === 'message' &&
          (row.role === 'user' || row.role === 'assistant'),
      )
      .map((row) => ({
        id: row.id,
        user: row.role === 'user',
        body: (messageText(row).split(promptMark)[0] ?? '')
          .replace(
            /(?:image_|draft_|video_|interaction_)[0-9a-f]{64}/g,
            '所选作品',
          )
          .replace(/(?:file:)?file_[0-9a-f]{32}/g, '参考图')
          .trim(),
      }))
      .filter((row) => row.body),
  )
  let seq = 0,
    detailSeq = 0
  let receipt = { signature: '', key: '' },
    proposal = { signature: '', key: '' }
  let upload: { file: File; attachment: UploadedAttachment } | undefined
  const active = () => !signal.aborted && generation === auth.generation
  const live = useCreationStream(
    sid,
    snapshot,
    detail,
    running,
    active,
    reconcile,
    refreshDetail,
  )
  const flows = computed(
    () =>
      new Map(
        live.turns.value
          .filter(
            (t) => t.steps.length || (running.value && t === live.latest.value),
          )
          .map((t) => [t.id, t]),
      ),
  )
  const report = (e: unknown) => {
    if (active())
      error.value = e instanceof Error ? e.message : '操作失败，请重试'
  }
  function choose(c: Candidate) {
    if (pending.value || busy.value || running.value) return
    history.value = ''
    selection.value = c.ref
  }
  function apply(d: ChatDetail) {
    const last = d.candidates?.at(-1)
    // 新的对话候选可自动聚焦，后台完成时保留正在查看的版本和输入。
    const newDraft = d.candidates?.filter((c) => !c.renderId).at(-1)
    const arrived =
      newDraft &&
      newDraft.ref !== candidates.value.filter((c) => !c.renderId).at(-1)?.ref
    detail.value = d
    if (d.renders) track(d.renders)
    if (!title.value) title.value = d.title
    if (
      d.pending ||
      (arrived && selection.value) ||
      (!selected.value && !version.value)
    ) {
      selection.value =
        d.pending?.candidate.ref ??
        (selection.value && arrived ? newDraft?.ref : last?.ref) ??
        ''
      history.value = ''
      local.value = false
    }
    if (!selected.value && d.versions.length) history.value = d.versions[0]!.id
  }
  function track(items: ChatRender[]) {
    renders.value = items
    const epoch = ++renderSeq
    window.clearTimeout(renderTimer)
    if (!rendering.value || !active()) return
    renderTimer = window.setTimeout(async () => {
      if (document.hidden || busy.value) {
        track(renders.value)
        return
      }
      try {
        const status = await chatApi.renders(sid.value, signal)
        if (!active() || epoch !== renderSeq) return
        const finished = status.items.some(
          (r) =>
            r.state === 'ready' &&
            !renders.value.some(
              (old) => old.id === r.id && old.state === 'ready',
            ),
        )
        if (finished) {
          await refreshDetail()
          if (active() && epoch === renderSeq) track(status.items)
        } else track(status.items)
      } catch (e) {
        if (active() && epoch === renderSeq) {
          report(e)
          track(renders.value)
        }
      }
    }, 2500)
  }
  async function startRender(body: RenderRequest) {
    const job = await chatApi.render(sid.value, body, signal)
    if (!active()) return
    track([job, ...renders.value.filter((r) => r.id !== job.id)])
    if (job.state === 'ready') await sync()
  }
  async function refreshDetail() {
    const request = ++detailSeq
    try {
      const d = await chatApi.detail(sid.value, signal)
      if (active() && request === detailSeq) apply(d)
    } catch (e) {
      if (active() && request === detailSeq) report(e)
    }
  }
  async function reconcile() {
    if (!sid.value || !active() || !writable.value) return
    const current = ++seq
    const request = ++detailSeq
    const [s, d] = await Promise.all([
      conversationApi.snapshot(sid.value, signal),
      chatApi.detail(sid.value, signal),
    ])
    if (current !== seq || !active()) return
    snapshot.value = mergeSessionSnapshot(snapshot.value, s)
    if (request === detailSeq) apply(d)
    if (snapshot.value.session.status === 'error')
      error.value = '本轮创作未完成。已有候选已保留，可继续描述修改要求。'
  }
  async function sync() {
    try {
      await reconcile()
      live.connect()
    } catch (e) {
      report(e)
    }
  }
  async function readRecent() {
    try {
      const result = await chatApi.recent(signal)
      if (active()) recent.value = result.items
    } catch (e) {
      report(e)
    }
  }
  let accessSeq = 0
  // 仅空白创作页跟随新默认。已有会话继续使用历史绑定，草稿、附件和作品均不重建。
  async function checkAccess() {
    if (!active() || sid.value || workId || progress.value) return
    const request = ++accessSeq
    const current = () =>
      request === accessSeq && active() && !sid.value && !progress.value
    try {
      const caps = await chatApi.capabilities(signal)
      if (!current()) return
      if (!caps.enabled || !caps.delivery) {
        unavailable.value = '当前账号暂时无法开始对话创作，请稍后重新同步。'
        return
      }
      unavailable.value = ''
      if (!writable.value || loading.value) {
        writable.value = true
        await readRecent()
      }
    } catch {
      if (current())
        unavailable.value = '暂时无法核对创作权限，请稍后重新同步。'
    }
  }
  useCreationSettings(initial || workId ? undefined : () => void checkAccess())
  async function init() {
    loading.value = true
    error.value = ''
    try {
      if (!workId && !sid.value) {
        await checkAccess()
        return
      }
      if (workId) {
        const work = await chatApi.work(workId, signal)
        if (!active()) return
        sid.value = work.threadId
        apply(work)
        if (work.lifecycle === 'archived' || !auth.can('studio.projects.write'))
          return
      }
      if (!auth.can('studio.projects.write') || !auth.can('files.write'))
        throw new Error('当前账号没有创作或保存权限。')
      writable.value = true
      if (sid.value) {
        await sync()
        if (
          workId &&
          !pending.value &&
          !running.value &&
          detail.value?.versions.length
        )
          history.value = detail.value.versions[0]!.id
      }
      if (active()) await readRecent()
    } catch (e) {
      report(e)
    } finally {
      loading.value = false
    }
  }
  async function run(label: string, fn: () => Promise<void>) {
    if (busy.value || !active()) return
    detailSeq++
    progress.value = label
    error.value = ''
    try {
      await fn()
    } catch (e) {
      report(e)
    } finally {
      progress.value = ''
    }
  }
  function attach(f: File) {
    if (
      !['image/png', 'image/webp', 'image/jpeg'].includes(f.type) ||
      !f.size ||
      f.size > 16 * 1024 * 1024
    ) {
      error.value = '请选择 16 MB 以内的 PNG、JPEG 或 WebP 图片'
      return
    }
    file.value = f
    error.value = ''
  }
  async function prepare() {
    const start = Date.now()
    for (let i = 0; Date.now() - start < 90000; i++) {
      signal.throwIfAborted()
      const { agent } = await chatApi.runtime(sid.value, i === 0, signal)
      if (agent.status === 'running') return
      if (agent.status === 'error')
        throw new Error('创作服务暂时不可用，请稍后重试')
      await new Promise((resolve) => window.setTimeout(resolve, 1000))
    }
    throw new Error('服务准备超时。输入已保留，请重试。')
  }
  async function send() {
    if (locked.value || !text.value.trim()) return
    const subject = shown.value
    const parent =
      candidates.value.find((c) => c.ref === subject?.parentRef) ??
      detail.value?.versions.find((v) => v.candidate.ref === subject?.parentRef)
        ?.candidate
    const hint = subject
      ? '以选定候选 ' +
        subject.ref +
        ' 摘要 ' +
        subject.sha256 +
        (subject.parentRef ? '，原场景或父稿 ' + subject.parentRef : '') +
        (parent ? '，父稿摘要 ' + parent.sha256 : '') +
        (subject.movieRef ? '，关联短片 ' + subject.movieRef : '') +
        ' 为准。' +
        (local.value
          ? '只修改指定部分。平面稿用 repair，场景用 scene patch，视频和漫游从原场景派生新版本，复核后保留前稿。'
          : '按要求继续创作，保留旧稿。')
      : '请按需求调用对应工具，实际制作可预览的候选并复核。'
    const instruction = text.value.trim() + promptMark + hint
    await run('正在准备创作服务', async () => {
      if (!sid.value)
        sid.value = (await chatApi.create(newKey, signal)).sessionId
      await prepare()
      const attachments: UploadedAttachment[] = []
      if (file.value) {
        const input = file.value
        progress.value = '正在上传参考图'
        if (upload?.file !== input)
          upload = {
            file: input,
            attachment: (
              await chatApi.attach(
                sid.value,
                input,
                await readFile(input),
                signal,
              )
            ).attachment,
          }
        const { fileId, name, size, mediaType, sha256 } = upload.attachment
        attachments.push({ fileId, name, size, mediaType, sha256 })
      }
      // DSH 的附件投影可能只有文件名和摘要。明确传递本轮上传回执，工具仍需核对会话绑定。
      const source = attachments[0]
      const prompt =
        instruction +
        (source
          ? '本轮参考图请先调用 studio_chat_media，attachmentId=' +
            source.fileId +
            '。读图不成功时停止并提示，不能猜测。'
          : '') +
        '仅试稿，由用户在页面确认保存。'
      const signature = JSON.stringify([prompt, attachments])
      if (signature !== receipt.signature)
        receipt = { signature, key: createUuid() }
      progress.value = '正在发送'
      if (!active()) return
      await conversationApi.send(sid.value, {
        text: prompt,
        clientMessageId: receipt.key,
        attachments,
      })
      if (!active()) return
      text.value = ''
      file.value = undefined
      upload = undefined
      receipt = { signature: '', key: '' }
      local.value = false
      if (!initial && !workId) {
        await router.replace('/entertainment/chat/drafts/' + sid.value)
        if (!active()) return
      }
      await sync()
    })
  }
  async function stop() {
    await run('正在停止', async () => {
      await conversationApi.interrupt(sid.value)
      await sync()
    })
  }
  async function finish(result: Delivery) {
    if (!active()) return
    if (result.state === 'committed' && result.workId) {
      await router.replace({
        path: '/entertainment/works',
        query: { focus: result.workId },
      })
      return
    }
    if (detail.value)
      detail.value.pending = result.state === 'cancelled' ? null : result
    history.value = ''
    proposal = { signature: '', key: '' }
  }
  async function save() {
    if (!selected.value || !detail.value || running.value || !writable.value)
      return
    const order = pending.value
    const body = {
      title: order?.title ?? title.value.trim(),
      revision: order?.revision ?? detail.value.revision,
      ref: selected.value.ref,
    }
    if (!body.title) return
    const signature = JSON.stringify(body)
    if (signature !== proposal.signature)
      proposal = { signature, key: createUuid() }
    await run('正在复核成品和源稿', async () => {
      try {
        await finish(
          await chatApi.prepare(
            sid.value,
            { ...body, requestKey: order?.requestKey ?? proposal.key },
            signal,
          ),
        )
      } catch (e) {
        await sync()
        throw e
      }
    })
  }
  async function confirm(ok: boolean) {
    const order = pending.value
    if (!order) return
    await run(ok ? '正在保存作品' : '正在取消', async () => {
      try {
        await finish(await chatApi.resolve(order, ok, signal))
      } catch (e) {
        await sync()
        const committed = detail.value?.versions.find((v) => v.id === order.id)
        if (committed) {
          await finish(committed)
          return
        }
        throw e
      }
    })
  }
  async function download(
    role: 'image' | 'source' | 'viewer' | 'cover' | 'video',
  ) {
    const v = version.value
    if (!v?.workId) return
    const format = chatFormat(v.candidate.kind)
    const url = chatApi.file(
      v.workId,
      v.id,
      role === 'image' ? format.role : role,
    )
    await run('正在读取文件', async () => {
      const blob = await chatApi.blob(url, signal)
      if (!active()) return
      if (role === 'viewer') {
        if (blob.type.split(';')[0] !== 'text/plain')
          throw new Error('漫游文件格式与作品不符')
        const page = await blob.text()
        if (active())
          downloadStudioHtml(page, v.title + '-v' + v.version + '-三维漫游')
        return
      }
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      a.download =
        v.title +
        '-v' +
        v.version +
        (role === 'image'
          ? format.extension
          : { video: '.mp4', cover: '.png', source: '.json' }[role])
      a.click()
      window.setTimeout(() => URL.revokeObjectURL(a.href), 10000)
    })
  }
  onMounted(init)
  onScopeDispose(() => {
    controller.abort()
    window.clearTimeout(renderTimer)
  })
  return reactive({
    init,
    sync,
    renders,
    rendering,
    startRender,
    sid,
    detail,
    snapshot,
    flows,
    latest: live.latest,
    connection: live.connection,
    reconnect: live.reconnect,
    recent,
    writable,
    loading,
    text,
    file,
    error: computed(() => unavailable.value || error.value),
    progress,
    title,
    history,
    local,
    pending,
    candidates,
    selected,
    shown,
    path,
    mediaPath,
    version,
    running,
    busy,
    locked,
    messages,
    choose,
    attach,
    send,
    stop,
    save,
    confirm,
    download,
  })
}
