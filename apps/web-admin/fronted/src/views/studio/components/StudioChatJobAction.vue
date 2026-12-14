<script setup lang="ts">
import { computed, ref } from 'vue'
import { ElMessageBox, ElMessage } from 'element-plus'
import { productionApi } from '@/api/studio/production-api'
import { useAuthStore } from '@/store/modules/auth-store'
import { createUuid } from '@/utils/uuid'
import type { Job } from '@/types/studio/studio'

/** 只操作本地工作进程，共用制作任务的权限和请求号。 */
const props = defineProps<{ job: Pick<Job, 'id' | 'state' | 'revision'> }>()
const emit = defineEmits<{ updated: [] }>()
const auth = useAuthStore()
const busy = ref(false)
const action = computed(() =>
  props.job.state === 'failed'
    ? 'resume'
    : ['queued', 'rendering'].includes(props.job.state)
      ? 'cancel'
      : null,
)
async function decide() {
  const op = action.value,
    job = props.job
  if (!op || busy.value) return
  busy.value = true
  try {
    const cancel = op === 'cancel'
    const ok = await ElMessageBox.confirm(
      cancel
        ? '将停止本次后台制作，保留原始候选和已保存作品。'
        : '继续原任务，复用已完成帧。源稿和机位保持不变。',
      cancel ? '取消后台制作' : '继续制作',
      {
        confirmButtonText: cancel ? '确认取消' : '继续制作',
        cancelButtonText: '返回',
        closeOnClickModal: false,
      },
    ).then(
      () => true,
      () => false,
    )
    if (!ok) return
    await productionApi.decide(job, op, createUuid())
  } catch (e) {
    ElMessage.error(e instanceof Error ? e.message : '操作失败，请刷新任务')
  } finally {
    busy.value = false
    emit('updated')
  }
}
</script>
<template>
  <el-button
    v-if="action && auth.can('studio.projects.write')"
    link
    :disabled="busy"
    @click="decide"
    >{{ action === 'cancel' ? '取消制作' : '继续制作' }}</el-button
  >
</template>
