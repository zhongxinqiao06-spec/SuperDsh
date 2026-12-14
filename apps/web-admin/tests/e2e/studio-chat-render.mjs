/** 仅使用本机临时平台及合成创作者。检查离开、重进、任务目录与离线同版文件。 */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { resolve, join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { chromium } from '@playwright/test'
import { createServer } from 'vite'

assert.equal(process.env.WEB_ADMIN_API_ORIGIN, 'http://127.0.0.1:18092')
assert.equal(process.env.WEB_ADMIN_FRONTED_PORT, '5186')
const out = process.env.WEB_ADMIN_VALIDATION_DIR
const base = 'http://localhost:5186/#/entertainment'
const server = await createServer({
  configFile: resolve('../fronted/vite.config.ts'),
  logLevel: 'error',
})
await server.listen()
const browser = await chromium.launch({
  channel: 'chrome',
  headless: true,
  args: [
    '--disable-gpu',
    '--use-gl=angle',
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
  ],
})
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
page.setDefaultTimeout(45000)
const errors = []
page.on('pageerror', (e) => errors.push(e.message))
page.on('response', (r) => {
  if (r.status() >= 400 && r.url().includes('/studio/'))
    console.error(r.status(), new URL(r.url()).pathname.split('/').at(-1))
})
const btn = (name) => page.getByRole('button', { name, exact: true })
const shot = (name) => page.screenshot({ path: join(out, name + '.png') })
async function layout() {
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
      await page.waitForTimeout(300)
      const overflow = await page.evaluate(() =>
        Array.from(
          document.querySelectorAll(
            'html,body,.console-content,.chat-page,.toolbar,.scroll-panel__body,.studio-body,.el-dialog',
          ),
        )
          .filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 2)
          .map((el) => el.className),
      )
      assert.deepEqual(overflow, [], [width, height, overflow].join(' '))
      await shot('render-' + width + '-' + height + '-' + colorScheme)
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ colorScheme: 'light' })
}
async function cycle(row) {
  const path = base + '/chat/drafts/' + row.sid
  await page.goto(path)
  await btn('后台制作').waitFor()
  await btn('后台制作').click()
  await btn('开始制作').waitFor()
  await layout()
  const sent = page.waitForResponse(
    (r) => r.request().method() === 'POST' && r.url().endsWith('/renders'),
  )
  await btn('开始制作').click()
  const response = await sent
  assert.equal(response.status(), 200)
  const job = await response.json()
  await btn('取消制作').waitFor()
  await page.reload()
  await btn('取消制作').waitFor()
  await shot('resumed')
  await page.goto(base + '/tasks')
  const task = page
    .getByRole('row')
    .filter({ hasText: row.title })
    .filter({ hasText: '取消制作' })
    .first()
  await task.waitFor()
  await shot('tasks')
  await task.getByRole('link', { name: '返回对话' }).click()
  await btn('取消制作').waitFor()
  assert.ok(page.url().includes(job.id))
  await btn('取消制作').click()
  await btn('确认取消').click()
  await page.getByText('已取消制作', { exact: true }).waitFor()
  await shot('cancelled')
  console.log('提交、重载、制作目录、返回原对话、取消和十组布局已验证')
}
async function check(key, row) {
  const path = base + '/chat/' + row.work
  await page.goto(path)
  await btn('下载MP4').waitFor()
  await btn('播放短片').click()
  await page.locator('.media-player video').evaluate(async (el) => {
    el.muted = true
    await el.play()
  })
  await page.waitForFunction(
    () => document.querySelector('.media-player video')?.currentTime > 0.2,
  )
  await page.locator('.media-player video').evaluate((el) => el.pause())
  await shot(key + '/play')
  for (const [label, file] of [
    ['下载MP4', 'tour.mp4'],
    ['下载封面', 'cover.png'],
    ['下载ZIP', 'interaction.zip'],
    ['下载源稿', 'interaction.json'],
    ['下载三维漫游', 'viewer.html'],
  ]) {
    const [download] = await Promise.all([
      page.waitForEvent('download'),
      btn(label).click(),
    ])
    assert.ok(
      download.suggestedFilename().endsWith(file.slice(file.lastIndexOf('.'))),
    )
    assert.deepEqual(
      await readFile(await download.path()),
      await readFile(join(out, key, file)),
    )
  }
  await btn('三维漫游').click()
  const frame = page.frameLocator('.player-frame iframe')
  await frame.locator('nav button').first().waitFor()
  assert.equal(
    await page.locator('.player-frame iframe').getAttribute('sandbox'),
    'allow-scripts',
  )
  await frame.locator('nav button').nth(1).click()
  await page.waitForTimeout(1000)
  await shot(key + '/workspace')
  await page.goto(pathToFileURL(join(out, key, 'index.html')).href)
  await page.locator('#play').click()
  await page.waitForFunction(
    () => document.querySelector('video')?.currentTime > 0.1,
  )
  await page.locator('#roam').click()
  await page.locator('#reset').waitFor()
  await page.waitForTimeout(800)
  await shot(key + '/offline')
  console.log(
    key,
    '播放、切换机位、五类同版本文件逐字节核对、离线播放与漫游通过',
  )
}
try {
  await page.goto(base, { waitUntil: 'domcontentloaded' })
  await page.getByLabel('用户名或邮箱').fill('test-director')
  await page.getByLabel('密码', { exact: true }).fill('Synthetic-director-123!')
  await page.getByRole('button', { name: /登录/ }).last().click()
  await page.locator('.mode-card').last().waitFor()
  const runs = JSON.parse(await readFile(join(out, 'runs.json'), 'utf8'))
  const mode = process.env.STUDIO_BROWSER_MODE
  if (mode === 'cycle') await cycle(runs.tide)
  else
    for (const key of ['tide', 'summit'])
      if (mode === 'run' || mode === key) await check(key, runs[key])
  assert.deepEqual(errors, [])
} catch (e) {
  await shot('failure').catch(() => {})
  throw e
} finally {
  await browser.close()
  await server.close()
}
