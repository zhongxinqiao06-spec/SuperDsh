import { onMounted, onScopeDispose } from 'vue'
import type { Product } from '@/types/console/navigation'

function openChannel(product: Product) {
  try {
    return new window.BroadcastChannel(`starbridge.${product}.settings`)
  } catch {
    // 浏览器禁用跨页通道时，返回标签页仍会重新核对。
    return undefined
  }
}

/** 同源页面只传失效通知，不传账号、模型或配置。接收方用自己的权限向服务端重新读取。 */
export function useCreationSettings(
  refresh?: () => void,
  product: Product = 'entertainment',
) {
  let channel: BroadcastChannel | undefined
  if (refresh) {
    onMounted(() => {
      channel = openChannel(product)
      channel?.addEventListener('message', refresh)
      window.addEventListener('focus', refresh)
    })
    onScopeDispose(() => {
      channel?.close()
      channel = undefined
      window.removeEventListener('focus', refresh)
    })
  }
  function notify(target: Product) {
    const sender = target === product && channel ? channel : openChannel(target)
    try {
      sender?.postMessage(null)
    } catch {
      // 已写入服务端；通知受限不能将成功的保存误报为失败。
    } finally {
      if (sender !== channel) sender?.close()
    }
  }
  // 产品覆盖只影响本产品。平台模型和连接可能同时被两个产品继承。
  return (target: Product | 'platform' = product) => {
    if (target !== 'platform') return notify(target)
    notify('office')
    notify('entertainment')
  }
}
