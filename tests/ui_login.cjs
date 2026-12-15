// Start python -m tests.ui_login_fixture first. Only synthetic accounts on this fixture.
// 改造后的信息架构：平台登录在顶栏胶囊滑出的连接抽屉中；发起测评为三步分步流程；首页按模式 Tab 筛选历史批次。
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const base = 'http://127.0.0.1:18764';
const output = process.env.UI_OUTPUT;
if (output) fs.mkdirSync(output, {recursive:true});

(async () => {
  assert.deepEqual(await (await fetch(base+'/fixture')).json(), {mock:true});
  const browser = await chromium.launch({headless:true, channel:'chrome'});
  try {
    const openConnector = async (page, slot = 'primary') => {
      await page.click(`[data-connector-slot=${slot}]`);
      await page.locator('#connector-drawer.open').waitFor();
    };
    const closeConnector = async page => {
      await page.click('#connector-close');
      await page.locator('#connector-drawer.open').waitFor({state:'detached'}).catch(() => {});
    };

    for (const mode of ['secondary','primary','dual_agent','report']) {
      const context = await browser.newContext();
      const page = await context.newPage();
      page.setDefaultTimeout(6000);
      // The unit-test upstream returns only a PNG signature. Mask it in evidence.
      await page.route('**/api/platform/auth/captcha?*', async route => {
        const response = await route.fetch();
        const data = await response.json();
        data.image = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="120" height="36"><rect width="120" height="36" fill="#eee"/><text x="10" y="23">模拟验证码</text></svg>');
        await route.fulfill({response, json:data});
      });
      const errors = [], captchas = [], sessions = [], runs = [];
      let pending = 0;
      page.on('pageerror', e => errors.push(e.message));
      page.on('console', m => { if (m.type()==='error') errors.push(m.text()); });
      page.on('response', r => { if (r.status() >= 400) errors.push(r.status()+' '+new URL(r.url()).pathname); });
      page.on('requestfailed', r => errors.push(new URL(r.url()).pathname));
      page.on('request', r => {
        const u = new URL(r.url());
        if (u.protocol !== 'data:' && u.origin !== base) errors.push('external');
        if (u.pathname.endsWith('/captcha')) captchas.push(u.searchParams.get('slot'));
        if (r.method() !== 'POST') return;
        if (u.pathname.endsWith('/sessions')) {
          if (pending++) errors.push('parallel creation');
          sessions.push(r.postDataJSON());
        }
        if (u.pathname === '/api/runs') runs.push(r.postDataJSON());
      });
      page.on('requestfinished', r => {if (new URL(r.url()).pathname.endsWith('/sessions')) pending--;});
      const shot = async name => {
        for (const width of [1440,768,390]) {
          await page.setViewportSize({width,height:width===390?844:960});
          const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
          assert.equal(overflow,0,name+' '+width);
          if (output) {
            // Avoid compositing repeated tiles on short headless displays.
            await page.evaluate(() => window.scrollTo(0,0));
            await page.screenshot({path:output+'/'+name+'-'+width+'.png', clip:{x:0,y:0,width,height:width===390?750:860}, maskColor:'#d6e2e3', mask:[page.locator('.platform-referer:visible, .platform-login input:not([type=checkbox]):visible')]});
          }
        }
      };
      const login = async b => {
        const suffix = b ? '-secondary' : '';
        assert.equal(await page.isChecked('#workbench-remember'+suffix),false);
        await page.fill('#workbench-account'+suffix,b?'13900000002':'13800000001');
        await page.fill('#workbench-password'+suffix,'fixture');
        await page.fill('#workbench-vcode'+suffix,'8888');
        await page.press('#workbench-vcode'+suffix,'Enter');
        await page.waitForSelector('#workbench-logout'+suffix,{timeout:1500}).catch(async () => {throw Error(await page.textContent('#platform-error'+suffix)+' '+errors);});
      };
      const pickModeTab = async m => {
        await page.click(`.home-tabs [data-home-tab=${m}]`);
      };

      await page.goto(base);
      await page.waitForSelector('#connector-drawer .platform-card', {state:'attached'});
      await page.waitForTimeout(200);
      // 抽屉未打开时不发验证码；打开连接抽屉后才拉取验证码。
      assert.deepEqual(captchas,[]);
      await openConnector(page, 'primary');
      await page.waitForSelector('#workbench-captcha[src]');
      assert.deepEqual(captchas,['primary']);
      assert.equal(await page.locator('.platform-card:visible').count(),1);
      if (mode==='primary') await shot('login');
      if (mode==='secondary') {
        await page.click('#connector-slot-switch [data-single-slot=secondary]');
        await page.waitForSelector('#workbench-captcha-secondary[src]');
        assert.deepEqual(captchas,['primary','secondary']);
        assert.equal(await page.locator('.platform-card:visible').count(),1);
        await login(true);
        await page.waitForFunction(() => document.querySelector('#platform-template-secondary').options.length===2);
        await page.selectOption('#platform-template-secondary','tpl1');
        await page.waitForFunction(() => document.querySelector('#agent-name').value==='模拟模板');
        await closeConnector(page);
        await pickModeTab('report');
        await pickModeTab('sql_benchmark');
        await openConnector(page, 'primary');
        assert.equal(await page.isVisible('#platform-card-secondary'),true);
      } else {
        if (mode==='dual_agent') {
          await closeConnector(page);
          await pickModeTab('dual_agent');
          await openConnector(page, 'primary');
          assert.equal(await page.locator('.platform-card:visible').count(),2);
          await login(true);
        }
        if (mode==='report') {
          await closeConnector(page);
          await pickModeTab('report');
          await openConnector(page, 'primary');
        }
        await login(false);
      }
      await closeConnector(page);
      await page.click('#new-run');
      await page.locator('#wizard.show').waitFor();
      // 步骤 1：模式与平台就绪检查 → 下一步
      if (mode === 'dual_agent' || mode === 'report' || mode === 'secondary') {
        const expected = mode === 'dual_agent' ? 'dual_agent' : (mode === 'report' ? 'report' : 'sql_benchmark');
        await page.click(`#wizard [data-run-mode=${expected}]`);
      }
      await page.click('#wizard-next'); // → 步骤 2：题目范围
      if (mode!=='report') {
        await page.selectOption('#scope','custom');
        await page.fill('#case-ids','CX-001');
      } else {
        await page.click('[data-report-select=none]');
        await page.locator('#report-case-options input').first().check();
      }
      assert.equal(sessions.length,0);
      await shot(mode);
      if (mode==='primary') {
        // 指定题号校验发生在确认时：先填不存在的题号，确认应报错且不建会话
        await page.fill('#case-ids','CX04');
        await page.click('#confirm');
        await page.getByText('题号必须存在且不能重复').waitFor();
        assert.equal(sessions.length,0);
        await page.fill('#case-ids','CX-001');
      }
      await page.click('#wizard-next'); // → 步骤 3：命名与确认
      await page.locator('[data-wizard-step="3"]').waitFor();
      if (mode==='secondary') {
        const other = await page.context().newPage();
        await other.goto(base);
        await other.click('[data-connector-slot=primary]');
        await other.click('#connector-slot-switch [data-single-slot=secondary]');
        await other.waitForFunction(() => document.querySelector('#platform-template-secondary').value==='tpl1');
        await other.selectOption('#platform-template-secondary','');
        await other.waitForFunction(() => document.querySelector('#agent-name').value==='通用工作空间（B）');
        await other.close();
        await page.click('#confirm');
        await page.getByText(/账号、模板或会话状态已变化/).waitFor();
        assert.equal(sessions.length,0);
        assert.equal(runs.length,0);
        await page.click('#cancel');
        await other.close().catch(() => {});
        // 重新打开连接抽屉恢复模板
        await page.click('[data-connector-slot=primary]');
        await page.click('#connector-slot-switch [data-single-slot=secondary]');
        await page.selectOption('#platform-template-secondary','tpl1');
        await page.waitForFunction(() => document.querySelector('#agent-name').value==='模拟模板');
        await page.click('#connector-close');
        await page.click('#new-run');
        await page.locator('[data-wizard-step="1"]').waitFor();
        await page.click('#wizard-next');
        await page.locator('#case-ids').waitFor();
        await page.fill('#case-ids','CX-001');
      }
      await page.evaluate(() => { document.querySelector('#confirm').click(); document.querySelector('#confirm').click(); });
      await page.waitForURL('**/runs/*').catch(async e=>{throw Error((await page.textContent('#start-error'))||e.message);});
      assert.deepEqual(sessions.map(s=>s.slot),mode==='dual_agent'?['primary','secondary']:[mode==='report'?'primary':mode]);
      assert.equal(runs.length,1);
      assert.equal(runs[0].session_ref,sessions[0].request_id);
      if (mode==='dual_agent') assert.equal(runs[0].secondary_session_ref,sessions[1].request_id);
      else assert.equal(runs[0].platform_slot,mode==='report'?'primary':mode);
      if (mode==='secondary') {
        assert.equal(runs[0].template_id,'tpl1');
        assert.equal(runs[0].secondary_session_ref,undefined);
        await page.waitForSelector('#case-table .empty');
        assert.match(await page.textContent('#case-table'),/首道题目|准备题目/);
        await page.fill('#q','无匹配');
        await page.getByText('没有符合筛选的题目。').waitFor();
        await page.fill('#q','');
        await shot('running');
      }
      await page.waitForSelector('#case-table tbody tr');
      await page.waitForSelector('#run-progress',{state:'hidden'});
      if (mode==='secondary' && output) fs.writeFileSync(output+'/mock-run',new URL(page.url()).pathname.split('/').pop());
      await page.goto(base);
      await page.waitForSelector('#run-list tr.clickable');
      if (mode==='report') await shot('history');
      assert.deepEqual(errors,[]);
      console.log('PASS',mode,sessions.length,'sessions, one run, clean console/network');
      await context.close();
    }

    const overview = await browser.newPage();
    overview.setDefaultTimeout(5000);
    let status = 'PENDING';
    await overview.route('**/api/runs/demo**', route => {
      const path = new URL(route.request().url()).pathname;
      const json = path.endsWith('/cases') ? {cases:[]} : path.endsWith('/progress')
        ? {total:1, done:0, current_question:'<b>测试</b>'}
        : {run_id:'demo', status};
      return route.fulfill({json});
    });
    await overview.goto(base+'/runs/demo');
    await overview.getByText(/正在准备题目/).waitFor();
    status = 'RUNNING';
    await overview.getByText(/正在执行首道题目/).waitFor();
    assert.match(await overview.textContent('.progress-question'), /<b>测试<\/b>/);
    assert.equal(await overview.locator('.progress-question b').count(),0);
    status = 'COMPLETED';
    await overview.getByText(/本批次没有题目结果/).waitFor();
    await overview.close();
    console.log('PASS pending, running, escaped question and terminal empty state');

    const disabled = await browser.newPage();
    await disabled.addInitScript(() => localStorage.setItem('evaluator.runMode','report'));
    let captchaCount = 0;
    disabled.on('request', req => {if (req.url().includes('/captcha')) captchaCount++;});
    await disabled.route('**/api/platform/status*', route => route.fulfill({json:{
      enabled:false, password_login_available:false, pending_sessions:[], active:false
    }}));
    await disabled.goto(base);
    await disabled.click('#new-run');
    await disabled.locator('#wizard.show').waitFor();
    // 平台禁用时报告模式不可选，默认回退到 SQL 核验；不拉验证码
    assert.equal(await disabled.isDisabled('#wizard [data-run-mode=report]'),true);
    await disabled.click('#wizard-next');
    assert.equal(await disabled.inputValue('#scope'),'sequential10');
    assert.equal(captchaCount,0);
    await disabled.close();
    console.log('PASS disabled platform, stale report preference, no captcha');

    // Simulate a lost response after B was created. Only an explicit retry may resume.
    const retry = await browser.newPage();
    retry.setDefaultTimeout(5000);
    const slots = [], submissions = [];
    await retry.route('**/api/platform/status*', async route => {
      const response = await route.fetch();
      const data = await response.json();
      for (const slot of Object.values(data.slots)) {
        slot.saved_account = {selected_template_id:'', selected_template_name:''};
        slot.connected = true;
        slot.supports_template_selection = false;
        const ref = new URL(route.request().url()).searchParams.get(slot.slot==='primary'?'session_ref':'secondary_session_ref');
        if (ref) slot.selected_session = {ref};
      }
      await route.fulfill({response,json:data});
    });
    await retry.route('**/api/platform/sessions', async route => {
      const body = route.request().postDataJSON();
      slots.push(body);
      if (slots.length===2) return route.abort('failed');
      await route.fulfill({json:{ref:body.request_id}});
    });
    await retry.route('**/api/runs', async route => {
      if (route.request().method()==='GET') return route.continue();
      submissions.push(route.request().postDataJSON());
      await route.abort('failed');
    });
    await retry.goto(base);
    await retry.click('[data-home-tab=dual_agent]');
    await retry.click('#new-run');
    await retry.locator('#wizard.show').waitFor();
    await retry.click('#wizard [data-run-mode=dual_agent]');
    await retry.click('#wizard-next');
    await retry.selectOption('#scope','adhoc');
    await retry.fill('#adhoc-text','模拟题');
    await retry.click('#wizard-next');
    await retry.click('#confirm');
    await retry.waitForSelector('#start-error:not(:empty)');
    assert.deepEqual(slots.map(x=>x.slot),['primary','secondary']);
    assert.equal(submissions.length,0);
    await retry.click('#confirm');
    await retry.getByText(/启动结果未知/).waitFor();
    assert.deepEqual(slots.map(x=>x.slot),['primary','secondary','secondary']);
    assert.equal(slots[1].request_id,slots[2].request_id);
    assert.equal(submissions.length,1);
    assert.equal(submissions[0].session_ref,slots[0].request_id);
    assert.equal(submissions[0].secondary_template_id,'');
    console.log('PASS intentional B response loss and unknown run result, no automatic retries');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
