<script setup lang="ts">
import { computed, nextTick, ref, useId } from 'vue'
import AppIcon from '@/components/base/AppIcon.vue'
import type { CreationTurn, CreationStep } from '@/utils/studio/creation-steps'

/** 每一轮保留可展开的真实处理记录。输出分片更新正文，不触发读屏器逐字播报状态。 */
const props = defineProps<{
  turn: CreationTurn
  active: boolean
  status?: string
  count?: number
  passed?: number
  rejected?: number
}>()
const emit = defineEmits<{ preview: [] }>()
const card = ref<HTMLElement>()
async function toggle() {
  expanded.value = !expanded.value
  if (!expanded.value) return
  await nextTick()
  // 只移动对话滚动区。优先把最近阶段放在视野内，避免连带滚动画布或整个页面。
  const host = card.value
  const box = host?.closest<HTMLElement>('.scroll-panel__body')
  if (!host || !box) return
  const bounds = box.getBoundingClientRect(),
    rect = host.getBoundingClientRect()
  if (rect.bottom > bounds.bottom)
    box.scrollTop += Math.max(
      0,
      Math.min(rect.top - bounds.top, rect.bottom - bounds.bottom + 8),
    )
}
const id = useId()
const expanded = ref(false),
  all = ref(false)
const steps = computed(() => props.turn.steps)
const visible = computed(() =>
  all.value ? steps.value : steps.value.slice(-4),
)
const current = computed(
  () =>
    [...steps.value].reverse().find((s) => s.state === 'working') ??
    steps.value.at(-1),
)
const tally = computed(() => {
  const ok = steps.value.filter((s) => s.state === 'done').length
  const failed = steps.value.filter((s) => s.state === 'failed').length
  return [ok ? '已完成 ' + ok + ' 步' : '', failed ? failed + ' 次未成功' : '']
    .filter(Boolean)
    .join(' · ')
})
const headline = computed(() => {
  if (!props.active) return props.status === 'error' ? '本轮未完成' : '本轮记录'
  if (props.status === 'waiting_approval') return '等待运行确认'
  if (props.status === 'waiting_input') return '等待补充信息'
  if (props.turn.replying) return '正在回复'
  if (!current.value) return '正在接收创作要求'
  if (current.value.state === 'working')
    return current.value.icon === 'sparkles'
      ? '思考中 · ' + current.value.title
      : '正在' + current.value.title
  if (current.value.state === 'failed') return current.value.title + '未成功'
  if (current.value.state === 'stopped') return current.value.title + '已停止'
  return current.value.title + '已完成'
})
function outcome(step: CreationStep) {
  if (!props.active && step.state === 'working') return '已结束'
  return {
    working: '进行中',
    done: '已完成',
    failed: '未成功',
    stopped: '已停止',
  }[step.state]
}
</script>
<template>
  <section ref="card" class="flow-card" aria-label="创作过程">
    <button
      type="button"
      class="flow-toggle"
      :aria-expanded="expanded"
      :aria-controls="id"
      :aria-label="
        [headline, tally, expanded ? '收起创作过程' : '展开创作过程']
          .filter(Boolean)
          .join('，')
      "
      @click="toggle"
    >
      <span class="symbol" :class="{ pulse: active }"
        ><AppIcon
          :name="active ? (current?.icon ?? 'sparkles') : 'history'"
          :size="18"
      /></span>
      <span class="flow-label">
        <strong role="status" aria-atomic="true">{{ headline }}</strong>
        <span v-if="tally">{{ tally }}</span>
        <span v-else-if="current?.note && !expanded" class="snippet">{{
          current.note
        }}</span>
      </span>
      <span class="disclosure"
        >{{ expanded ? '收起' : '展开'
        }}<AppIcon
          :name="expanded ? 'chevron-down' : 'chevron-right'"
          :size="15"
      /></span>
    </button>
    <div v-show="expanded" :id="id" class="events">
      <el-button
        v-if="steps.length > 4"
        text
        size="small"
        @click="all = !all"
        >{{
          all ? '只看最近 4 步' : '查看更早的 ' + (steps.length - 4) + ' 步'
        }}</el-button
      >
      <div v-if="!steps.length" class="hint">
        已发送创作要求，等待助手返回第一步。
      </div>
      <ol v-else>
        <li v-for="s in visible" :key="s.id" :class="s.state">
          <AppIcon :name="s.state === 'done' ? 'check' : s.icon" :size="15" />
          <span>{{ s.title }}</span>
          <small>{{ outcome(s) }}</small>
          <div v-if="s.note" class="hint">{{ s.note }}</div>
        </li>
      </ol>
    </div>
    <div v-if="count" class="results">
      <span
        >候选 {{ count }} 个<template v-if="passed">
          · {{ passed }} 个通过复核</template
        ><template v-if="rejected"> · {{ rejected }} 个待修复</template></span
      >
      <el-button size="small" text @click="emit('preview')"
        >查看画面<AppIcon name="arrow-right" :size="14"
      /></el-button>
    </div>
  </section>
</template>
<style scoped>
.flow-card {
  width: min(100%, 560px);
  color: var(--foreground);
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: var(--radius-card);
  font-size: var(--font-size-meta);
  align-self: flex-start;
  overflow-wrap: anywhere;
}
.flow-toggle {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  width: 100%;
  padding: var(--space-3);
  color: inherit;
  text-align: start;
  background: none;
  border: 0;
  cursor: pointer;
  border-radius: inherit;
}
.flow-toggle:hover {
  background: var(--muted);
}
.symbol {
  display: grid;
  place-items: center;
  color: var(--selection-ink);
  background: var(--selection-fill);
  border-radius: 50%;
  width: 34px;
  height: 34px;
  flex: none;
}
.flow-label {
  flex: 1;
  min-width: 0;
  display: grid;
  gap: var(--space-1);
  color: var(--muted-foreground);
}
.flow-label strong {
  font-size: var(--font-size-body);
  color: var(--foreground);
  font-weight: 600;
}
.snippet {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.disclosure {
  display: flex;
  align-items: center;
  color: var(--brand-ink);
  flex: none;
}
.results {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-1);
  padding: var(--space-2) var(--space-3);
  flex-wrap: wrap;
  border-top: 1px solid var(--border);
  color: var(--muted-foreground);
}
.events {
  margin: 0 var(--space-3);
  padding-block: var(--space-2);
  border-top: 1px solid var(--border);
}
ol {
  margin: 0;
  padding: 0;
  list-style: none;
}
li {
  display: grid;
  grid-template-columns: 18px minmax(0, 1fr) auto;
  align-items: center;
  column-gap: var(--space-2);
  padding: var(--space-2) var(--space-1);
}
li small {
  font: inherit;
  color: var(--muted-foreground);
}
.done .app-icon {
  color: var(--success);
}
.failed small,
.failed .app-icon {
  color: var(--warning);
}
.working small,
.working .app-icon {
  color: var(--brand-ink);
}
.hint {
  grid-column: 2/-1;
  color: var(--muted-foreground);
  white-space: pre-wrap;
  margin-top: var(--space-1);
  line-height: 1.6;
}
@media (prefers-reduced-motion: no-preference) {
  .pulse .app-icon {
    animation: live 1.7s ease-in-out infinite alternate;
  }
}
@keyframes live {
  to {
    opacity: 0.55;
    transform: scale(0.88);
  }
}
</style>
