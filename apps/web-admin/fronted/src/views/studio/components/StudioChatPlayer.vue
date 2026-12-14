<script setup lang="ts">
import { ref, watch } from 'vue'
import { chatApi } from '@/api/studio/chat-api'
import type { ChatPreview } from '@/types/studio/chat'

/** 登录令牌和文件地址不传给交互页面。模板在独立、不继承同源权限的内嵌上下文中运行。 */
const props = defineProps<{ path: string; mode: ChatPreview; label: string }>()
const src = ref(''),
  page = ref(''),
  error = ref(''),
  attempt = ref(0)
watch(
  [() => props.path, attempt],
  async ([path], _, cleanup) => {
    const abort = new AbortController()
    src.value = page.value = error.value = ''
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
</template>
<style scoped>
.media-player {
  height: 100%;
  width: 100%;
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
