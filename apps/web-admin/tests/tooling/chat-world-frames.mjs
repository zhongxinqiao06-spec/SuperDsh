// 仅用于离线验收。标准输入为基础层生成的封闭绘制页，输出为按序写入的无损帧。
import assert from 'node:assert/strict'
import { writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { chromium } from 'playwright'

const [folder, count] = process.argv.slice(2)
const frames = Number(count)
assert.ok(folder && Number.isInteger(frames) && frames > 0 && frames <= 360)
const chunks = []
for await (const chunk of process.stdin) chunks.push(chunk)
const html = Buffer.concat(chunks).toString('utf8')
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
  const context = await browser.newContext({
    offline: true,
    serviceWorkers: 'block',
  })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (item) => {
    if (item.type() === 'error') errors.push(item.text().slice(0, 150))
  })
  await page.setContent(html)
  assert.deepEqual(errors, [])
  for (let i = 0; i < frames; i++) {
    const url = await page.evaluate((index) => window.drawFrame(index), i)
    const prefix = 'data:image/png;base64,'
    assert.ok(url.startsWith(prefix))
    await writeFile(
      join(folder, i + '.png'),
      Buffer.from(url.slice(prefix.length), 'base64'),
      {
        flag: 'wx',
      },
    )
  }
  assert.deepEqual(errors, [])
  await context.close()
} finally {
  await browser.close()
}
