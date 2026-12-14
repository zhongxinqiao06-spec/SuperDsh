<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import type { InputInstance } from 'element-plus'
import AppIcon from '@/components/base/AppIcon.vue'
import ScrollPanel from '@/components/layout/ScrollPanel.vue'
import ManagementDialog from '@/components/overlay/ManagementDialog.vue'
import { useStudioChat } from '@/composables/studio/use-studio-chat'
import { chatApi } from '@/api/studio/chat-api'
import StudioChatImage from './StudioChatImage.vue'
import StudioChatPlayer from './StudioChatPlayer.vue'
import StudioChatRender from './StudioChatRender.vue'
import StudioCreationFlow from './StudioCreationFlow.vue'
import { useRoute } from 'vue-router'
import { chatFormat } from '@/utils/studio/chat-media'
import type { ChatPreview } from '@/types/studio/chat'

const props = defineProps<{ thread: string; workId: string }>()
const MarkdownContent = defineAsyncComponent(
  () => import('@/components/MarkdownContent.vue'),
)
const chat = useStudioChat(props.thread, props.workId)
const route = useRoute()
const linkedTask = computed(() =>
  chat.renders.find((r) => r.id === route.query.render),
)
const task = computed(
  () =>
    chat.renders.find((r) => ['queued', 'rendering'].includes(r.state)) ??
    linkedTask.value ??
    (chat.version
      ? chat.renders.find((r) => r.ref === chat.shown?.ref)
      : chat.renders[0]),
)
const outdated = computed(
  () =>
    !chat.version &&
    chat.shown?.baseRevision !== undefined &&
    chat.shown.baseRevision !== chat.detail?.revision,
)
function selectRender(id: string) {
  const card = chat.candidates.find((c) => c.ref === id)
  if (card) chat.choose(card)
}
watch(
  () => chat.loading,
  (loading) => {
    if (!loading && linkedTask.value?.ref) selectRender(linkedTask.value.ref)
  },
)
const picker = ref<HTMLInputElement>(),
  input = ref<InputInstance>(),
  log = ref<HTMLElement>()
const showRecent = ref(false),
  zoom = ref(false)
