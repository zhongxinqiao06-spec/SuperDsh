<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import ManagementDialog from '@/components/overlay/ManagementDialog.vue'
import { createUuid } from '@/utils/uuid'
import type { Candidate, ChatRender, RenderRequest } from '@/types/studio/chat'
import StudioChatJobAction from './StudioChatJobAction.vue'

/** 制作参数只影响时长、帧率。实际画幅和机位由后台从选中的工程读取。 */
const props = defineProps<{
  source: Candidate
  revision: number
  job?: ChatRender
  locked: boolean
  submit: (body: RenderRequest) => Promise<void>
}>()
const emit = defineEmits<{ refresh: []; select: [ref: string] }>()
const open = ref(false),
  busy = ref(false),
  seconds = ref(6),
  fps = ref(12),
  error = ref('')
const tour = computed(() => props.source.kind === 'interaction')
const eligible = computed(
  () =>
    props.source.checked === true &&
    ['scene', 'video', 'interaction'].includes(props.source.kind ?? '') &&
    (!tour.value || (props.source.views ?? 0) >= 3),
)
const active = computed(() =>
  ['queued', 'rendering'].includes(props.job?.state ?? ''),
)
const limit = computed(() =>
  Math.min(
    240,
    Math.floor(64000000 / (props.source.width * props.source.height)),
  ),
)
const frames = computed(() => seconds.value * fps.value)
const issue = computed(() => {
  if (
    !Number.isInteger(frames.value) ||
    frames.value < 4 ||
    frames.value > limit.value
  )
    return '当前画幅最多支持 ' + limit.value + ' 帧，请调整时长或帧率。'
  if (tour.value && frames.value <= (props.source.views ?? 0))
    return '帧数须多于机位数。'
  return ''
})
let request = { key: '', signature: '' }
function show() {
  error.value = ''
  seconds.value = Math.max(2, Math.min(6, Math.floor(limit.value / 12)))
  fps.value = Math.min(12, Math.floor(limit.value / seconds.value))
  open.value = true
}
watch(
  () => [props.source.ref, props.revision],
  (a, b) => {
    if (a[0] !== b[0] || a[1] !== b[1]) open.value = false
  },
)
async function start() {
  if (
    busy.value ||
    props.locked ||
    active.value ||
    !eligible.value ||
    issue.value
  )
    return
  busy.value = true
  const plan = {
    ref: props.source.ref,
    revision: props.revision,
    seconds: seconds.value,
    fps: fps.value,
  }
  const signature = JSON.stringify(plan)
  if (request.signature !== signature)
    request = { signature, key: createUuid() }
  try {
    await props.submit({ ...plan, requestKey: request.key, confirmed: true })
    request = { key: '', signature: '' }
    open.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : '未能提交，请重试'
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <div
    v-if="eligible || job"
    class="toolbar render-controls"
    aria-label="后台制作"
  >
    <el-button
      v-if="eligible && !active"
      size="small"
      :disabled="locked"
      @click="show"
      >后台制作</el-button
    >
    <template v-if="job">
      <span class="status" role="status">
        <template v-if="active"
          >{{
            job.state === 'queued'
              ? '排队中'
              : job.completed === job.frames
                ? '编码与复核中'
                : '制作中'
          }}
          · {{ job.completed }} / {{ job.frames }} 帧</template
        >
        <template v-else-if="job.state === 'failed'">{{
          job.error || '制作中断'
        }}</template>
        <template v-else-if="job.state === 'cancelled'">已取消制作</template>
        <template v-else>{{ job.summary }} · 已完成</template>
      </span>
      <progress
        v-if="active"
        :value="job.completed"
        :max="job.frames"
        aria-label="已完成帧数"
      />
      <StudioChatJobAction :job="job" @updated="emit('refresh')" />
      <el-button
        v-if="job.ref && job.ref !== source.ref"
        link
        :disabled="locked"
        @click="emit('select', job.ref)"
        >查看结果</el-button
      >
    </template>
    <ManagementDialog
      v-model="open"
      title="后台制作"
      submit-text="开始制作"
      :busy="busy"
      :error="error"
      :submit-disabled="Boolean(issue) || locked || active"
      @submit="start"
    >
      <div class="stack">
        <strong
          >{{ tour ? '多机位巡游与离线漫游' : '制作短片' }} ·
          {{ source.width }} × {{ source.height }}</strong
        >
        <p>
          {{
            tour
              ? '按原有 ' +
                source.views +
                ' 个机位巡游并回到起点。短片、漫游和封面共用同一份工程。'
              : source.kind === 'scene'
                ? '沿当前机位的视线平滑推进，保留场景动作。'
                : '沿用原来的动作与运镜，按新时长重新计算关键帧。'
          }}
        </p>
        <div class="toolbar">
          <label
            >时长（秒）
            <el-input-number
              v-model="seconds"
              :min="2"
              :max="12"
              :precision="0"
              aria-label="时长（秒）"
          /></label>
          <label
            >每秒帧数
            <el-input-number
              v-model="fps"
              :min="2"
              :max="30"
              :precision="0"
              aria-label="每秒帧数"
          /></label>
        </div>
        <p v-if="issue" role="alert">{{ issue }}</p>
        <p v-else>
          共
          {{ frames }}
          帧。关页后仍会制作，可在「制作任务」查看进度。完成后先加入候选，确认保存后才会进入「我的作品」。
        </p>
      </div>
    </ManagementDialog>
  </div>
</template>
<style scoped>
.render-controls progress {
  width: clamp(72px, 18%, 160px);
  height: 6px;
  accent-color: var(--primary);
}
.render-controls .status {
  overflow-wrap: anywhere;
}
</style>
