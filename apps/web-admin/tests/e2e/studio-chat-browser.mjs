/** 显式付费的端到端验收，与 studio_chat_ui.py 的临时平台配套，禁止连接开发或生产库。 */
import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { chromium } from '@playwright/test'
import { createServer } from 'vite'

assert.equal(process.env.WEB_ADMIN_API_ORIGIN, 'http://127.0.0.1:18092')
assert.equal(process.env.WEB_ADMIN_FRONTED_PORT, '5186')
const out = process.env.WEB_ADMIN_VALIDATION_DIR
const mode = process.env.STUDIO_BROWSER_MODE
const server = await createServer({
  configFile: resolve('../fronted/vite.config.ts'),
  logLevel: 'error',
})
await server.listen()
const browser = await chromium.launch({ headless: true, channel: 'chrome' })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
const base = 'http://localhost:5186/#/entertainment'
const shot = async (name) =>
  page.screenshot({
    path: join(out, (mode === 'ref' ? 'ref-' : '') + name + '.png'),
  })
const button = (name) => page.getByRole('button', { name, exact: true })
const text = (name) => page.getByText(name, { exact: true })
const errors = []
page.on('pageerror', (e) => {
  errors.push(e.message)
  console.error('脚本错误', e.message)
})
page.on('response', (r) => {
  if (r.status() >= 400 && !r.url().includes('auth/refresh'))
    console.error('HTTP', r.status(), new URL(r.url()).pathname.slice(0, 48))
})
async function sizes(prefix) {
  for (const [width, height] of [
    [390, 844],
    [768, 1024],
    [1280, 720],
    [1440, 900],
    [1280, 600],
  ]) {
    await page.setViewportSize({ width, height })
    for (const colorScheme of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme })
      await page.waitForTimeout(240)
      const overflow = await page.evaluate(() =>
        Array.from(
          document.querySelectorAll(
            'html,body,.console-content,.chat-page,.toolbar,.scroll-panel__body,.studio-body',
          ),
        )
          .filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 2)
          .map((el) => el.className),
      )
      assert.deepEqual(
        overflow,
        [],
        [prefix, width, height, overflow].join(' '),
      )
      await shot([prefix, width, height, colorScheme].join('-'))
    }
  }
  await page.emulateMedia({ colorScheme: 'light' })
  await page.setViewportSize({ width: 1440, height: 900 })
}
async function waitCandidate(count) {
  await page.waitForFunction(
    (n) =>
      document.querySelectorAll('.choices button').length > n &&
      !document.querySelector('.choices button:disabled'),
    count,
    { timeout: 285000 },
  )
  await page.locator('.canvas img').waitFor()
  return page.locator('.choices button').count()
}
try {
  await page.goto(base)
  await page.getByLabel('用户名或邮箱').fill('test-director')
  await page.getByLabel('密码', { exact: true }).fill('Synthetic-director-123!')
  await page.getByRole('button', { name: /登录/ }).last().click()
  await page
    .getByLabel('对话创作', { exact: true })
    .first()
    .waitFor({ timeout: 25000 })
  await page.locator('.mode-card').last().waitFor()
  assert.equal(await page.locator('.mode-card').count(), 4)
  console.log('首页就绪')
  await shot('center')
  await page.getByRole('link', { name: '对话创作', exact: true }).click()
  const input = page.getByLabel('创作要求', { exact: true })
  await input.waitFor()
  await shot('start')
  if (mode === 'run' || mode === 'ref') {
    if (mode === 'ref') {
      await page.getByLabel('上传参考图').setInputFiles(join(out, 'draft.png'))
      await text('draft.png').waitFor()
      await input.fill(
        '请先读图，测量这张参考图的色板，只借用配色。另画一张横版极简海报，夜空中一颗白色圆形星球，下面是沙丘和小小的旅行者，不要文字。请出图并复核。',
      )
    } else
      await input.fill(
        '请直接绘制横版 720×480 的极简海报，青蓝色夜空下有一轮白色圆月、远山和小帆船，不用文字。实际调用绘图工具生成候选并复核。',
      )
    await button('发送').click()
    await page.waitForURL(/chat\/drafts/, { timeout: 130000 })
    console.log('已提交首轮')
    const count = await waitCandidate(0)
    console.log('首轮候选数', count)
    await shot('candidate')
    await button('局部修改').click()
    await input.fill(
      mode === 'ref'
        ? '只把画面中的白色星球改为珊瑚红，其他图层不变。'
        : '只把原来白色的圆月换成暖橙色，其他图层不变。',
    )
    await button('发送').click()
    console.log('第二轮候选数', await waitCandidate(count))
  } else {
    await button('最近对话').click()
    await page.locator('.recent').first().click()
    await waitCandidate(0)
  }
  if (mode !== 'layout') await shot('preview')
  if (mode === 'layout') {
    const choices = page.locator('.choices button')
    const count = await choices.count()
    assert(count >= 2)
    for (const index of [count - 2, count - 1]) {
      await choices.nth(index).click()
      const img = page.locator('.canvas img')
      await img.waitFor()
      const bytes = await img.evaluate(async (el) =>
        Array.from(new Uint8Array(await (await fetch(el.src)).arrayBuffer())),
      )
      await writeFile(
        join(out, index === count - 1 ? 'selected.png' : 'prior.png'),
        Buffer.from(bytes),
      )
    }
    await page.locator('.messages article').last().scrollIntoViewIfNeeded()
    await sizes('workspace')
    await page.goto(base + '/works')
    await page.locator('.studio-project-card img').first().waitFor()
    await sizes('gallery')
    await page.goto(base + '/chat/new')
    await input.waitFor()
    await button('旅行海报').click()
    assert.match(await input.inputValue(), /旅行海报/)
    await input.fill('')
    await sizes('blank')
    await page.goto(base)
    await page.locator('.mode-card').last().waitFor()
    await sizes('home')
    console.log('完成工作区、作品、空白页、首页的五种尺寸及两种主题检查')
  } else {
    await button('放大查看').click()
    await page.locator('.full-image img').waitFor()
    await page.keyboard.press('Escape')
    await page
      .getByLabel('作品名称')
      .fill(mode === 'ref' ? '荒漠星旅 · 参考图验收' : '月下归帆 · 对话验收')
    await page.locator('.save .el-button--primary').click()
    await button('确认保存').waitFor()
    await shot('check')
    await button('取消保存').click()
    await page.locator('.save .el-button--primary').click()
    await button('确认保存').waitFor()
    await page.reload()
    await button('确认保存').click()
    await page.waitForURL(/works\?focus=/)
    await page.locator('.located img').waitFor()
    await shot('works')
    await page.locator('.located .studio-project-card').click()
    await button('下载源稿').waitFor()
    await page.locator('.canvas img').waitFor()
    await shot('saved')
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      button('下载源稿').click(),
    ])
    assert(download.suggestedFilename().endsWith('.json'))
    console.log('已核验重新加载审批、目录定位、重新打开和源稿下载')
  }
  assert.deepEqual(errors, [])
} catch (e) {
  await shot('error-' + mode)
  console.error(
    '页面',
    page.url().split('?')[0],
    (await page.locator('body').innerText()).slice(-420),
  )
  throw e
} finally {
  await browser.close()
  await server.close()
}
