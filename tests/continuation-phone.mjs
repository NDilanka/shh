import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {join} from 'node:path';
import {mkdirSync,readFileSync} from 'node:fs';
import {fixture,clean,read,origin,until,exists,write} from './harness.mjs';
import {setup} from './continuation.mjs';

const {chromium}=createRequire(import.meta.url)('playwright-core');
const root=fixture();
const browser=await chromium.launch({
  headless:true,executablePath:process.env.CHROMIUM || '/usr/bin/chromium',
  env:{...process.env,HOME:root,XDG_CONFIG_HOME:join(root,'config'),XDG_CACHE_HOME:join(root,'cache')},
});
async function capture(page,file){
  await page.evaluate(()=>document.fonts.ready);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  if(process.env.SHH_EVIDENCE)await page.screenshot({path:join(process.env.SHH_EVIDENCE,file+'.png'),fullPage:true});
}
async function test(kind){
  const t=await setup(kind);
  const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:'dark'});
  try{
    const page=await ctx.newPage();
    page.setDefaultTimeout(7500);
    const button=act=>page.locator(`[data-action=${act}]`);
    const submissions=[];
    page.on('request',req=>{
      if(req.url()===origin+'/api'&&req.postData()?.startsWith('A1!'))submissions.push(req.postData().split('|')[1]);
    });
    try{await page.goto(origin+'/#'+read(t.job,'identity')+'.'+read(t.job,'invite'))}
    catch{throw Error('Could not open private invitation')}
    await button('question').click();
    assert.equal(await page.locator('.command code').innerText(),t.command);
    await button('approve').click();
    await page.getByText('Command completed',{exact:true}).waitFor();
    await until(()=>exists(t.job,'next/question'));
    assert.equal(t.alive(),0);
    await button('home').click();
    await button('question').click();
    await page.getByRole('heading',{name:'Run on this version?'}).waitFor();
    assert.equal(await button('approve').count(),0);
    assert.equal(submissions.length,1);
    assert(!exists(t.job,'next/decision'));
    const overview=page.locator('.inputs');
    const details=page.locator('details');
    const picks=overview.locator('.pick');
    const shown=overview.locator('.hunk:visible');
    const review=button('recognize');
    assert(!(await page.locator('main').innerText()).includes(t.expected));
    if(kind==='binary'||kind==='complex'){
      await page.getByText('Read only',{exact:true}).waitFor();
      await page.getByText(/too large/).waitFor();
      assert.equal(await review.count(),0);
      assert.equal(await button('deny').count(),0);
      assert.equal(await picks.count(),0);
      if(kind==='complex'){
        await details.locator('summary').click();
        assert.equal(await details.locator('.file code').first().textContent(),JSON.stringify('old\n'.repeat(520)));
      }
      assert.equal(t.actions(),kind==='binary'?0:1);
    }else{
      const original=readFileSync(join(t.source,'notes.txt'),'utf8');
      if(kind==='multi'){
        await page.getByText('3 files changed').waitFor();
        assert.equal(await picks.count(),3);
        assert.match(await picks.nth(0).innerText(),/config\.ini[\s\S]*\+1 −1/);
        assert.match(await picks.nth(1).innerText(),/notes\.txt[\s\S]*0600 → 0700/);
        assert.match(await picks.nth(2).innerText(),/obsolete\.txt[\s\S]*Deleted/);
        assert.deepEqual(await shown.locator('code').allTextContents(),
          ['  [worker]','  queue = tests','− workers = 2','+ workers = 4','  retry = off']);
        assert(await shown.evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight&&scrollY===0));
        await capture(page,'second-review');
        assert(await review.isDisabled());
        await picks.nth(1).click();
        await shown.getByText('+ step',{exact:true}).waitFor();
        assert(await review.isDisabled());
        await picks.nth(2).click();
        await shown.getByText('− Old steps',{exact:true}).waitFor();
      }else if(kind==='unchanged'){
        await page.getByText('No files changed since your last approval.').waitFor();
        assert.equal(await picks.count(),0);
      }else{
        await shown.getByText('+ step',{exact:true}).waitFor();
      }
      assert(await review.isEnabled());
      await details.locator('summary').click();
      assert.equal(await details.getByText(t.expected,{exact:true}).count(),kind==='unchanged'?2:1);
      await details.getByText(/Generation 2/).waitFor();
      await details.getByText(/Output limit/).waitFor();
      if(kind!=='unchanged'){
        const data=await details.locator('.file').filter({hasText:'notes.txt'}).locator('code').allTextContents();
        assert.deepEqual(data,[JSON.stringify(original),JSON.stringify(original+'step\n')]);
      }
      await details.locator('summary').click();
      assert.equal(t.actions(),1);
      await review.click();
      await button('approve').waitFor();
      assert.equal(submissions.length,1);
      await button('home').click();
      await button('question').click();
      await review.waitFor();
      assert.equal(await button('approve').count(),0);
      if(kind==='multi'){
        assert(await review.isDisabled());
        await picks.nth(1).click();
        await picks.nth(2).click();
      }
      await review.click();
      if(kind==='deny'||kind==='change'){
        if(kind==='change'){
          const other=join(t.job,'new-generation');
          mkdirSync(other,{mode:0o700});
          write(other,'notes.txt','New work');
          assert.equal(t.cli('--update','2',other),'ok 3');
        }
        await button(kind==='deny'?'deny':'approve').click();
        await page.getByText(kind==='deny'?'Request denied':'The work changed',{exact:true}).waitFor();
        await page.getByText('Signed receipt verified',{exact:true}).waitFor();
        assert.equal(t.actions(),1);
        assert.equal(submissions.length,2);
        assert(!exists(t.job,'next/accepted'));
        console.log(kind,'verified, no second run');
        return;
      }
      await button('approve').click();
      await page.getByText('Command completed',{exact:true}).waitFor();
      await page.getByText('File changes',{exact:true}).waitFor();
      await page.getByText('Command result',{exact:true}).waitFor();
      await page.getByText(/Test counts not verified/).waitFor();
      assert.equal(t.actions(),2);
      assert.equal(submissions.length,2);
      assert.notEqual(submissions[0],submissions[1]);
      await capture(page,'second-result');
    }
    console.log(kind,'verified, separate review and receipts');
  }finally{await ctx.close();await t.finish()}
}
try{
  await test('approve');
  await test('multi');
  await test('unchanged');
  await test('complex');
  await test('binary');
  await test('deny');
  await test('change');
}finally{await browser.close();await clean(root)}
