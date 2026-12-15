import { readFile } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'
import type {
  AgentDefinition,
  AgentDraft,
  AgentPreset,
} from '../../fronted/src/types/agents/agents'
import { installParityFixture } from '../parity/ui-fixture'
import { captureDesign } from './design-capture'

/** 合成管理接口验证两条预置按服务端身份识别，不依赖显示名，不触发模型。 */
async function installPresets(page: Page, scope: AgentPreset['scope']) {
  await installParityFixture(page, { bothProducts: true })
  await page.route(
    (url) => url.pathname === '/api/admin/agents/catalog',
    (route) =>
      route.fulfill({
        json: {
          assets: [],
          knowledgeBases: [],
          skills: [{ id: 'skill', name: '核对参考', enabled: true }],
          tools: [{ id: 'tool', name: '读取图像', enabled: true }],
        },
      }),
  )
  const base = {
    product: 'entertainment' as const,
    published: true,
    version: 7,
    createdAt: '2026-12-01T00:00:00Z',
    updatedAt: '2026-12-01T01:00:00Z',
    instructions: '先梳理创作要求。'.repeat(45),
    description: '核对授权素材，按需求分步创作和检查。',
    skillIds: ['skill'],
    toolIds: ['tool'],
  }
  const agents: AgentDefinition[] = [
    {
      ...base,
      id: 'shots',
      name: '长镜头工作室',
      description:
        '整理剧本与场次，安排分镜、角色和镜头，协助制作视频与系列短剧。',
      preset: { kind: 'director', scope, revision: 0, active: false },
    },
    {
      ...base,
      id: 'chat',
      name: '交互世界',
      description:
        '从一段描述开始创作图片、短片或可交互的三维场景。支持参考素材、局部修改和多视角检查。保存前先展示候选作品与复核结果。',
      preset: { kind: 'creator', scope, revision: 3, active: true },
    },
    { ...base, id: 'custom', name: '对话创作' },
  ]
  const writes: (AgentDraft & { presetRevision?: number })[] = []
  await page.route(
    (url) =>
      url.pathname === '/api/admin/agents' ||
      url.pathname === '/api/admin/agents/chat',
    async (route) => {
      const request = route.request()
      expect(new URL(request.url()).searchParams.get('product')).toBe(
        'entertainment',
      )
      if (request.method() === 'GET')
        return route.fulfill({
          json: { items: agents, total: agents.length, page: 1, pageSize: 10 },
        })
      expect(request.method()).toBe('PUT')
      const body = request.postDataJSON() as AgentDraft & {
        presetRevision?: number
      }
      writes.push(body)
      const agent = agents[1]!
      agent.version++
      agent.published = body.published
      agent.instructions = body.instructions
      if (scope === 'platform') {
        agent.preset!.revision++
        agent.preset!.active = body.published
      }
      return route.fulfill({ json: { agent } })
    },
  )
  await page.goto('/#/agents?product=entertainment')
  return writes
}

const row = (page: Page, name: string) =>
  page
    .locator('tbody tr:visible, article.resource-card:visible')
    .filter({ has: page.getByText(name, { exact: true }) })

/** 从仓库公开资源包读名称、简介和绑定数量，账号及初始化时间仍是合成数据。 */
test('娱乐管理初始状态只显示两个内置智能体', async ({ page }) => {
  await installParityFixture(page, { bothProducts: true })
  await page.setViewportSize({ width: 1440, height: 900 })
  const agents: AgentDefinition[] = []
  for (const [kind, filename] of [
    ['director', 'studio-package.json'],
    ['creator', 'studio-chat-package.json'],
  ] as const) {
    const file = new URL('../../backend/resources/' + filename, import.meta.url)
    const items: { resources: (AgentDraft & { kind: string; key: string })[] } =
      JSON.parse(await readFile(file, 'utf8'))
    const definition = items.resources.find(
      (item) => item.kind === 'agent' && item.key === kind,
    )
    if (!definition) throw new Error('缺少预置定义 ' + kind)
    agents.push({
      ...definition,
      id: 'initial-' + kind,
      version: 1,
      createdAt: '2026-12-15T01:30:00Z',
      updatedAt: '2026-12-15T01:30:00Z',
      preset: { kind, scope: 'platform', revision: 0, active: false },
    })
  }
  await page.route(
    (url) => url.pathname === '/api/admin/agents',
    (route) =>
      route.fulfill({
        json: { items: agents, total: agents.length, page: 1, pageSize: 10 },
      }),
  )
  await page.goto('/#/agents?product=entertainment')
  await expect(page.locator('.agents-table tbody tr')).toHaveCount(2)
  await expect(row(page, '分镜导演')).toContainText('技能 0 · 工具 6')
  await expect(row(page, '对话创作')).toContainText('技能 9 · 工具 12')
  await expect(page.getByText(/对话创作暂不可用/)).toHaveCount(0)
  await expect(page.getByText('平台使用内置版', { exact: true })).toHaveCount(2)
  await page.evaluate(() => document.fonts.ready)
  await captureDesign(page, 'initial.png')
  agents[1]!.preset!.runtimeAvailable = false
  await page.reload()
  const chat = row(page, '对话创作')
  await expect(chat).toContainText(
    '选择已授权的 DeepSeek Flash，保存后新会话即可使用',
  )
  await expect(chat).not.toContainText('重启')
  await expect(row(page, '分镜导演')).not.toContainText('暂不可用')
  await captureDesign(page, 'initial-unconfigured.png')
  await chat.getByRole('button', { name: '编辑', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '编辑智能体' })
  await expect(dialog).toContainText('对话创作暂不可用')
  await expect(dialog.getByRole('button', { name: '保存并下发' })).toBeEnabled()
})

