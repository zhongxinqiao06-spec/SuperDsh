/** 仅使用本机临时平台及合成创作者。检查办公模式切换、文件与历史重进。 */
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { resolve, join } from 'node:path'
import { chromium } from '@playwright/test'
import { createServer } from 'vite'

assert.equal(process.env.WEB_ADMIN_API_ORIGIN, 'http://127.0.0.1:18092')
assert.equal(process.env.WEB_ADMIN_FRONTED_PORT, '5186')
const out = process.env.WEB_ADMIN_VALIDATION_DIR
const base = 'http://localhost:5186/#/office'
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
  if (r.status() >= 400 && r.url().includes('/office/'))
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
            'html,body,.console-content,.chat-page,.toolbar,.scroll-panel__body,.composer,.creation-switch,.el-dialog',
          ),
        )
          .filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 2)
          .map((el) => el.className),
      )
      assert.deepEqual(overflow, [], [width, height, overflow].join(' '))
      await shot('office-' + width + '-' + height + '-' + colorScheme)
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.emulateMedia({ colorScheme: 'light' })
}
try {
  await page.goto(base)
  await page.getByLabel('用户名或邮箱').fill('testadmin')
  await page.getByLabel('密码', { exact: true }).fill('Synthetic-password-123!')
  await page.getByRole('button', { name: /登录/ }).last().click()
  const mode=page.getByRole('radio',{name:'对话创作'})
  await mode.waitFor({state:'attached',timeout:15000})
  const input=page.getByLabel('任务草稿')
  await input.fill('给管理层做年度经营复盘，按区域量化收入、毛利与达成率，提供可编辑图表和数据来源。')
  await page.getByText('对话创作',{exact:true}).first().click()
  assert.ok(await mode.isChecked())
  await layout()
  await page.getByText('普通对话',{exact:true}).first().click()
  assert.ok(!(await mode.isChecked()))
  assert.ok((await input.inputValue()).includes('达成率'))
  const sid=(await readFile(join(out,'brief','session.txt'),'utf8')).trim()
  await page.goto('http://localhost:5186/#/workspace/session/'+sid)
  await page.locator('.creation-summary').waitFor({timeout:15000})
  await page.waitForTimeout(850)
  assert.equal(await page.getByLabel('会话智能体',{exact:true}).count(),0)
  await shot('office-reopen')
  assert.deepEqual(errors,[])
  console.log('办公创作入口、保留草稿、10 组视口、独立会话重进通过')
}catch(e){
  await shot('office-failure')
  console.error(errors)
  throw e
}finally{
  await browser.close()
  await server.close()
}
