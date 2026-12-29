import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {join} from 'node:path';
import {fixture,launch,read,clean,origin,exists,until} from './harness.mjs';
import {model} from './model.mjs';

const {chromium}=createRequire(import.meta.url)('playwright-core');
const root=fixture();
const close=await model(root);
const requests=[];
let ctx;
async function browser(profile,mode) {
  ctx=await chromium.launchPersistentContext(join(root,'profile-'+profile),{
    headless:true, executablePath:process.env.CHROMIUM || '/usr/bin/chromium',
    viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:'dark',
    env:{...process.env,HOME:root,XDG_CONFIG_HOME:join(root,'config'),XDG_CACHE_HOME:join(root,'cache')},
  });
  const page=ctx.pages()[0];
  page.setDefaultTimeout(4500);
  page.on('request',req=>{
    if(req.url()===origin+'/api'){
      const [type,key]=req.postData().split('!');
      requests.push({type,key});
    }
  });
  await page.addInitScript(mode=>{
    if(mode==='blocked')IDBObjectStore.prototype.put=()=>{throw new DOMException('Storage unavailable','QuotaExceededError')};
    if(mode==='drop'||mode==='tampered'){
      const original=globalThis.fetch;
      globalThis.fetch=async(...args)=>{
        const res=await original(...args);
        if(mode==='tampered'&&args[1]?.body?.startsWith('S1!')){
          const text=await res.text();
          return new Response(text.slice(0,-1)+(text.endsWith('0')?'1':'0'));
        }
        if(args[1]?.body?.startsWith('P1!')){
          await res.arrayBuffer();
          throw new TypeError('Connection lost');
        }
        return res;
      };
    }
  },mode);
  try{
    await page.goto(mode==='restore'?origin:origin+'/#'+read(root,'identity')+'.'+read(root,'invite'));
  }catch{throw Error('Navigation failed')}
  return page;
}
async function stored(page){
  return page.evaluate(async()=>new Promise(resolve=>{
    const req=indexedDB.open('shh-device');
    req.onsuccess=()=>{
      const q=req.result.transaction('vault').objectStore('vault').get(0);
      q.onsuccess=()=>resolve({
        paired:!!q.result?.signedSnapshot,
        pending:!!q.result?.pending,
        protected:!!q.result?.secret && !q.result.secret.extractable,
        key:q.result?.key,
        fields:q.result?Object.keys(q.result):[],
      });
    };
  }));
}
try{
  await launch(root);
  let page=await browser('phone','drop');
  await until(()=>exists(root,'phone'));
  await page.locator('#app').filter({hasText:/verify|saved|status|reply/i}).waitFor();
  const first=await stored(page);
  assert(first.pending && first.protected && !first.paired,'Device identity must survive a lost pairing reply');
  assert(first.key===read(root,'phone')&&!first.fields.includes('invite'));
  if(process.env.PAIRING_EVIDENCE)await page.screenshot({path:join(process.env.PAIRING_EVIDENCE,'pending.png')});
  await ctx.close();
  page=await browser('phone','tampered');
  await page.getByText('Pairing not confirmed',{exact:true}).waitFor();
  assert((await stored(page)).pending);
  await ctx.close();
  page=await browser('phone','restore');
  await page.getByText('Needs you',{exact:true}).waitFor();
  const resumed=await stored(page);
  assert(resumed.protected && resumed.paired && !resumed.pending);
  assert(resumed.key===first.key && requests.every(r=>r.key===first.key));
  assert.equal(requests.filter(r=>r.type==='P1').length,1);
  assert(requests.some(r=>r.type==='S1'));
  if(process.env.PAIRING_EVIDENCE)await page.screenshot({path:join(process.env.PAIRING_EVIDENCE,'restored.png')});
  await ctx.close();
  const count=requests.length;
  page=await browser('blocked','blocked');
  await page.getByText(/storage/i).first().waitFor();
  assert.equal(requests.length,count);
  assert(!exists(root,'decision')&&!exists(root,'laptop'));
  console.log('Verified pending key, lost reply, full restart, same device, one invitation, no storage submission.');
}finally{
  await ctx?.close();
  close();
  await clean(root);
}
