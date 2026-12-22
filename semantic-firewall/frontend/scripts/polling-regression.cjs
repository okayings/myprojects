const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright')
const assert = require('node:assert/strict')
const base = process.env.FIREWALL_URL || 'http://127.0.0.1:17821'
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))

;(async () => {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe', args: ['--no-sandbox'] })
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
    page.setDefaultTimeout(20000)
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.goto(base + '/#/login')
    await page.getByRole('button', { name: '填入演示账号' }).click()
    await page.getByRole('button', { name: '登录', exact: true }).click()
    await page.getByRole('heading', { name: '综合分析' }).waitFor()
    let requests = 0
    let active = 0
    let maxActive = 0
    const queries = []
    await page.route('**/api/log/list?*', async route => {
      requests++
      active++
      maxActive = Math.max(maxActive, active)
      queries.push(new URL(route.request().url()).searchParams.get('logName'))
      await delay(5800)
      try {
        const response = await route.fetch()
        await route.fulfill({ response })
      } catch (error) {
        // A request may have been cancelled when the component was destroyed.
      } finally {
        active--
      }
    })
    await page.locator('.sidebar-container').getByText('日志审计', { exact: true }).click()
    await page.getByRole('heading', { name: '日志审计' }).waitFor()
    for (let i = 0; i < 100 && requests === 0; i++) await delay(50)
    assert.equal(requests, 1)
    await page.getByPlaceholder('搜索 SQL 文本').fill('SELECT')
    await page.getByRole('button', { name: '查询', exact: true }).click()
    await page.getByPlaceholder('搜索 SQL 文本').fill('SLEEP')
    await page.getByRole('button', { name: '查询', exact: true }).click()
    await delay(5200)
    assert.equal(requests, 1, 'A new log request overlapped the slow first request')
    for (let i = 0; i < 140 && requests < 2; i++) await delay(50)
    assert.equal(queries[1], 'SLEEP', 'Latest query did not win')
    await page.locator('.el-table__body-wrapper .sql-text').first().waitFor({ timeout: 15000 })
    const items = await page.locator('.el-table__body-wrapper .sql-text').allTextContents()
    assert(items.length > 0 && items.every(item => item.includes('SLEEP')), 'A stale response replaced the most recent filter')
    assert.equal(maxActive, 1)
    console.log('PASS slow query (5.8s), latest-filter queue, maximum in-flight request count:', maxActive)

    await page.evaluate(() => {
      window.__testHidden = true
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__testHidden })
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await delay(150)
    const hiddenRequests = requests
    await delay(5300)
    assert.equal(requests, hiddenRequests, 'Hidden page continued polling')
    await page.evaluate(() => {
      window.__testHidden = false
      document.dispatchEvent(new Event('visibilitychange'))
    })
    for (let i = 0; i < 100 && requests === hiddenRequests; i++) await delay(50)
    assert(requests > hiddenRequests, 'No refresh after page visibility returned')
    console.log('PASS visibility pause and resume')
    await page.locator('.sidebar-container').getByText('规则管理', { exact: true }).click()
    await page.getByRole('heading', { name: '规则管理' }).waitFor()
    const departedRequests = requests
    await delay(11500)
    assert.equal(requests, departedRequests, 'Polling continued after leaving the log page')
    assert.deepEqual(errors, [])
    console.log('PASS no further log polling after unmount, no uncaught errors')
  } finally { await browser.close() }
})().catch(error => { console.error(error); process.exitCode = 1 })
