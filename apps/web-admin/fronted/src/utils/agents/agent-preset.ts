import type { AgentPreset } from '@/types/agents/agents'

function entryName(preset: AgentPreset): string {
  return preset.kind === 'director' ? '视频与短剧' : '对话创作'
}

/** 名称允许修改。入口归属和平台下发状态以管理接口的预置元数据为准。 */
export function presetLabel(preset: AgentPreset): string {
  return `${entryName(preset)} · ${preset.scope === 'platform' ? '平台预置' : '个人配置'}`
}

/** 引擎尚未开通也可编辑预置，缺省标志不推断为停用。 */
export function runtimeNotice(preset: AgentPreset): string {
  if (preset.runtimeAvailable !== false) return ''
  if (preset.scope === 'personal')
    return `${entryName(preset)}暂不可用，请联系管理员开通。`
  if (preset.kind === 'creator')
    return '对话创作暂不可用。请在星桥娱乐的「默认模型」中选择已授权的 DeepSeek Flash，保存后新会话即可使用。'
  return '视频与短剧尚未开通，配置将在开通后使用。'
}

/** 平台修订不能与智能体本身的资源版本混用。 */
export function presetStatus(preset: AgentPreset): string {
  if (preset.revision === 0) return '平台使用内置版'
  return preset.active
    ? `平台已下发第 ${preset.revision} 版`
    : '平台已撤回 · 使用内置版'
}

/** 管理员在保存前可核实本次操作的影响。 */
export function presetImpact(preset: AgentPreset, published: boolean): string {
  const notice = runtimeNotice(preset)
  if (preset.scope === 'personal')
    return notice + '仅保存本账号的配置，不会下发给其他用户。'
  if (published)
    return notice + '保存后，用户新建会话将使用这套配置。已有会话保留原版本。'
  return preset.active
    ? '取消发布将撤回平台配置，用户新建会话恢复内置版。已有会话保留原版本。'
    : '保存为草稿，用户新建会话继续使用内置版。'
}