const empty = computed(
  () => !chat.messages.length && !chat.path && !chat.running,
)
const current = computed(() =>
  chat.candidates.findIndex((c) => c.ref === chat.shown?.ref),
)
const editable = computed(() => current.value >= 0 && !chat.locked)
const format = computed(() => chatFormat(chat.shown?.kind))
const reviewedOnly = ref(false)
const passed = computed(() => chat.candidates.filter((c) => c.checked === true))
const rejected = computed(() =>
  chat.candidates.filter((c) => c.checked === false),
)
const board = ref<HTMLElement>()
function seePreview() {
  const host = board.value
  if (!host) return
  host.focus({ preventScroll: true })
  host.scrollIntoView({ block: 'nearest' })
}
const visibleCards = computed(() =>
  chat.candidates
    .map((card, index) => ({ card, index }))
    .filter(({ card }) => !reviewedOnly.value || card.checked === true),
)
function filterReviewed() {
  reviewedOnly.value = !reviewedOnly.value
  const last = passed.value.at(-1)
  if (reviewedOnly.value && !chat.shown?.checked && last) chat.choose(last)
}
const mode = ref<ChatPreview>('cover')
const modes: Record<ChatPreview, string> = {
  cover: '静帧',
  viewer: '三维漫游',
  video: '播放短片',
  page: '机位与巡游',
}
const choices = computed<ChatPreview[]>(() => {
  if (chat.shown?.kind === 'video') return ['video']
  if (chat.shown?.kind === 'scene') return ['cover', 'viewer']
  if (chat.shown?.kind === 'interaction')
    return chat.shown.hasVideo
      ? ['page', 'viewer', 'video']
      : ['page', 'viewer']
  return ['cover']
})
watch(
  [() => chat.shown?.ref, () => chat.history],
  () => {
    if (!chat.shown?.checked) reviewedOnly.value = false
    mode.value = choices.value[0] ?? 'cover'
    zoom.value = false
  },
  { immediate: true },
)
const examples = [
  [
    '旅行海报',
    '画一张横版旅行海报，落日下的小船驶过层叠山谷，色彩温暖，画面留白。',
  ],
  [
    '三维短片',
    '制作一段灯塔亮起的三维短片，镜头贴近海面向前推进，远处有发光的云层。',
  ],
  [
    '互动漫游',
    '设计一座架在山谷里的空中花园，有层叠温室和吊桥，做成可切换机位、自由探索的三维漫游作品。',
  ],
] as const
function selectVersion(id: string) {
  chat.history = id
  chat.local = false
}
function fillIdea(
  idea = '请根据上一轮校验结果修复选中的候选，保留主题和风格，生成新稿并重新校验。',
) {
  chat.local = false
  chat.text = idea
  focus()
}
function upload(event: Event) {
  const target = event.target as HTMLInputElement
  if (target.files?.[0]) chat.attach(target.files[0])
  target.value = ''
}
function focus() {
  void nextTick(() => input.value?.focus())
}
function edit() {
  if (!editable.value) return
  chat.choose(chat.candidates[current.value]!)
  chat.local = true
  focus()
}
function keySend(event: KeyboardEvent) {
  if (
    event.key === 'Enter' &&
    !event.shiftKey &&
    !event.isComposing &&
    event.keyCode !== 229
  ) {
    event.preventDefault()
    void chat.send()
  }
}
// 正在回读长对话时保留读者位置，只跟随底部或本人新发的消息。
watch(
  () =>
    [
      chat.messages.at(-1)?.body,
      chat.latest.steps.length,
      chat.running,
    ] as const,
  async (_, old) => {
    const body = log.value?.parentElement
    const follow =
      !old ||
      (chat.messages.at(-1)?.user && old[0] !== chat.messages.at(-1)?.body) ||
      (body && body.scrollHeight - body.clientHeight - body.scrollTop < 80)
    await nextTick()
    const scroller = log.value?.parentElement
    if (follow && scroller) scroller.scrollTop = scroller.scrollHeight
  },
)
</script>
<template>
  <section class="chat-page" aria-label="对话创作">
    <header class="chat-header toolbar">
      <router-link class="back" to="/entertainment" aria-label="返回创作中心"
        ><AppIcon name="arrow-left"
      /></router-link>
      <h1>对话创作</h1>
      <div class="toolbar actions">
        <el-button
          v-if="chat.writable"
          text
          :disabled="chat.busy"
          @click="showRecent = true"
          ><AppIcon name="history" :size="16" />最近对话</el-button
        >
        <router-link v-if="thread || workId" to="/entertainment/chat/new"
          ><AppIcon name="plus" :size="16" />新建对话</router-link
        >
        <router-link v-else to="/entertainment/works"
          ><AppIcon name="folder" :size="16" />我的作品</router-link
        >
      </div>
    </header>
    <el-alert
      v-if="chat.error"
      type="error"
      :closable="false"
      :title="chat.error"
    >
      <el-button text :disabled="chat.busy" @click="chat.init()"
        >重新同步</el-button
      >
    </el-alert>
    <div v-if="chat.loading" role="status" class="loading">
      正在读取创作记录…
    </div>
    <div
      v-else
      class="studio-body"
      :class="{ split: chat.path && chat.writable, blank: empty }"
    >
      <ScrollPanel v-if="chat.writable" class="dialogue" label="创作对话">
        <template v-if="!empty" #header>
          <div class="toolbar">
            <h2>创作对话</h2>
            <template v-if="chat.connection === 'reconnecting'">
              <span class="status" role="status">连接中断，正在恢复进度</span>
              <el-button link @click="chat.reconnect">立即重连</el-button>
            </template>
            <el-button
              class="actions"
              text
              :disabled="chat.busy"
              aria-label="刷新对话"
              @click="chat.sync()"
              ><AppIcon name="refresh-cw" :size="16"
            /></el-button>
          </div>
        </template>
        <div v-if="empty" class="welcome stack">
          <AppIcon name="sparkles" :size="32" />
          <h2>今天想创作什么？</h2>
          <p>
            从一句话或一张参考图开始，做一张图、一段短片，或一个能走进去的三维世界。
          </p>
        </div>
        <div v-else ref="log" class="messages stack" role="log">
          <StudioCreationFlow
            v-if="chat.flows.has('earlier')"
            :turn="chat.flows.get('earlier')!"
            :active="chat.running && chat.latest.id === 'earlier'"
            :status="
              chat.latest.id === 'earlier'
                ? chat.snapshot?.session.status
                : undefined
            "
          />
          <template v-for="m in chat.messages" :key="m.id">
            <article :class="{ mine: m.user }">
              <strong>{{ m.user ? '你' : '创作助手' }}</strong>
              <p v-if="m.user">{{ m.body }}</p>
              <MarkdownContent v-else :content="m.body" />
            </article>
            <StudioCreationFlow
              v-if="chat.flows.has(m.id)"
              :turn="chat.flows.get(m.id)!"
              :active="chat.running && chat.latest.id === m.id"
              :status="
                chat.latest.id === m.id
                  ? chat.snapshot?.session.status
                  : undefined
              "
              :count="
                chat.latest.id === m.id && chat.path
                  ? chat.candidates.length
                  : undefined
              "
              :passed="passed.length"
              :rejected="rejected.length"
              @preview="seePreview"
            />
          </template>
          <p v-if="!chat.running && !chat.messages.length" class="status">
            可以对选中的画面继续提出修改要求。
          </p>
        </div>
        <template #footer>
          <div class="composer stack">
            <div v-if="chat.local" class="toolbar edit-label">
              只改候选 {{ current + 1 }} 的局部
              <el-button link :disabled="chat.busy" @click="chat.local = false"
                >退出局部修改</el-button
              >
            </div>
            <div v-if="chat.file" class="toolbar file-label">
              <span>{{ chat.file.name }}</span
              ><el-button
                link
                :disabled="chat.busy"
                @click="chat.file = undefined"
                >移除</el-button
              >
            </div>
            <el-input
              ref="input"
              v-model="chat.text"
              type="textarea"
              :autosize="{ minRows: empty ? 4 : 3, maxRows: 6 }"
              resize="none"
              maxlength="6000"
              aria-label="创作要求"
              :disabled="chat.locked"
              :placeholder="
                chat.pending
                  ? '请先确认或取消保存'
                  : chat.local
                    ? '例如，只把月亮改成暖金色，其他地方不变'
                    : chat.path
                      ? '告诉我下一步怎么改…'
                      : '写下主题、风格和画面细节…'
              "
              @keydown="keySend"
            />
            <div class="toolbar">
              <input
                ref="picker"
                hidden
                type="file"
                accept="image/png,image/jpeg,image/webp"
                aria-label="上传参考图"
                @change="upload"
              />
              <el-button text :disabled="chat.locked" @click="picker?.click()"
                ><AppIcon name="paperclip" :size="16" />{{
                  chat.file ? '换参考图' : '参考图'
                }}</el-button
              >
              <span v-if="chat.progress" class="status" role="status">{{
                chat.progress
              }}</span>
              <el-button
                v-if="chat.running"
                class="actions"
                :disabled="chat.busy"
                @click="chat.stop"
                >停止</el-button
              >
              <el-button
                v-else
                class="actions"
                type="primary"
                :disabled="chat.locked || !chat.text.trim()"
                @click="chat.send"
                ><AppIcon name="arrow-up" :size="16" />发送</el-button
              >
            </div>
          </div>
          <div v-if="empty" class="toolbar examples">
            <el-button
              v-for="[label, idea] in examples"
              :key="label"
              plain
              round
              :disabled="chat.locked"
              @click="fillIdea(idea)"
              >{{ label }}</el-button
            >
          </div>
        </template>
      </ScrollPanel>
      <ScrollPanel
        v-if="chat.path && chat.shown"
        class="preview"
        label="画面预览"
      >
        <template #header>
          <div class="toolbar">
            <h2>
              {{
                chat.version
                  ? '第 ' + chat.version.version + ' 版'
                  : '候选 ' + (current + 1)
              }}
            </h2>
            <span class="status"
              >{{ format.label }} · {{ chat.shown.width }} ×
              {{ chat.shown.height }}
              <template v-if="chat.shown.frames && chat.shown.fps">
                · {{ (chat.shown.frames / chat.shown.fps).toFixed(1) }} 秒 ·
                {{ chat.shown.fps }} fps</template
              >
              <template v-if="chat.shown.views">
                · {{ chat.shown.views }} 机位{{
                  chat.shown.hasVideo ? ' · 含短片' : ''
                }}</template
              >
            </span>
            <el-button
              v-if="mode === 'cover' || mode === 'video'"
              text
              class="actions"
              @click="zoom = true"
              >放大查看</el-button
            >
          </div>
        </template>
        <div
          ref="board"
          tabindex="-1"
          aria-label="当前画面"
          class="artboard stack"
        >
          <StudioChatRender
            v-if="chat.writable && chat.detail && !chat.pending"
            :source="chat.shown"
            :revision="chat.detail.revision"
            :job="task"
            :locked="!editable"
            :submit="chat.startRender"
            @refresh="chat.sync"
            @select="selectRender"
          />
          <div v-if="choices.length > 1" class="toolbar" aria-label="预览方式">
            <el-button
              v-for="choice in choices"
              :key="choice"
              size="small"
              :type="mode === choice ? 'primary' : 'default'"
              :aria-pressed="mode === choice"
              @click="mode = choice"
              >{{ modes[choice] }}</el-button
            >
            <template
              v-if="chat.shown.kind === 'scene' && editable && !chat.text"
            >
              <el-button
                text
                size="small"
                class="actions"
                @click="
                  fillIdea(
                    '从当前三维场景制作一段有运镜的短片，保留主体和环境，复核成片。',
                  )
                "
                >制作短片</el-button
              >
              <el-button
                text
                size="small"
                @click="
                  fillIdea(
                    '从当前场景派生不同机位，制作可切换机位、自由漫游的交互作品并复核。',
                  )
                "
                >制作漫游</el-button
              >
            </template>
          </div>
          <button
            v-if="mode === 'cover'"
            class="canvas"
            type="button"
            aria-label="查看原图"
            @click="zoom = true"
          >
            <StudioChatImage :path="chat.path" :label="chat.title" />
          </button>
          <div v-else class="player-frame">
            <StudioChatPlayer
              v-if="!zoom"
              :path="chat.mediaPath(mode)"
              :mode="mode"
              :label="modes[mode]"
              :filename="
                (chat.version?.title || chat.title || '创作候选') +
                (chat.version
                  ? '-v' + chat.version.version
                  : '-候选' + (current + 1))
              "
            />
          </div>
          <div
            v-if="
              chat.candidates.length > 3 &&
              passed.length &&
              passed.length < chat.candidates.length &&
              !chat.pending
            "
            class="toolbar"
          >
            <span class="status"
              >{{ chat.candidates.length }} 份候选 ·
              {{ passed.length }} 份通过复核</span
            >
            <el-button
              size="small"
              text
              class="actions"
              :aria-pressed="reviewedOnly"
              :disabled="chat.locked"
              @click="filterReviewed"
              >{{ reviewedOnly ? '显示全部' : '只看通过复核的候选' }}</el-button
            >
          </div>
          <div
            v-if="chat.candidates.length && !chat.pending"
            class="choices"
            role="group"
            aria-label="候选画面"
          >
            <button
              v-for="{ card: c, index: i } in visibleCards"
              :key="c.ref"
              type="button"
              :aria-label="'选择候选 ' + (i + 1)"
              :title="
                chatFormat(c.kind).label +
                ' · ' +
                (c.checked === true
                  ? '已通过复核'
                  : c.checked === false
                    ? '需要修复'
                    : '待复核')
              "
              :aria-pressed="!chat.version && i === current"
              :disabled="chat.locked"
              @click="chat.choose(c)"
            >
              <StudioChatImage
                :path="chatApi.preview(chat.sid, c)"
                :label="'候选 ' + (i + 1)"
              />
              <span>{{ i + 1 }} · {{ chatFormat(c.kind).label }}</span>
            </button>
          </div>
          <div
            v-if="chat.detail?.versions.length && !chat.pending"
            class="toolbar history"
          >
            <span class="status">已保存</span>
            <el-button
              v-for="v in chat.detail.versions"
              :key="v.id"
              size="small"
              :disabled="chat.busy || chat.running"
              :type="chat.history === v.id ? 'primary' : 'default'"
              @click="selectVersion(v.id)"
              >第 {{ v.version }} 版 ·
              {{ chatFormat(v.candidate.kind).label }}</el-button
            >
          </div>
          <div v-if="chat.pending" class="stack check" role="status">
            <strong>保存《{{ chat.pending.title }}》到我的作品</strong>
            <p>
              将保存{{ format.format }}和可编辑 JSON 源稿。{{
                chat.detail?.version ? '之前的版本会保留。' : ''
              }}
            </p>
            <p v-if="chat.pending.includesBase">
              源稿包含完整底图，可能含有参考图中的原始内容。
            </p>
          </div>
          <div v-else-if="chat.shown.checked === false" class="toolbar">
            <span class="status"
              >{{
                chat.shown.issues?.includes('unsafe_margin')
                  ? '部分受保护图层离画面边缘太近。'
                  : '成品或源稿未通过校验。'
              }}修改后才能保存。</span
            >
            <el-button
              link
              type="primary"
              :disabled="chat.locked"
              @click="fillIdea()"
              >填写修复要求</el-button
            >
          </div>
          <p v-else-if="outdated" class="status">
            此结果基于旧版本，重新制作后可保存为新版本。
          </p>
          <p v-else-if="!chat.version" class="status">
            {{
              chat.shown.checked
                ? '已通过文件校验，请检查实际效果。'
                : '保存前会自动校验成品和源稿。'
            }}
          </p>
          <p v-else class="status">
            {{ chat.version.title }} ·
            {{
              chat.detail?.lifecycle === 'archived'
                ? '已归档，恢复后可继续编辑'
                : '已保存'
            }}
          </p>
        </div>
        <template #footer>
          <div v-if="chat.pending" class="toolbar">
            <el-button
              v-if="chat.pending.state !== 'approved'"
              :disabled="chat.busy"
              @click="chat.confirm(false)"
              >取消保存</el-button
            >
            <el-button
              v-if="chat.pending.state === 'preparing'"
              type="primary"
              :disabled="chat.busy"
              @click="chat.save"
              >重新校验</el-button
            >
            <el-button
              v-else
              type="primary"
              :disabled="chat.busy"
              @click="chat.confirm(true)"
              >{{
                chat.pending.state === 'approved' ? '继续保存' : '确认保存'
              }}</el-button
            >
          </div>
          <div v-else-if="chat.version" class="toolbar">
            <template v-if="chat.shown.kind === 'interaction'">
              <el-button
                v-if="chat.shown.hasVideo"
                :disabled="chat.busy"
                @click="chat.download('video')"
                >下载MP4</el-button
              >
              <el-button :disabled="chat.busy" @click="chat.download('cover')"
                >下载封面</el-button
              >
            </template>
            <el-button :disabled="chat.busy" @click="chat.download('image')"
              ><AppIcon name="download" :size="16" />下载{{
                format.extension.slice(1).toUpperCase()
              }}</el-button
            >
            <el-button :disabled="chat.busy" @click="chat.download('source')"
              >下载源稿</el-button
            >
            <el-button
              v-if="choices.includes('viewer') && mode !== 'viewer'"
              :disabled="chat.busy"
              @click="chat.download('viewer')"
              >下载漫游 HTML</el-button
            >
            <el-button
              v-if="editable"
              class="actions"
              type="primary"
              @click="edit"
              >局部修改</el-button
            >
          </div>
          <div v-else class="toolbar save">
            <el-input
              v-model="chat.title"
              maxlength="100"
              placeholder="作品名称"
              aria-label="作品名称"
              :disabled="chat.busy || chat.running"
            />
            <el-button :disabled="!editable" @click="edit">局部修改</el-button>
            <el-button
              type="primary"
              :disabled="
                !editable ||
                outdated ||
                !chat.title.trim() ||
                chat.shown.checked === false
              "
              @click="chat.save"
              >{{
                chat.detail?.version ? '保存新版本' : '保存到我的作品'
              }}</el-button
            >
          </div>
        </template>
      </ScrollPanel>
    </div>
    <ManagementDialog v-model="showRecent" title="最近对话" readonly>
      <p v-if="!chat.recent.length">还没有对话，发送第一条消息就能开始。</p>
      <router-link
        v-for="r in chat.recent"
        :key="r.threadId"
        class="recent"
        :to="'/entertainment/chat/drafts/' + r.threadId"
        @click="showRecent = false"
      >
        <strong>{{ r.title }}</strong
        ><span>{{ r.version ? '已存 ' + r.version + ' 版' : '草稿' }}</span>
      </router-link>
    </ManagementDialog>
    <ManagementDialog
      v-model="zoom"
      :title="mode === 'cover' ? '查看原图' : modes[mode]"
      width="min(94vw, 1200px)"
      readonly
    >
      <div v-if="zoom && chat.path" class="full-image">
        <StudioChatImage
          v-if="mode === 'cover'"
          :path="chat.path"
          :label="chat.title"
        />
        <StudioChatPlayer
          v-else
          :path="chat.mediaPath(mode)"
          :mode="mode"
          :label="modes[mode]"
        />
      </div>
    </ManagementDialog>
  </section>
</template>
<style scoped src="../../../assets/styles/studio-chat.css"></style>
