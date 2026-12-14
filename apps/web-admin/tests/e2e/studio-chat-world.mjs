/** 使用同一临时平台的实际 Flash 会话验收媒体。此步骤本身不发送创作消息。 */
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
  headless: true,
  channel: 'chrome',
  args: [
    '--disable-gpu',
    '--use-gl=angle',
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
  ],
})
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
page.setDefaultNavigationTimeout(120000)
page.setDefaultTimeout(60000)
const errors = []
page.on('pageerror', (e) => {
  errors.push(e.message)
  console.error('脚本错误', e.message.slice(0, 100))
})
page.on('response', (r) => {
  if (r.status() >= 400 && r.url().includes('/studio/chat/'))
    console.error(
      '媒体请求未成功',
      r.status(),
      new URL(r.url()).pathname.split('/').at(-1),
    )
})
async function checkMovie(video) {
  await video.waitFor({ state: 'attached' })
  await video.evaluate(async (el) => {
    el.muted = true
    await el.play()
  })
  await page.waitForFunction(
    () => document.querySelector('.media-player video')?.currentTime > 0.08,
  )
  const info = await video.evaluate((el) => {
    el.pause()
    return [el.videoWidth, el.videoHeight, el.duration, el.currentTime]
  })
  assert.ok(info.every((n) => n > 0))
  console.log('MP4 宽高、时长与播放位置', info)
}
async function waitViewer(frame) {
  await frame.locator('canvas').first().waitFor()
  await frame.locator('nav button').first().waitFor({ timeout: 30000 })
  await page.waitForTimeout(800)
}
async function verify(key) {
  const dir = join(out, key)
  const sid = (await readFile(join(dir, 'session.txt'), 'utf8')).trim()
  const shot = (name) => page.screenshot({ path: join(dir, name + '.png') })
  const button = (name) => page.getByRole('button', { name, exact: true })
  const candidate = (label) =>
    page.locator('.choices button').filter({ hasText: label })
  const frame = page.frameLocator('.player-frame iframe')
  await page.goto(base + '/chat/drafts/' + sid)
  await candidate('互动漫游').last().waitFor({ timeout: 45000 })
  console.log(key, await page.locator('.choices button').allTextContents())
  await candidate('三维场景').last().click()
  await page.locator('.canvas img').waitFor()
  await button('三维漫游').click()
  await waitViewer(frame)
  await shot('studio-scene')
  await candidate('短片').last().click()
  await checkMovie(page.locator('.media-player video'))
  await shot('studio-movie')
  await candidate('互动漫游').last().click()
  await frame.locator('#roam').click()
  await frame.locator('#reset').waitFor()
  await frame.locator('#reset').click()
  await shot('studio-tour')
  await button('三维漫游').click()
  await waitViewer(frame)
  assert.equal(
    await page.locator('.player-frame iframe').getAttribute('sandbox'),
    'allow-scripts',
  )
  assert.ok((await frame.locator('nav button').count()) >= 2)
  await frame.locator('nav button').nth(1).click()
  await page.waitForTimeout(1100)
  await shot('studio-walk')
  for (const [width, height] of [
    [390, 844],
    [1024, 768],
  ]) {
    await page.setViewportSize({ width, height })
    await page.waitForTimeout(400)
    assert.ok(
      await page.evaluate(() =>
        [
          ...document.querySelectorAll(
            'html,.studio-body,.chat-page,.artboard',
          ),
        ].every((el) => el.scrollWidth <= el.clientWidth + 2),
      ),
    )
    await shot('layout-' + width)
  }
  await page.setViewportSize({ width: 1280, height: 720 })
  const work = (await readFile(join(dir, 'work.txt'), 'utf8')).trim()
  await page.goto(base + '/chat/' + work)
  await button('下载三维漫游').waitFor({ timeout: 45000 })
  await frame.locator('#roam').waitFor()
  await button('三维漫游').click()
  await waitViewer(frame)
  await shot('saved-work')
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    button('下载三维漫游').click(),
  ])
  assert.ok(download.suggestedFilename().endsWith('.html'))
  assert.deepEqual(
    await readFile(await download.path()),
    await readFile(join(dir, 'interaction-viewer.html')),
  )
  await page.goto(pathToFileURL(join(dir, 'interaction-viewer.html')).href)
  await waitViewer(page)
  await page.keyboard.press('p')
  await page.keyboard.press('h')
  await page.waitForTimeout(800)
  const hero = await shot('hero')
  await page.keyboard.down('w')
  await page.waitForTimeout(1200)
  await page.keyboard.up('w')
  await page.waitForTimeout(450)
  const forward = await shot('forward')
  assert.ok(!hero.equals(forward), '前进后画面应变化')
  await page.keyboard.press('2')
  await page.waitForTimeout(1200)
  const side = await shot('side')
  assert.ok(!side.equals(hero) && !side.equals(forward), '切换机位应变化')
  await page.goto(pathToFileURL(join(dir, 'interaction-page.html')).href)
  await page.locator('#play').click()
  await page.waitForFunction(
    () => document.querySelector('video')?.currentTime > 0.05,
  )
  await page.locator('#roam').click()
  await page.locator('#reset').waitFor()
  await shot('offline')
  await page.setViewportSize({ width: 1440, height: 900 })
  console.log(key, '已核对三维、短片、离线巡游与独立漫游')
}
try {
  await page.goto(base, { waitUntil: 'domcontentloaded' })
  await page.getByLabel('用户名或邮箱').fill('test-director')
  await page.getByLabel('密码', { exact: true }).fill('Synthetic-director-123!')
  await page.getByRole('button', { name: /登录/ }).last().click()
  await page.locator('.mode-card').last().waitFor({ timeout: 35000 })
  for (const key of ['tide', 'summit']) {
    if (
      !['tide', 'summit'].includes(process.env.STUDIO_BROWSER_MODE) ||
      key === process.env.STUDIO_BROWSER_MODE
    )
      await verify(key)
  }
  assert.deepEqual(errors, [])
} catch (error) {
  await page
    .screenshot({ path: join(out, 'world-failure.png') })
    .catch(() => {})
  throw error
} finally {
  await browser.close()
  await server.close()
}
