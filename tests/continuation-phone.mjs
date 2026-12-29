import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {join} from 'node:path';
import {readFileSync} from 'node:fs';
import {fixture,clean,read,origin,until,exists} from './harness.mjs';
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
    await page.getByText(/Generation 2/).first().waitFor();
    assert.equal(await button('approve').count(),0);
    assert.equal(submissions.length,1);
    assert(!exists(t.job,'next/decision'));
    if(kind==='binary'){
      await page.getByText('Read only',{exact:true}).waitFor();
      assert.equal(await button('recognize').count(),0);
      assert.equal(await button('deny').count(),0);
      await capture(page,'second-read-only');
      assert.equal(t.actions(),0);
    }else{
      const data=await page.locator('.inputs .file code').allTextContents();
      const original=readFileSync(join(t.source,'notes.txt'),'utf8');
      assert.deepEqual(data,[JSON.stringify(original),JSON.stringify(original+'step\n')]);
      assert.equal(t.actions(),1);
      await capture(page,'second-review');
      await button('recognize').click();
      await button('approve').waitFor();
      assert.equal(submissions.length,1);
      await button('home').click();
      await button('question').click();
      await button('recognize').waitFor();
      assert.equal(await button('approve').count(),0);
      await button('recognize').click();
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
  await test('binary');
}finally{await browser.close();await clean(root)}
