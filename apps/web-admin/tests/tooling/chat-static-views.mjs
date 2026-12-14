import assert from 'node:assert/strict'
import { resolve, join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { chromium } from '@playwright/test'

const out = process.env.WEB_ADMIN_VALIDATION_DIR
const [source, prefix = 'view'] = process.argv.slice(2)
const browser = await chromium.launch({
  channel: 'chrome',
  headless: true,
  chromiumSandbox: true,
  args: [
    '--disable-gpu',
    '--disable-background-networking',
    '--use-gl=angle',
    '--use-angle=swiftshader',
    '--enable-unsafe-swiftshader',
  ],
})
try {
  const page = await browser.newPage({
    viewport: { width: 1600, height: 900 },
    offline: true,
    serviceWorkers: 'block',
    reducedMotion: 'reduce',
  })
  const errors = []
  page.on('pageerror', (e) => errors.push(e.message))
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(m.text().slice(0, 175))
  })
  await page.goto(pathToFileURL(resolve(out, source)).href)
  const shot = async (name) => {
    await page.waitForTimeout(900)
    const bytes = await page.screenshot({
      path: join(out, prefix + '-' + name + '.png'),
      timeout: 60000,
    })
    console.log(name, bytes.length, errors)
    assert.ok(bytes.length > 15000)
    return bytes
  }
  await shot('viewer')
  await page.keyboard.press('h')
  const main = await shot('front')
  const count = await page.locator('nav [aria-pressed]').count()
  for (let i = 2; i <= Math.min(count, 5); i++) {
    await page.keyboard.press(String(i))
    assert.ok(!main.equals(await shot('cam' + i)))
  }
  await page.keyboard.press('1')
  await page.mouse.move(808, 426)
  await page.mouse.wheel(0, -250)
  await page.mouse.down()
  await page.mouse.move(761, 403, { steps: 6 })
  await page.mouse.up()
  assert.ok(!main.equals(await shot('move')))
  assert.deepEqual(errors, [])
} finally {
  await browser.close()
}
