import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {cpSync,readFileSync,writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {fixture,clean,origin,read,exists,until} from './harness.mjs';
import {setup,utfCase} from './continuation.mjs';

const {chromium}=createRequire(import.meta.url)('playwright-core');
const root=fixture();
const browser=await chromium.launch({
  headless:true,executablePath:process.env.CHROMIUM || '/usr/bin/chromium',
  env:{...process.env,HOME:root},
});
const hex=s=>Buffer.from(s).toString('hex');
const bytes=s=>Buffer.from(s,'hex');
async function trial(kind){
  const t=await setup(kind==='stale'?'unicode':kind);
  const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:'dark'});
  try{
    const page=await ctx.newPage();
    page.setDefaultTimeout(7500);
    const accepted=[];
    page.on('request',req=>{
      const body=req.postData();
      if(req.url()===origin+'/api'&&body?.startsWith('A1!'))accepted.push(body.split('~')[0]);
    });
    try{await page.goto(origin+'/#'+read(t.job,'identity')+'.'+read(t.job,'invite'))}
    catch{throw Error('Could not open private invitation')}
    const button=act=>page.locator(`[data-action=${act}]`);
    await button('question').click();
    await button('approve').click();
    await page.getByText('Command completed',{exact:true}).waitFor();
    await until(()=>exists(t.job,'next/question'));
    const second=read(t.job,'next/question');
    await button('home').click();
    await button('question').click();
    await page.getByRole('heading',{name:'Run on this version?'}).waitFor();
    const [, , ,cmd,body]=second.split('|');
    const [,version,...rows]=bytes(body).toString().trimEnd().split('\n');
    if(kind==='invalid'||kind==='binary'){
      await page.getByText(kind==='invalid'?/not valid UTF-8/:/contains binary data/).waitFor();
      assert.equal(await button('approve').count(),0);
      assert.equal(await button('deny').count(),0);
      assert(!exists(t.job,'next/decision'));
      assert.equal(rows.length,0);
      console.log(kind,'read only with exact reason');
      return;
    }
    assert.equal(bytes(cmd).toString(),t.real);
    assert.deepEqual(accepted,[`A1!${accepted[0].split('!')[1]}!approve!${read(t.job,'question')}`]);
    assert(version.endsWith('\tlookalikes'));
    await page.getByText(/changed paths look alike/).waitFor();
    const overview=page.locator('.inputs');
    const decoded=rows.map(row=>row.split('\t'));
    for(const [path,[before,after]] of Object.entries(utfCase)){
      const row=decoded.find(r=>r[3]===hex(path));
      assert(row,`Missing byte-exact row for ${JSON.stringify(path)}`);
      assert.equal(row[4],hex(before));
      assert.equal(row[5],hex(after));
    }
    const shown=await overview.innerText();
    for(const text of ['Menu du café : crème brûlée','නව සටහන්','مرحبا بالعالم','Ready 🧪','Only line endings changed','Only whitespace changed',
      '⟦U+202E⟧example⟦U+202C⟧','Version⟦U+200B⟧','⟦U+00A0⟧','multi⟦U+000D⟧⟦U+000A⟧line.txt'])assert(shown.includes(text),text);
    assert(!/[\u202e\u202c\u200b\u00a0\r]/u.test(shown));
    assert((await page.locator('.command code').innerText()).includes('vérification 🧪⟦U+1F9EA⟧⟦CRLF⟧\npython3 step.py'));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert(await button('approve').isDisabled());
    await overview.getByRole('link',{name:/cafe⟦U\+0301⟧\.txt/}).waitFor();
    await overview.getByRole('heading',{name:'cafe⟦U+0301⟧.txt',exact:true}).waitFor();
    await overview.getByRole('heading',{name:'cо⟦U+043E⟧nfig.ini',exact:true}).waitFor();
    assert.equal(await overview.getByRole('link').count(),5);
    await overview.getByText('8 more files',{exact:true}).click();
    assert.equal(await overview.getByRole('link').count(),13);
    await overview.getByText('8 more files',{exact:true}).click();
    if(process.env.SHH_EVIDENCE&&kind==='unicode'){
      await page.screenshot({path:join(process.env.SHH_EVIDENCE,'unicode-paths.png')});
      await overview.getByRole('link',{name:/example\.js/}).click();
      await page.screenshot({path:join(process.env.SHH_EVIDENCE,'unicode-review.png')});
    }
    await page.getByText('End of changes',{exact:true}).scrollIntoViewIfNeeded();
    await page.getByRole('status').getByText('Ready to approve').waitFor();
    await page.getByText('Request details',{exact:true}).click();
    await page.getByText('Path bytes: '+hex('cafe\u0301.txt'),{exact:true}).waitFor();
    await page.getByText('Path bytes: '+hex('café.txt'),{exact:true}).waitFor();
    await page.getByText('Now UTF-8 bytes: '+hex(utfCase['සටහන්.txt'][1]),{exact:true}).waitFor();
    await page.getByText('Request details',{exact:true}).click();
    if(kind==='stale'){
      const current=t.cli('--current');
      const target=join(t.job,'same-looking');
      cpSync(current.slice(2),target,{recursive:true});
      const file=join(target,'café.txt');
      const old=readFileSync(file,'utf8');
      const visuallySame=old.normalize('NFD');
      assert.notEqual(visuallySame,old);
      assert.equal(visuallySame.normalize('NFC'),old);
      writeFileSync(file,visuallySame);
      assert.equal(t.cli('--update','2',target),'ok 3');
    }
    await button('approve').click();
    await page.getByText(kind==='stale'?'The work changed':'Command completed',{exact:true}).waitFor();
    await page.getByText('Signed receipt verified',{exact:true}).waitFor();
    assert.equal(t.actions(),kind==='stale'?1:2);
    assert.equal(accepted.length,2);
    assert(accepted[1].endsWith('!'+second));
    console.log(kind,'complete signed UTF-8 evidence, exact command and matching result');
  }finally{await ctx.close();await t.finish()}
}
try{
  for(const kind of ['unicode','stale','invalid','binary'])await trial(kind);
}finally{await browser.close();await clean(root)}