for (const theme of ['light', 'dark']) {
  test(`娱乐预置在管理页显示作用范围，保存、撤回和重新发布 · ${theme}`, async ({
    page,
  }, info) => {
    await page.addInitScript(
      (value) => localStorage.setItem('starbridge.theme', value),
      theme,
    )
    const writes = await installPresets(page, 'platform')
    const chat = row(page, '交互世界')
    const editor = page.getByRole('dialog', { name: '编辑智能体' })
    await expect(
      page.getByRole('button', { name: '复制新版示例' }),
    ).toHaveCount(0)
    await expect(row(page, '长镜头工作室')).toContainText(
      '视频与短剧 · 平台预置',
    )
    await expect(row(page, '长镜头工作室')).toContainText('平台使用内置版')
    await expect(row(page, '对话创作')).not.toContainText('平台预置')
    await expect(
      row(page, '对话创作').getByRole('button', { name: '删除' }),
    ).toBeVisible()
    for (const [width, height] of [
      [390, 844],
      [768, 900],
      [1280, 560],
      [1440, 950],
    ] as const) {
      await page.setViewportSize({ width, height })
      await expect(chat).toContainText('对话创作 · 平台预置')
      await expect(chat).toContainText('平台已下发第 3 版')
      await expect(chat.getByRole('button', { name: '删除' })).toHaveCount(0)
      await expect
        .poll(async () =>
          page
            .locator('.data-table-shell .table-wrap:visible')
            .evaluateAll((rows) =>
              rows.every((table) => table.scrollWidth <= table.clientWidth + 1),
            ),
        )
        .toBe(true)
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth + 1,
        ),
      ).toBe(true)
      await page.screenshot({
        path: info.outputPath(`list-${width}.png`),
        animations: 'disabled',
      })
      await chat.getByRole('button', { name: '编辑', exact: true }).click()
      await expect(editor.getByText(/用户新建会话将使用这套配置/)).toBeVisible()
      const submit = editor.getByRole('button', { name: '保存并下发' })
      await expect(submit).toBeInViewport()
      await page.screenshot({
        path: info.outputPath(`editor-${width}.png`),
        animations: 'disabled',
      })
      await editor.getByRole('button', { name: '取消', exact: true }).click()
      await expect(editor).toBeHidden()
    }
    await chat.getByRole('button', { name: '编辑', exact: true }).click()
    await editor.getByRole('tab', { name: '资源关联' }).click()
    await expect(editor.getByText(/在技能或工具管理中修改后/)).toBeVisible()
    await expect(editor.getByText('核对参考', { exact: true })).toBeVisible()
    await editor.getByRole('tab', { name: /可用工具/ }).click()
    await expect(editor.getByText('读取图像', { exact: true })).toBeVisible()
    await expect(editor.getByRole('checkbox')).toHaveCount(0)
    await editor.getByRole('tab', { name: '行为规范' }).click()
    await expect(
      editor.getByRole('combobox', { name: '技能选择策略' }),
    ).toBeDisabled()
    await editor.getByRole('textbox', { name: '工作要求' }).fill('换成新要求。')
    await editor.getByRole('button', { name: '保存并下发' }).click()
    await expect(chat).toContainText('平台已下发第 4 版')
    expect(writes[0]).toMatchObject({
      version: 7,
      presetRevision: 3,
      published: true,
      instructions: '换成新要求。',
    })
    expect(writes[0]).not.toHaveProperty('preset')
    const unpublish = chat.getByRole('button', { name: '取消发布' })
    await unpublish.click()
    await page.getByRole('button', { name: '取消', exact: true }).click()
    expect(writes).toHaveLength(1)
    await unpublish.click()
    await page.getByRole('button', { name: '确认撤回' }).click()
    await expect(chat).toContainText('平台已撤回')
    expect(writes[1]).toMatchObject({
      version: 8,
      presetRevision: 4,
      published: false,
    })
    await chat.getByRole('button', { name: '发布', exact: true }).click()
    await page.getByRole('button', { name: '确认下发' }).click()
    await expect(chat).toContainText('平台已下发第 6 版')
    expect(writes[2]).toMatchObject({
      version: 9,
      presetRevision: 5,
      published: true,
    })
  })
}

test('个人编辑不提交平台修订', async ({ page }) => {
  const writes = await installPresets(page, 'personal')
  const chat = row(page, '交互世界')
  await expect(chat).toContainText('对话创作 · 个人配置')
  await chat.getByRole('button', { name: '编辑', exact: true }).click()
  await expect(page.getByText(/仅保存本账号/)).toBeVisible()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(chat).toContainText('版本 8')
  expect(writes[0]).not.toHaveProperty('presetRevision')
  expect(writes[0]).not.toHaveProperty('preset')
})
