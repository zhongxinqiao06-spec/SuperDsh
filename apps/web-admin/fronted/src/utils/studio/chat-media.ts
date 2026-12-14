import type { ChatKind } from '@/types/studio/chat'

const formats = {
  image: { label: '图片', role: 'image', format: 'PNG', extension: '.png' },
  scene: {
    label: '三维场景',
    role: 'image',
    format: 'PNG 与三维工程',
    extension: '.png',
  },
  video: { label: '短片', role: 'video', format: 'MP4', extension: '.mp4' },
  interaction: {
    label: '互动漫游',
    role: 'interaction',
    format: '离线 ZIP',
    extension: '.zip',
  },
} as const

/** 旧版作品缺省为平面图片，下载角色只来自可信类型表。 */
export function chatFormat(kind?: ChatKind) {
  return formats[kind ?? 'image']
}
