import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {createServer,request} from 'node:http';
import {createHash} from 'node:crypto';
import {brotliCompressSync} from 'node:zlib';
import {once} from 'node:events';
import {join} from 'node:path';
import {cpSync,appendFileSync,readFileSync,writeFileSync} from 'node:fs';
import {fixture,launch,origin,read,clean,exists,write} from './harness.mjs';
import {model,command,notes} from './model.mjs';
const {chromium}=createRequire(import.meta.url)('playwright-core');
const root=fixture();
const close=await model(root);
const shell=['/browser.js','/device.js','/decisions.wasm','/style.css','/shell.html'].sort();
const publicRoot=join(root,'assets');
cpSync('public',publicRoot,{recursive:true});
const packed=['/install.html','/browser.js','/device.js','/decisions.wasm','/style.css'];
for(const name of packed){
  const filename=join(publicRoot,name);
  const source=readFileSync(filename);
  const hash=createHash('sha256').update(source).digest('hex');
  writeFileSync(`${filename}.${hash}.br`,brotliCompressSync(source));
}
let corrupt=false,blocked;
const requests=[],posts=[];
const proxy=createServer(async(req,res)=>{
  const body=[];
  for await(const chunk of req)body.push(chunk);
  const api=req.url==='/api';
  if(!api&&!['/','/worker.js',...shell].includes(req.url)){res.writeHead(404);res.end();return}
  if(api)posts.push(Buffer.concat(body).toString().slice(0,2));
  // Preserve the wire encoding. Fetch would silently decompress the response.
  const upstream=await new Promise((resolve,reject)=>{
    const call=request(origin+req.url,{method:req.method,headers:api?{'X-SHH':'1'}:{
      'Accept-Encoding':req.headers['accept-encoding']||'identity',
    }},resolve);
    call.on('error',reject);
    call.end(Buffer.concat(body));
  });
  const chunks=[];
  for await(const part of upstream)chunks.push(part);
  const data=Buffer.concat(chunks);
  assert.equal(upstream.headers['cache-control'],'no-store');
  const encoding=upstream.headers['content-encoding'];
  if(!api)requests.push([req.url,data.length,encoding||'identity']);
  if(blocked&&req.url==='/decisions.wasm'){
    await blocked;
    res.destroy();
    return;
  }
  if(corrupt&&req.url==='/decisions.wasm')data[0]^=1;
  res.writeHead(upstream.statusCode,{
    'content-type':upstream.headers['content-type'],
    'cache-control':upstream.headers['cache-control'],
    ...(encoding?{'content-encoding':encoding}:{}),
    ...(upstream.headers.vary?{vary:upstream.headers.vary}:{}),
  });
  res.end(data);
});
proxy.listen(0,'127.0.0.1');
await once(proxy,'listening');
const base='http://127.0.0.1:'+proxy.address().port;
let ctx;
async function open(profile){
  ctx=await chromium.launchPersistentContext(join(root,profile),{
    headless:true,executablePath:process.env.CHROMIUM || '/usr/bin/chromium',
    viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:'dark',
    env:{...process.env,HOME:root,XDG_CONFIG_HOME:join(root,'config'),XDG_CACHE_HOME:join(root,'cache')},
  });
  const page=ctx.pages()[0];
  page.setDefaultTimeout(7500);
  return page;
}
async function enroll(page){
  try{await page.goto(base+'/#'+read(root,'identity')+'.'+read(root,'invite'))}
  catch{throw Error('Could not open private invitation')}
}
async function entries(page){
  return page.evaluate(async()=>{
    const active=[];
    for(const key of await caches.keys()){
      const cache=await caches.open(key);
      const urls=(await cache.keys()).map(req=>req.url.slice(location.origin.length)).sort();
      if(urls.length)active.push({key,urls});
    }
    return active;
  });
}
async function cacheSafe(page){
  const privateData=['invite','second','identity','phone','question','decision','result']
    .filter(file=>exists(root,file)).map(file=>read(root,file));
  const ok=await page.evaluate(async sensitive=>{
    for(const key of await caches.keys()){
      const cache=await caches.open(key);
      for(const request of await cache.keys()){
        if(request.method!=='GET'||request.headers.has('authorization')||request.headers.has('cookie'))return false;
        const response=await cache.match(request);
        const data=request.url+response.url+await response.text();
        if(sensitive.some(item=>data.includes(item)))return false;
      }
    }
    return true;
  },privateData);
  assert(ok,'Public cache must not contain enrollment or decision data');
}
async function upgrade(page){
  return page.evaluate(async()=>{
    const registration=await navigator.serviceWorker.ready;
    await registration.update();
    const worker=registration.installing||registration.waiting;
    if(!worker)return 'failed';
    return new Promise(resolve=>{
      function check(){
        if(worker.state==='redundant')resolve('failed');
        if(worker.state==='installed')resolve('waiting');
      }
      worker.addEventListener('statechange',check);
      check();
    });
  });
}
async function verify(page){
  await page.locator('[data-action=question]').click();
  assert.equal(await page.locator('.command code').innerText(),command);
  assert.equal(await page.locator('.inputs code').textContent(),notes);
  assert.equal(await page.locator('.inputs h3').innerText(),'notes.txt');
  await page.locator('summary').click();
  assert.match(await page.locator('details pre').innerText(),/0600 notes\.txt/);
  assert.match(await page.locator('details code').innerText(),/Session .+\nRequest .+\nTool .+\nRevision .+\nGrant: one run, write workspace/);
  await page.locator('[data-action=approve]').waitFor();
}
try{
  await launch(root,['--fixture'],publicRoot);
  let page=await open('profile-phone');
  await enroll(page);
  await verify(page);
  await page.evaluate(()=>document.fonts.ready);
  console.log('Cold static requests and bytes',JSON.stringify(requests));
  assert.deepEqual(requests.map(([url])=>url).sort(),['/','/worker.js',...shell].sort());
  const bytes=requests.reduce((sum,[,n])=>sum+n,0)+requests.find(([url])=>url==='/worker.js')[1];
  console.log('Initial static bytes including worker recheck',bytes);
  assert(bytes<75000);
  for(const name of packed){
    const url=name==='/install.html'?'/':name;
    const [,length,encoding]=requests.find(([path])=>path===url);
    assert.equal(encoding,'br');
    const original=readFileSync(join(publicRoot,name));
    assert(length<original.length);
    const fallback=await fetch(origin+url,{headers:{'accept-encoding':'br;q=0, identity'}});
    assert.equal(fallback.headers.get('content-encoding'),null);
    assert(Buffer.from(await fallback.arrayBuffer()).equals(original));
  }
  assert.equal(posts.filter(p=>p==='P1').length,1);
  const initial=await entries(page);
  assert.equal(initial.length,1);
  assert.deepEqual(initial[0].urls,shell);
  await cacheSafe(page);
  if(process.env.SHH_EVIDENCE) {
    await page.locator('summary').click();
    await page.screenshot({path:join(process.env.SHH_EVIDENCE,'installed.png'),fullPage:true});
  }
  assert(!page.url().includes(read(root,'invite')));
  await ctx.close();

  page=await open('profile-phone');
  await ctx.setOffline(true);
  await page.goto(base);
  await verify(page);
  await page.locator('[data-action=approve]').click();
  await page.getByText('Answer signed',{exact:true}).waitFor();
  assert(!exists(root,'decision'));
  await ctx.close();
  page=await open('profile-phone');
  await ctx.setOffline(true);
  await page.goto(base);
  await page.getByText('Answer signed',{exact:true}).waitFor();
  assert(!exists(root,'decision'));
  write(root,'work/notes.txt','Changed during offline review\n');
  await ctx.setOffline(false);
  await page.evaluate(()=>dispatchEvent(new Event('online')));
  await page.getByText('Answer refused',{exact:true}).waitFor();
  await page.getByText(/Changed during offline review/).first().waitFor();
  assert(!exists(root,'output/release.txt')&&!exists(root,'accepted'));
  assert.deepEqual(await entries(page),initial);
  console.log('Full evidence offline; queued answer survived restart; stale refused without action.');

  appendFileSync(join(publicRoot,'browser.js'),"\ndocument.documentElement.dataset.updated='true';\n");
  appendFileSync(join(publicRoot,'style.css'),"\n:root { --updated: yes; }\n");
  corrupt=true;
  assert.equal(await upgrade(page),'failed');
  assert.deepEqual(await entries(page),initial);
  assert(!await page.evaluate(()=>document.documentElement.dataset.updated));
  corrupt=false;
  assert.equal(await upgrade(page),'waiting');
  const staged=await entries(page);
  assert.equal(staged.length,2);
  assert(staged.every(e=>JSON.stringify(e.urls)===JSON.stringify(shell)));
  assert(!await page.evaluate(()=>document.documentElement.dataset.updated));
  await ctx.close();
  page=await open('profile-phone');
  await ctx.setOffline(true);
  await page.goto(base);
  await page.waitForFunction(()=>document.documentElement.dataset.updated==='true'&&
    getComputedStyle(document.documentElement).getPropertyValue('--updated').trim()==='yes');
  await page.locator('[data-action=last]').click();
  await page.getByText('Answer refused',{exact:true}).waitFor();
  const updated=await entries(page);
  assert.equal(updated.length,1);
  assert.notEqual(updated[0].key,initial[0].key);
  assert.deepEqual(updated[0].urls,shell);
  await cacheSafe(page);
  console.log('Corrupt upgrade rejected; old and new caches complete; atomic switch on restart.');
  await ctx.close();

  const count=posts.length;
  page=await open('failed-install');
  corrupt=true;
  await enroll(page);
  await page.getByText(/Pairing was not sent/).waitFor();
  assert.deepEqual(await entries(page),[]);
  assert.equal(posts.length,count);
  assert(!page.url().includes(read(root,'invite')));
  if(process.env.SHH_EVIDENCE)await page.screenshot({path:join(process.env.SHH_EVIDENCE,'failed-install.png')});
  console.log('Failed cold install: no enrollment, no saved page, no invitation in address bar.');
  await ctx.close();

  page=await open('interrupted-install');
  corrupt=false;
  const missing=Promise.withResolvers();
  blocked=missing.promise;
  await enroll(page);
  await page.getByText('Connecting to SHH…',{exact:true}).waitFor();
  assert.equal(await page.locator('[data-action=approve]').count(),0);
  assert.equal(posts.length,count);
  if(process.env.SHH_EVIDENCE)await page.screenshot({path:join(process.env.SHH_EVIDENCE,'connecting.png')});
  missing.resolve();
  await page.getByText(/Could not save SHH for offline use/).waitFor();
  assert.deepEqual(await entries(page),[]);
  assert.equal(posts.length,count);
  assert.equal(await page.locator('[data-action=approve]').count(),0);
  console.log('Connection dropped before Wasm was complete: clear failure and no controls or enrollment.');
}finally{await ctx?.close();proxy.closeAllConnections();proxy.close();close();await clean(root)}
