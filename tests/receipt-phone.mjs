import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {join} from 'node:path';
import {fixture,launch,read,clean,exists,until,origin,device,pair,verified} from './harness.mjs';
import {model} from './model.mjs';

const {chromium}=createRequire(import.meta.url)('playwright-core');
const root=fixture();
const browser=await chromium.launch({
  headless:true,executablePath:process.env.CHROMIUM || '/usr/bin/chromium',
  env:{...process.env,HOME:root},
});
async function trial(kind){
  const job=fixture(), close=await model(job);
  const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:'dark'});
  const gate=Promise.withResolvers();
  let parked=false;
  let answers=0, status=0, wrongShown=false;
  let otherProof;
  try{
    await launch(job);
    if(kind==='mismatch'){
      const other=device();
      const q=await pair(job,other,'second');
      const body=other.sign(`A1!${other.key}!deny!${q}0`);
      const r=await fetch(origin+'/api',{method:'POST',headers:{'X-SHH':'1'},body});
      otherProof=await r.text();
      assert(verified(job,otherProof).startsWith('R1!stale!'));
    }
    const page=await ctx.newPage();
    await page.route('**/api',async route=>{
      const body=route.request().postData();
      const f=body.split('!');
      if(f[0]==='A1'){
        answers++;
        if(kind==='restart'){
          parked=true;
          await route.abort('failed');
          return;
        }
      }
      if(f[0]==='S1'&&f[3].startsWith('receipt:')){
        status++;
        if(kind==='mismatch')await gate.promise;
      }
      const response=await route.fetch();
      if(kind==='mismatch'&&f[0]==='A1'){
        wrongShown=true;
        await route.fulfill({response,body:otherProof});
        return;
      }
      if((kind==='answer'&&f[0]==='A1')||(kind==='refresh'&&f[0]==='S1'&&f[3].startsWith('all~'))){
        parked=true;
        await gate.promise;
      }
      await route.fulfill({response}).catch(()=>{});
    });
    try{await page.goto(origin+'/#'+read(job,'identity')+'.'+read(job,'invite'))}
    catch{throw Error('Could not open private invitation')}
    const button=act=>page.locator(`[data-action=${act}]`);
    await button('question').click();
    await button('approve').click();
    if(kind==='restart'){
      await until(()=>parked);
      await page.reload();
      await page.getByText('Answer signed',{exact:true}).waitFor();
      await until(()=>status>=2);
      assert.equal(answers,1);
      assert(!exists(job,'decision'));
      assert.equal(await page.getByText('Signed receipt verified',{exact:true}).count(),0);
      console.log(kind,'missing claim stayed unconfirmed; only status after reload');
      return;
    }
    await until(()=>(parked||wrongShown)&&exists(job,'result'));
    if(kind==='mismatch'){
      await until(()=>status===1);
      assert.equal(await page.getByText('Signed receipt verified',{exact:true}).count(),0);
      await page.getByText('Answer signed',{exact:true}).waitFor();
      gate.resolve();
    }
    assert(read(job,'result').startsWith('applied!completed!'));
    await page.getByText('Signed receipt verified',{exact:true}).waitFor({timeout:6500});
    assert.equal(answers,1);
    assert.equal(status,kind==='refresh'?0:1);
    assert.equal(read(job,'output/release.txt'),read(job,'work/notes.txt'));
    if(kind==='refresh'&&process.env.SHH_EVIDENCE){
      await page.screenshot({path:join(process.env.SHH_EVIDENCE,'verified-with-refresh-held.png')});
    }
    console.log(kind,'confirmed by a matching receipt; one A1');
    gate.resolve();
    await page.getByText('Command completed',{exact:true}).waitFor();
    assert.equal(answers,1);
  }finally{gate.resolve();await ctx.close();close();await clean(job)}
}
try{
  const kinds=process.argv.slice(2);
  for(const kind of kinds.length?kinds:['refresh','answer','mismatch','restart'])await trial(kind);
}finally{await browser.close();await clean(root)}
