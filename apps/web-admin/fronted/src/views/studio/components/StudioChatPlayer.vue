<script setup lang="ts">
import { onMounted, onScopeDispose, ref, watch } from 'vue'
import AppIcon from '@/components/base/AppIcon.vue'
import { downloadStudioHtml } from '@/utils/studio/chat-media'
import { chatApi } from '@/api/studio/chat-api'
import type { ChatPreview } from '@/types/studio/chat'

/** 登录令牌和文件地址不传给交互页面。模板在独立、不继承同源权限的内嵌上下文中运行。 */
const props = defineProps<{
  path: string
  mode: ChatPreview
  label: string
  filename?: string
}>()
const shell = ref<HTMLElement>(),
  expanded = ref(false),
  fallback = ref(false),
  notice = ref('')
function changed() {
  expanded.value = document.fullscreenElement === shell.value || fallback.value
}
function collapse() {
  const host = shell.value
  if (!host) return
  if (fallback.value) {
    if (host.hasAttribute('popover')) {
      host.hidePopover()
      host.removeAttribute('popover')
    }
    fallback.value = false
    changed()
  } else if (document.fullscreenElement === host)
    void document.exitFullscreen().catch(changed)
}
function escape(event: KeyboardEvent) {
  if (fallback.value && event.key === 'Escape') collapse()
}
/** 全屏始终保留原 iframe。设备拒绝原生全屏时，用页面顶层展开，不重载视角。 */
async function toggle() {
  const host = shell.value
  if (!host) return
  if (expanded.value) return collapse()
  notice.value = ''
  if (document.fullscreenEnabled && host.requestFullscreen) {
    try {
      await host.requestFullscreen()
      changed()
      return
    } catch {
      /* 内置浏览器可能禁用系统全屏 */
    }
  }
  if (!host.isConnected) return
  if (typeof host.showPopover === 'function') {
    host.setAttribute('popover', 'manual')
    try {
      host.showPopover()
    } catch {
      host.removeAttribute('popover')
    }
  }
  fallback.value = true
  changed()
}
function save() {
  if (!page.value) return
  try {
    downloadStudioHtml(
      page.value,
      (props.filename || '创作') + '-' + props.label,
    )
    notice.value = '已请求下载，可离线打开'
  } catch {
    notice.value = '下载未启动，请重试'
  }
}
onMounted(() => {
  document.addEventListener('fullscreenchange', changed)
  document.addEventListener('keydown', escape)
})
onScopeDispose(() => {
  document.removeEventListener('fullscreenchange', changed)
  document.removeEventListener('keydown', escape)
  collapse()
})
const src = ref(''),
  page = ref(''),
  error = ref(''),
  attempt = ref(0)
watch(
  [() => props.path, attempt],
  async ([path], _, cleanup) => {
    const abort = new AbortController()
    collapse()
    src.value = page.value = error.value = notice.value = ''
    let blobUrl = ''
    cleanup(() => {
      abort.abort()
      if (blobUrl) URL.revokeObjectURL(blobUrl)
    })
    try {
      const blob = await chatApi.blob(path, abort.signal)
      if (abort.signal.aborted) return
      if (props.mode === 'video' && blob.type === 'video/mp4') {
        blobUrl = URL.createObjectURL(blob)
        src.value = blobUrl
      } else if (
        props.mode !== 'video' &&
        blob.type.split(';')[0] === 'text/plain'
      ) {
        const html = await blob.text()
        if (!abort.signal.aborted) page.value = html
      } else throw new Error('预览格式与作品不符')
    } catch (e) {
      if (!abort.signal.aborted)
        error.value = e instanceof Error ? e.message : '媒体暂时不可用'
    }
  },
  { immediate: true },
)
</script>
<template>
  <div ref="shell" class="player-shell" :class="{ expanded, fallback }">
    <div v-if="page" class="player-tools">
      <span class="status" role="status">{{
        notice || (fallback ? '窗口模式' : label)
      }}</span>
      <el-button size="small" text @click="save"
        ><AppIcon name="download" :size="15" />下载 HTML</el-button
      >
      <el-button size="small" :aria-pressed="expanded" @click="toggle">{{
        expanded ? '退出全屏' : '全屏查看'
      }}</el-button>
    </div>
    <div class="media-player">
      <div v-if="error" role="alert">
        {{ error }} <el-button @click="attempt++">重试</el-button>
      </div>
      <video
        v-else-if="src"
        :aria-label="label"
        :src="src"
        playsinline
        controls
        preload="auto"
        @error="error = '当前浏览器无法播放这部影片'"
      />
      <iframe
        v-else-if="page"
        :title="label"
        sandbox="allow-scripts"
        referrerpolicy="no-referrer"
        :srcdoc="page"
      />
      <span v-else role="status">正在加载{{ label }}…</span>
    </div>
  </div>
</template>
<style scoped>
.player-shell {
  min-width: 0;
  min-height: 0;
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
  background: var(--card);
  color: var(--foreground);
}
.player-shell.expanded {
  position: fixed;
  inset: 0;
  margin: 0;
  max-width: none;
  max-height: none;
  height: 100dvh;
  border: 0;
  padding: var(--space-2);
  z-index: var(--el-index-top, 1000);
}
.player-shell::backdrop {
  background: var(--canvas);
}
.player-tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.status {
  margin-right: auto;
  color: var(--muted-foreground);
  font-size: var(--font-size-meta);
}
.player-tools :deep(.el-button + .el-button) {
  margin-left: 0;
}
.media-player {
  flex: 1;
  min-height: 0;
  width: 100%;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
  display: grid;
  place-items: center;
  grid-template-rows: minmax(0, 1fr);
  background: var(--muted);
  border-radius: var(--radius-control);
  overflow: hidden;
}
.media-player video,
.media-player iframe {
  width: 100%;
  height: 100%;
  display: block;
  border: 0;
  object-fit: contain;
}
</style>
