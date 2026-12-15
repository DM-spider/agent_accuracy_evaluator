const { chromium } = require('playwright');
const path = require('path');

(async () => {
  if (!process.env.LIVE_SMOKE_RUN) throw new Error('LIVE_SMOKE_RUN is required');
  const browser = await chromium.launch({headless: true, channel: 'chrome'});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const port = Number(process.env.UI_PORT || 8765);
    const caseId = encodeURIComponent(process.env.UI_CASE_ID || 'CX04');
    const out = process.env.UI_OUTPUT || 'runtime';
    const baseUrl = process.env.LIVE_SMOKE_BASE_URL || `http://127.0.0.1:${port}`;
    const url = `${baseUrl}/runs/${encodeURIComponent(process.env.LIVE_SMOKE_RUN)}/cases/${caseId}`;
    page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()); });
    page.on('response', response => { if (response.status() >= 400) errors.push(response.status()); });
    page.on('request', req => {
      if (req.method() === 'POST' && !req.url().endsWith('/sql-recheck')) errors.push('Unexpected POST');
    });
    await page.goto(url);
    const table = page.locator('#evidence .pane').nth(1).locator('table');
    await table.waitFor();
    if (await table.locator('tr').count() !== 14) throw new Error('SQL rows missing');
    await page.screenshot({path: path.resolve(out, 'ui-sql-recheck-desktop.png'), clip: {x:0,y:0,width:1440,height:900}});
    await page.locator('[data-tab=tech]').click();
    if (!(await page.locator('#sql-recheck-query').textContent()).includes('202607')) throw new Error('Bound SQL missing');
    await page.locator('#sql-recheck-submit').click();
    await page.waitForFunction(() => document.querySelector('#sql-recheck-status').textContent.includes('已补查 13 行'));
    await page.reload();
    await page.locator('[data-tab=tech]').click();
    if (!(await page.locator('#sql-recheck-query').inputValue()).includes('202607')) throw new Error('Bound SQL missing after reload');
    await page.setViewportSize({width: 390, height: 844});
    if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw new Error('Mobile overflow');
    await page.locator('#sql-recheck-status').scrollIntoViewIfNeeded();
    await page.screenshot({path: path.resolve(out, 'ui-sql-recheck-mobile.png'), clip: {x:0,y:0,width:390,height:750}});
    if (errors.length) throw new Error(errors.join('\n'));
    console.log('SQL recheck UI passed: real 13 rows, no Agent request, bound SQL retained after reload, desktop/mobile');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
