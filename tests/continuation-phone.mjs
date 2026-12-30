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
  const t=await setup(kind==='deny'?'many-lines':kind);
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
    assert.equal(submissions.length,1);
    assert(!exists(t.job,'next/decision'));
    const overview=page.locator('.inputs');
    const details=page.locator('article.details > details');
    const picks=overview.getByRole('link');
    const approve=button('approve');
    const deny=button('deny');
    const end=page.getByText('End of changes',{exact:true});
    const front=()=>deny.evaluate(el=>{
      const r=el.getBoundingClientRect();
      return scrollY===0&&r.top>=0&&r.bottom<=innerHeight&&el===document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
    });
    const denyOrStale=async()=>{
      await page.getByText(kind==='deny'?'Request denied':'The work changed',{exact:true}).waitFor();
      await page.getByText('Signed receipt verified',{exact:true}).waitFor();
      assert.equal(t.actions(),1);
      assert.equal(submissions.length,2);
      assert(!exists(t.job,'next/accepted'));
      console.log(kind,'verified, no second run');
    };
    assert(!(await page.locator('main').innerText()).includes(t.expected));
    if(['binary','complex','long'].includes(kind)){
      await page.getByText('Read only',{exact:true}).waitFor();
      await page.getByText(kind==='binary'?/contains binary data/:/too large/).waitFor();
      assert.equal(await approve.count(),0);
      assert.equal(await deny.count(),0);
      assert.equal(await picks.count(),0);
      if(kind==='complex'){
        await details.locator('summary').click();
        assert.equal(await details.locator('.file code').first().textContent(),JSON.stringify('old\n'.repeat(520)));
      }
      assert.equal(t.actions(),kind==='complex'?1:0);
    }else{
      assert(await front());
      const original=readFileSync(join(t.source,'notes.txt'),'utf8');
      if(kind==='multi'){
        await page.getByText('3 files changed').waitFor();
        assert.equal(await picks.count(),3);
        assert.match(await picks.nth(0).innerText(),/config\.ini[\s\S]*\+1 −1/);
        assert.match(await picks.nth(1).innerText(),/notes\.txt[\s\S]*Permissions/);
        assert.match(await picks.nth(2).innerText(),/obsolete\.txt[\s\S]*Deleted/);
        assert.deepEqual(await overview.locator('.hunk').first().locator('code').allTextContents(),
          ['  [worker]','  queue = tests','− workers = 2','+ workers = 4','  retry = off']);
        assert(await overview.locator('.hunk').first().evaluate(el=>el.getBoundingClientRect().bottom<=document.querySelector('.review-bar').getBoundingClientRect().top&&scrollY===0));
        await page.getByText('Owner: now executable').waitFor();
        assert(!(await overview.innerText()).includes('0700'));
        await capture(page,'second-review');
      }else if(kind==='unchanged'){
        await page.getByText('No files changed since your last approval.').waitFor();
        assert.equal(await picks.count(),0);
        assert(await approve.isEnabled());
      }else if(kind==='many'){
        assert.equal(await picks.count(),5);
        await overview.getByText('15 more files',{exact:true}).click();
        assert.equal(await picks.count(),20);
        await page.locator('main h1').focus();
        assert.equal(await overview.getByRole('heading',{level:3}).count(),20);
        const tree=await overview.ariaSnapshot();
        assert(tree.includes('navigation "Changed files"')&&tree.includes('heading "file-19.txt"')&&tree.includes('End of changes'));
        assert((await page.locator('.review-bar').ariaSnapshot()).includes('button "Approve once" [disabled]'));
        await page.keyboard.press('Tab');
        assert.equal(await page.locator(':focus').getAttribute('href'),'#edit0');
        await page.keyboard.press('Enter');
        assert.equal(await page.locator(':focus').innerText(),'file-01.txt');
        assert(await approve.isDisabled());
        // Tab through the review to the end without a pointer.
        for(let i=0;i<25&&!(await end.evaluate(el=>el===document.activeElement));i++)await page.keyboard.press('Tab');
        assert(await end.evaluate(el=>el===document.activeElement));
        await page.getByRole('status').getByText('Ready to approve').waitFor();
        assert(!(await page.locator('.review-bar').ariaSnapshot()).includes('[disabled]'));
      }else if(kind==='many-lines'||kind==='deny'){
        assert.equal(await overview.locator('.hunk code').count(),601);
        assert(await approve.isDisabled());
        if(kind!=='deny'){
          await picks.first().click();
          assert(await approve.isDisabled());
          await page.keyboard.press('PageDown');
          assert(await approve.isDisabled());
        }
      }else{
        await overview.getByText('+ step',{exact:true}).waitFor();
      }
      if(kind==='deny'){
        assert(await approve.isDisabled());
        await deny.click();
        await denyOrStale();
        return;
      }
      if(kind==='multi'){
        assert(await approve.isDisabled());
        await picks.nth(1).click();
        assert.equal(await page.locator(':focus').innerText(),'notes.txt');
        assert(!exists(t.job,'next/decision'));
      }
      if(kind!=='unchanged'&&kind!=='many'){
        await end.scrollIntoViewIfNeeded();
        await page.getByRole('status').getByText('Ready to approve').waitFor();
      }
      assert(await approve.isEnabled());
      await details.locator('summary').click();
      assert.equal(await details.getByText(t.expected,{exact:true}).count(),kind==='unchanged'?2:1);
      await details.getByText(/Generation 2/).waitFor();
      await details.getByText(/Output limit/).waitFor();
      if(kind==='multi'||kind==='approve'){
        const data=await details.locator('.file').filter({hasText:'notes.txt'}).locator('code').allTextContents();
        assert.deepEqual(data,[JSON.stringify(original),JSON.stringify(original+'step\n')]);
        if(kind==='multi')await details.getByText('Now · 0700',{exact:true}).waitFor();
      }
      await details.locator('summary').click();
      assert.equal(t.actions(),1);
      assert.equal(submissions.length,1);
      if(kind==='multi'){
        await button('home').click();
        await button('question').click();
        assert(await front());
        assert(await approve.isDisabled());
        await end.scrollIntoViewIfNeeded();
        await page.getByRole('status').getByText('Ready to approve').waitFor();
      }
      if(kind==='change'){
        const other=join(t.job,'new-generation');
        mkdirSync(other,{mode:0o700});
        write(other,'notes.txt','New work');
        assert.equal(t.cli('--update','2',other),'ok 3');
        await approve.click();
        await denyOrStale();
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
  await test('long');
  await test('many');
  await test('many-lines');
  await test('deny');
  await test('change');
}finally{await browser.close();await clean(root)}
