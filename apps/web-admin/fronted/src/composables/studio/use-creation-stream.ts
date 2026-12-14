import { computed, onScopeDispose, watch, type Ref } from 'vue'
import { useSessionStream } from '@/composables/workbench/use-session-stream'
import type { SessionSnapshot } from '@/types/workbench/models'
import { creationTool, creationTurns } from '@/utils/studio/creation-steps'
import type { ChatDetail } from '@/types/studio/chat'

/** 只订阅已获得快照的当前创作会话，断线时限频对账，正常流式阶段不轮询。 */
export function useCreationStream(
  sid: Ref<string>,
  snapshot: Ref<SessionSnapshot | null>,
  detail: Ref<ChatDetail | undefined>,
  running: Ref<boolean>,
  active: () => boolean,
  reconcile: () => Promise<void>,
  refreshDetail: () => Promise<void>,
) {
  const stream = useSessionStream(sid, snapshot, reconcile)
  const stages = computed(() => detail.value?.toolStages ?? {})
  const items = computed(() => snapshot.value?.timeline.items ?? [])
  const turns = computed(() => creationTurns(items.value, stages.value))
  const latest = computed(() => turns.value.at(-1)!)
  let fallback: number | undefined, update: number | undefined
  function stopFallback() {
    window.clearTimeout(fallback)
    fallback = undefined
  }
  function scheduleFallback() {
    if (
      fallback !== undefined ||
      !running.value ||
      !active() ||
      stream.status.value === 'connected'
    )
      return
    fallback = window.setTimeout(async () => {
      try {
        if (
          active() &&
          running.value &&
          !document.hidden &&
          stream.status.value !== 'connected'
        )
          await reconcile()
      } catch {
        // 重连由共享订阅负责。失败不丢弃已有画面，下一轮再对账。
      } finally {
        fallback = undefined
        scheduleFallback()
      }
    }, 12000)
  }
  watch([stream.status, running], ([status, busy]) => {
    if (status === 'connected' || !busy) stopFallback()
    else scheduleFallback()
  })
  function connect() {
    if (active() && snapshot.value && stream.status.value === 'offline')
      void stream.connect()
  }
  // 只在候选或审图结果落定时刷新受保护的作品摘要，忽略逐字推送、重复修订和测量动作。
  const receipts = computed(() =>
    items.value.flatMap((item) => {
      if (
        item.type !== 'tool' ||
        !['done', 'completed', 'succeeded'].includes(String(item.status))
      )
        return []
      const { name, data } = creationTool(item, stages.value)
      return !data.isError &&
        (!name ||
          [
            'draw',
            'repair',
            'scene',
            'interaction',
            'review',
            'video',
          ].includes(name))
        ? [item.id]
        : []
    }),
  )
  watch([receipts, snapshot], ([ids, value], [before, prior]) => {
    // 整份快照同步已经同时取过作品列表，此处只响应增量，避免双取。
    if (
      !active() ||
      !value ||
      value !== prior ||
      !ids.some((id) => !before.includes(id))
    )
      return
    window.clearTimeout(update)
    update = window.setTimeout(() => {
      if (active()) void refreshDetail()
    }, 300)
  })
  function reconnect() {
    if (!active() || !snapshot.value) return
    stream.disconnect()
    void stream.connect()
  }
  onScopeDispose(() => {
    stopFallback()
    window.clearTimeout(update)
  })
  return { connect, reconnect, connection: stream.status, turns, latest }
}
