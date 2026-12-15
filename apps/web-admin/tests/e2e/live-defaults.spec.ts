import { expect, test, type Page } from '@playwright/test'
import { installParityFixture } from '../parity/ui-fixture'
import { installFoundationFixture } from './foundation-fixture'
import { captureDesign } from './design-capture'

async function selectDefault(page: Page, model: string) {
  await page.getByRole('button', { name: '选择模型' }).click()
  const dialog = page.getByRole('dialog', { name: '选择默认模型' })
  await dialog.getByRole('combobox').press('Enter')
  await page.getByRole('option', { name: model }).click()
  await dialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(dialog).toBeHidden()
}

async function installDefaults(
  page: Page,
  product: 'office' | 'entertainment',
) {
  const state = { enabled: false }
  const config = 'synthetic-chat'
  await installParityFixture(page, { bothProducts: true })
  const path = `/api/admin/products/${product}/model-defaults`
  await page.route(
    (url) => url.pathname === path || url.pathname === path + '/chat',
    (route) => {
      if (route.request().method() === 'PUT') {
        state.enabled =
          route.request().postDataJSON().configurationId === config
        return route.fulfill({ json: { ok: true } })
      }
      return route.fulfill({
        json: {
          configurations: [
            {
              id: config,
              capability: 'chat',
              name: '已授权对话模型',
              modelId: 'deepseek-flash',
            },
          ],
          defaults: [],
          overrides: state.enabled ? { chat: config } : {},
        },
      })
    },
  )
  return state
}

/** 同源标签页使用独立合成接口，验证跨页失效通知，不调用实际供应商或用户库。 */
test('默认模型保存后同步开放或关闭对话创作，保留草稿并隔离管理权限', async ({
  page,
  context,
}) => {
  // 四个同源标签页同时加载开发构建，留出首次编译时间。
  test.setTimeout(120_000)
  const state = await installDefaults(page, 'entertainment')
  const management = await context.newPage()
  await installParityFixture(management, { bothProducts: true })
  await management.route(
    (url) => url.pathname === '/api/admin/agents',
    (route) =>
      route.fulfill({
        json: {
          total: 1,
          page: 1,
          pageSize: 10,
          items: [
            {
              id: 'creator',
              name: '对话创作',
              instructions: '受控测试',
              description: '对话中制作候选',
              version: 1,
              published: true,
              product: 'entertainment',
              updatedAt: '2026-12-15T12:00:00Z',
              preset: {
                kind: 'creator',
                scope: 'platform',
                revision: 0,
                active: false,
                runtimeAvailable: state.enabled,
              },
            },
          ],
        },
      }),
  )
  const home = await context.newPage()
  const workspace = await context.newPage()
  const unexpected: string[] = []
  for (const viewer of [home, workspace]) {
    const identity = await installFoundationFixture(viewer, [
      'products.entertainment',
      'studio.projects.read',
      'studio.projects.write',
      'sessions.read',
      'sessions.run',
      'models.use',
      'files.read',
      'files.write',
    ])
    identity.signedIn = true
    viewer.on('request', (request) => {
      const path = new URL(request.url()).pathname
      if (
        path.startsWith('/api/admin/') ||
        (path.startsWith('/api/studio/chat/') && request.method() !== 'GET')
      )
        unexpected.push(path)
    })
    await viewer.route('**/api/studio/chat/capabilities', (route) =>
      route.fulfill({
        json: { enabled: state.enabled, delivery: state.enabled },
      }),
    )
    await viewer.route('**/api/studio/chat/threads', (route) =>
      route.fulfill({ json: { items: [] } }),
    )
  }
  await Promise.all([
    page.goto('/#/product/defaults?product=entertainment'),
    management.goto('/#/agents?product=entertainment'),
    home.goto('/#/entertainment'),
    workspace.goto('/#/entertainment/chat/new'),
  ])
  await management.getByRole('button', { name: '编辑', exact: true }).click()
  const editor = management.getByRole('dialog', { name: '编辑智能体' })
  await expect(editor).toContainText('对话创作暂不可用')
  await editor.getByRole('tab', { name: '行为规范' }).click()
  const instructions = editor.getByRole('textbox', { name: '工作要求' })
  await instructions.fill('管理员编辑中的草稿')

  const links = home
    .getByRole('group', { name: '选择创作模式' })
    .getByRole('link')
  await expect(links).toHaveCount(3)
  await expect(
    workspace.getByText(/当前账号暂时无法开始对话创作/),
  ).toBeVisible()
  await selectDefault(page, '已授权对话模型')
  await expect(links).toHaveCount(4)
  await expect(editor).not.toContainText('对话创作暂不可用')
  await expect(instructions).toHaveValue('管理员编辑中的草稿')
  const draft = workspace.getByRole('textbox', { name: '创作要求' })
  await expect(draft).toBeEnabled()
  await draft.fill('用户未提交的想法')
  await captureDesign(home, 'enabled-home.png')
  await selectDefault(page, '跟随平台默认')
  await expect(links).toHaveCount(3)
  await expect(editor).toContainText('对话创作暂不可用')
  await expect(draft).toBeDisabled()
  await selectDefault(page, '已授权对话模型')
  await expect(draft).toBeEnabled()
  await expect(draft).toHaveValue('用户未提交的想法')
  await expect(instructions).toHaveValue('管理员编辑中的草稿')
  expect(unexpected).toEqual([])
})

