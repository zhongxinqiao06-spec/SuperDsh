import type { TimelineItem } from '@/types/workbench/models'
import { messageText, objectValue } from '@/utils/workbench/timeline'

const stages = new Map(
  Object.entries({
    draft: '设计构图',
    media: '读取参考图',
    draw: '绘制画面',
    inspect: '检查画面细节',
    scene: '构建三维场景',
    review: '复核候选与源稿',
    repair: '局部返修',
    video: '生成视频',
    interaction: '制作交互漫游',
    humanmake: '设计人物造型',
  }),
)
const inspections = new Map(
  Object.entries({
    measure: '测量画面比例',
    evidence: '核对画面证据',
    frame: '抽取关键帧',
    locate: '定位画面元素',
    view: '检查不同视角',
  }),
)

export type StepState = 'working' | 'done' | 'failed' | 'stopped'
export interface CreationStep {
  id: string
  title: string
  state: StepState
  note: string
  icon: string
}
export interface CreationTurn {
  id: string
  steps: CreationStep[]
  replying: boolean
}

/** 运行时标识不跨会话复用，未知工具仅展示通用动作。 */
export function creationTool(
  item: TimelineItem,
  stagesByName: Record<string, string>,
) {
  const data = objectValue(item.content)
  const key = typeof data.toolName === 'string' ? data.toolName : ''
  const name = Object.hasOwn(stagesByName, key) ? (stagesByName[key] ?? '') : ''
  return { name, data, action: objectValue(data.input).action }
}

function stateOf(item: TimelineItem, failed: boolean): StepState {
  if (failed || item.status === 'failed' || item.status === 'error')
    return 'failed'
  if (['done', 'completed', 'succeeded'].includes(String(item.status)))
    return 'done'
  if (['aborted', 'cancelled', 'interrupted'].includes(String(item.status)))
    return 'stopped'
  return 'working'
}

// 部分适配器在同一条助手消息中先发思考块，再补充正文。只用块类型和公开摘要。
function reasoningEntry(item: TimelineItem, data: Record<string, unknown>) {
  const tagged = (block: Record<string, unknown>) =>
    ['reasoning', 'thinking', 'thought'].some(
      (key) => block.kind === key || block.type === key,
    )
  if (tagged(item) || tagged(data)) return data
  if (item.type !== 'message' || item.role !== 'assistant') return
  const parts = Array.isArray(data.parts) ? data.parts : data.blocks
  if (Array.isArray(parts)) return parts.map(objectValue).find(tagged)
}

function step(
  item: TimelineItem,
  names: Record<string, string>,
  previous?: CreationStep,
): CreationStep | undefined {
  const { name, data, action } = creationTool(item, names)
  if (item.type === 'tool') {
    let title = stages.get(name) ?? '执行创作工具'
    if (name === 'scene' && action === 'patch') title = '调整三维场景'
    if (name === 'inspect' && typeof action === 'string')
      title = inspections.get(action) ?? title
    const state = stateOf(item, data.isError === true)
    const icon =
      name === 'scene'
        ? 'box'
        : name === 'review' || name === 'inspect'
          ? 'search'
          : name === 'video'
            ? 'circle-play'
            : name === 'interaction'
              ? 'globe'
              : 'paintbrush'
    return {
      id: item.id,
      title,
      state,
      icon,
      note: state === 'failed' ? '这次操作没有成功，已保留之前的结果。' : '',
    }
  }
  const reasoning = reasoningEntry(item, data)
  if (!reasoning) return
  // 只读取显式摘要，不向页面透传内部推理、工具输入或返回值。
  const summaries = Array.isArray(reasoning.summaries)
    ? reasoning.summaries
        .map(objectValue)
        .map((s) => s.text)
        .filter(
          (s): s is string =>
            typeof s === 'string' &&
            !/bound_|file_|【画面操作】|[a-f0-9]{48}/i.test(s),
        )
        .join('\n')
        .trim()
        .slice(0, 600)
    : ''
  const note =
    previous?.state === 'failed'
      ? '上一步「' + previous.title + '」未成功，正在分析原因。'
      : previous
        ? '结合「' + previous.title + '」的结果分析下一步。'
        : '根据本轮要求分析创作目标与画面安排。'
  return {
    id: item.id,
    title:
      previous?.state === 'failed'
        ? '分析未完成的操作'
        : previous
          ? '评估上一步结果'
          : '分析创作需求',
    state: stateOf(item, false),
    icon: 'sparkles',
    note: summaries || note,
  }
}

/** 按用户消息拆分轮次。每个工具和思考条目由原时间线修订覆盖，不按分片累加步骤。 */
export function creationTurns(
  items: TimelineItem[],
  names: Record<string, string>,
) {
  const turns: CreationTurn[] = []
  let turn: CreationTurn = { id: 'earlier', steps: [], replying: false }
  turns.push(turn)
  for (const item of items) {
    if (item.role === 'user' && item.type === 'message') {
      turn = { id: item.id, steps: [], replying: false }
      turns.push(turn)
      continue
    }
    const replying =
      item.type === 'message' &&
      item.role === 'assistant' &&
      Boolean(messageText(item))
    const s = step(item, names, turn.steps.at(-1))
    if (s) {
      if (replying && s.state === 'working') s.state = 'done'
      turn.steps.push(s)
      turn.replying = replying
    } else if (replying) turn.replying = true
  }
  return turns
}
