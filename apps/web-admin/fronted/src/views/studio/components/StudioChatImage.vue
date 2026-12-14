<script setup lang="ts">
import { ref, watch } from 'vue'
import { chatApi } from '@/api/studio/chat-api'

/** 图片地址仅在本组件和当前账号的生命周期内有效。 */
const props = defineProps<{ path: string; label: string }>()
const url = ref(''),
  failed = ref(false),
  attempt = ref(0)
watch(
  [() => props.path, attempt],
  async ([path], _, clean) => {
    const controller = new AbortController()
    url.value = ''
    failed.value = false
    let objectUrl = ''
    clean(() => {
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    })
    try {
      const blob = await chatApi.blob(path, controller.signal)
      if (controller.signal.aborted) return
      if (blob.type !== 'image/png') throw new Error()
      objectUrl = URL.createObjectURL(blob)
      url.value = objectUrl
    } catch {
      if (!controller.signal.aborted) failed.value = true
    }
  },
  { immediate: true },
)
</script>
<template>
  <span v-if="failed" class="image-status" @click.stop.prevent="attempt++"
    >预览不可用，点击重试</span
  >
  <img
    v-else-if="url"
    class="chat-img"
    :src="url"
    :alt="label"
    @error="failed = true"
  />
  <span v-else class="image-status" role="status">加载中…</span>
</template>
<style scoped>
.chat-img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
  min-height: 0;
}
.image-status {
  display: grid;
  place-items: center;
  height: 100%;
  font-size: var(--font-size-meta);
  color: var(--muted-foreground);
}
</style>