test('办公切换仅刷新本产品，草稿不改发，旧会话仍显示原绑定', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000)
  const state = await installDefaults(page, 'office')
  const home = await context.newPage()
  const history = await context.newPage()
  const studio = await context.newPage()
  const submissions: string[] = []
  let studioRequests = 0
  const identity = await installFoundationFixture(studio, [
    'products.entertainment',
    'studio.projects.read',
    'studio.projects.write',
  ])
  identity.signedIn = true
  for (const tab of [home, history]) {
    await installParityFixture(tab, {
      permissions: [
        'sessions.read',
        'sessions.run',
        'files.read',
        'files.write',
        'models.use',
      ],
    })
    await tab.route('**/api/office/chat/capabilities', (route) =>
      route.fulfill({
        json: { enabled: state.enabled, modelId: '办公新默认' },
      }),
    )
    tab.on('request', (request) => {
      const path = new URL(request.url()).pathname
      if (
        request.method() === 'POST' &&
        ['/api/sessions', '/api/office/chat/threads'].includes(path)
      )
        submissions.push(path)
    })
  }
  await home.route('**/api/office/recent-deliverables?*', (route) =>
    route.fulfill({ json: { items: [] } }),
  )
  await studio.route('**/api/studio/chat/capabilities', (route) => {
    studioRequests++
    return route.fulfill({ json: { enabled: true, delivery: true } })
  })
  await history.route('**/api/sessions/parity-session/snapshot', (route) =>
    route.fulfill({
      json: {
        session: {
          id: 'parity-session',
          connectorId: 'parity-device',
          runtimeId: 'dsh',
          status: 'idle',
          title: '经营分析',
          takeover: true,
          officeCreation: true,
        },
        state: { metadata: { modelSelection: { model: '办公历史模型' } } },
        timeline: { items: [], nextSeq: null, hasMore: false },
        notices: [],
        approvals: [],
        effectiveCapabilities: {},
        eventCursor: '',
      },
    }),
  )
  await Promise.all([
    page.goto('/#/product/defaults?product=office'),
    home.goto('/#/office'),
    history.goto('/#/workspace/session/parity-session'),
    studio.goto('/#/entertainment'),
  ])
  await expect(studio.getByRole('link', { name: /对话创作/ })).toBeVisible()
  await expect(history.getByText('办公历史模型')).toBeVisible()
  const count = studioRequests
  const mode = home.getByText('对话创作', { exact: true })
  const draft = home.getByRole('textbox', { name: '任务草稿' })
  const send = home.getByRole('button', { name: '发送', exact: true })
  await expect(draft).toBeEnabled()
  await expect(mode).toHaveCount(0)
  await selectDefault(page, '已授权对话模型')
  await mode.click()
  await draft.fill('整理经营分析报告')
  await expect(home.getByText('办公新默认')).toBeVisible()
  await expect(send).toBeEnabled()
  await selectDefault(page, '跟随平台默认')
  await expect(home.getByText(/草稿已保留/)).toBeVisible()
  await expect(send).toBeDisabled()
  await expect(draft).toHaveValue('整理经营分析报告')
  await captureDesign(home, 'office-draft.png')
  state.enabled = true
  await home.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(send).toBeEnabled()
  await expect(home.getByText('办公新默认')).toBeVisible()
  await expect(draft).toHaveValue('整理经营分析报告')
  await expect(history.getByText('办公历史模型')).toBeVisible()
  await expect(history.getByText('办公新默认')).toHaveCount(0)
  expect(studioRequests).toBe(count)
  expect(submissions).toEqual([])
})
