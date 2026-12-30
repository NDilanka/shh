import assert from 'node:assert/strict';
import {execFile,spawnSync} from 'node:child_process';
import {createRequire} from 'node:module';
import {mkdirSync,writeFileSync} from 'node:fs';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {promisify} from 'node:util';
import {clean,exists,fixture,hostBinary,launch,origin,read,write} from './harness.mjs';
import {command,model,notes} from './model.mjs';

const {chromium}=createRequire(import.meta.url)('playwright-core');
const first="First request. There's no earlier run to compare with.";
const baseline="You chose this version on your computer. Its files aren't shown here, and the command can read all of them.";
const atspi=process.env.SHH_ATSPI==='1';
const cases=atspi?['long']:['short','many','long','lookalikes','baseline','unsupported'];
const script=fileURLToPath(new URL('./first-phone-atspi.py',import.meta.url));
if(atspi)await promisify(execFile)('/usr/bin/python3',[script,'--init'],{timeout:10000});

for(const kind of cases){
  const dir=fixture();
  const close=await model(dir);
  let ctx;
  try{
    const source=join(dir,'work');
    let args=['--fixture'],pin;
    const long=notes+'Review this signed line.\n'.repeat(100);
    const wide='a'.repeat(240)+'.txt';
    if(kind==='long')write(source,'notes.txt',long);
    if(kind==='many'){
      for(let i=0;i<22;i++)write(source,`item-${String(i).padStart(2,'0')}.txt`,`Item ${i}\n`);
    }
    if(kind==='lookalikes'){
      write(source,wide,'Long filename\n');
      write(source,'cafe\u0301.txt','decomposed\n');
      write(source,'café.txt','precomposed\n');
      write(source,'config.ini','ASCII\n');
      write(source,'c\u043enfig.ini','Cyrillic\n');
    }
    if(kind==='unsupported'){
      writeFileSync(join(source,'data.bin'),Buffer.from([0]));
      const stopped=spawnSync(hostBinary,args,{cwd:dir,timeout:5000,env:{...process.env,SHH_DATA:dir}});
      assert.equal(stopped.status,1);
      assert(!exists(dir,'question'));
      console.log('Unsupported input cannot produce an answerable first request.');
      continue;
    }
    if(kind==='baseline'){
      const store=join(dir,'managed');
      mkdirSync(store,{mode:0o700});
      const imp=spawnSync(hostBinary,['--import',source],{cwd:store,encoding:'utf8'});
      assert.equal(imp.status,0);
      pin=imp.stdout.trim().split(' ')[1];
      args=['--project',store,pin];
    }
    await launch(dir,args);
    ctx=await chromium.launchPersistentContext(join(dir,'profile'),{
      executablePath:'/usr/bin/chromium',viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:'dark',
      headless:!atspi,args:['--disable-background-networking','--no-proxy-server',...(atspi?['--force-renderer-accessibility','--ozone-platform=x11']:[])],
      env:atspi?{...process.env,ACCESSIBILITY_ENABLED:'1'}:process.env,
    });
    const page=ctx.pages()[0], answers=[];
    page.setDefaultTimeout(10000);
    page.on('request',req=>{
      if(req.url()===origin+'/api'&&req.postData()?.startsWith('A1!'))answers.push(req.postData().split('~')[0]);
    });
    await page.goto(`${origin}/#${read(dir,'identity')}.${read(dir,'invite')}`);
    const enter=()=>page.getByRole('button',{name:'Review request'}).click();
    await enter();
    assert.equal(await page.locator('.command code').innerText(),command);
    const approve=page.getByRole('button',{name:'Approve once'}),deny=page.getByRole('button',{name:'Deny'});
    const end=page.getByText('End of files',{exact:true}),files=page.locator('.inputs .file');
    const list=page.getByRole('navigation',{name:'Workspace files'});
    const ready=()=>page.getByRole('status').getByText('Ready to approve').waitFor();
    const evidence=process.env.SHH_EVIDENCE;
    if(kind==='baseline'){
      await page.getByText(baseline,{exact:true}).waitFor();
      assert.equal(await files.count(),0);
      assert.equal(await end.count(),0);
      assert.equal(await list.count(),0);
      assert(await approve.isEnabled());
      if(evidence)await page.screenshot({path:join(evidence,'imported-project.png')});
      await page.getByText('Request details',{exact:true}).click();
      assert(await page.getByText(pin,{exact:true}).isVisible());
      await approve.click();
      await page.getByText('Signed receipt verified',{exact:true}).waitFor();
      assert.equal(answers.length,1);
      console.log('Exact selected project remains answerable; project files are not shown.');
      continue;
    }
    assert(await page.getByText(first,{exact:true}).isVisible());
    assert(await deny.isEnabled());
    if(kind==='short'){
      await ready();
      assert(await approve.isEnabled());
      assert.equal(await page.evaluate(()=>scrollY),0);
      assert.equal(await files.locator('code').textContent(),notes);
      assert.equal(await list.getByRole('link').count(),1);
      await approve.click();
      await page.getByText('Signed receipt verified',{exact:true}).waitFor();
      assert.equal(answers.length,1);
      console.log('A short first review unlocks while the page is still at the top.');
    }else if(kind==='many'){
      assert.equal(await files.count(),23);
      assert(await page.getByRole('heading',{name:'23 files',exact:true}).isVisible());
      assert.equal(await list.getByRole('link').count(),5);
      assert(await approve.isDisabled());
      assert((await end.boundingBox()).y>844);
      if(evidence)await page.screenshot({path:join(evidence,'first-request.png')});
      await list.getByText('18 more files',{exact:true}).click();
      assert.equal(await list.getByRole('link').count(),23);
      await page.locator('main h1').focus();
      await page.keyboard.press('Tab');
      assert.equal(await page.locator(':focus').innerText(),'item-00.txt');
      await page.keyboard.press('Enter');
      assert.equal(await page.locator(':focus').getAttribute('id'),'edit0');
      assert(await approve.isDisabled());
      for(let n=0;n<28&&!(await end.evaluate(el=>el===document.activeElement));n++)await page.keyboard.press('Tab');
      assert(await end.evaluate(el=>el===document.activeElement));
      await ready();
      assert(await approve.isEnabled());
      await page.getByRole('button',{name:'All agents'}).click();
      await enter();
      assert(await approve.isDisabled());
      assert(await deny.isEnabled());
      await deny.click();
      await page.getByText('Signed receipt verified',{exact:true}).waitFor();
      assert(answers.length===1&&answers[0].includes('!deny!'));
      console.log('23 files disclose all links; keyboard reaches the first file and end; reopen resets and Deny works before scrolling.');
    }else if(kind==='long'){
      assert.equal(await files.locator('code').textContent(),long);
      assert(await approve.isDisabled());
      assert.equal(await page.evaluate(()=>scrollY),0);
      await approve.evaluate(el=>{el.disabled=false;el.click()});
      await page.waitForFunction(()=>document.querySelector('[data-action=approve]')?.disabled);
      assert.equal(answers.length,0);
      assert(!exists(dir,'decision'));
      if(atspi){
        const run=await promisify(execFile)('/usr/bin/python3',[script],{timeout:10000});
        assert.match(run.stdout,/AT-SPI: scrolled to End of files and activated Approve once/);
        console.log(run.stdout.trim());
      }else{
        await end.scrollIntoViewIfNeeded();
        await ready();
        await approve.click();
      }
      await page.getByText('Signed receipt verified',{exact:true}).waitFor();
      assert.equal(answers.length,1);
      console.log('One long file is complete; scripted click before the end signed nothing.');
    }else{
      assert(await list.getByRole('link',{name:wide,exact:true}).isVisible());
      for(const path of ['cafe⟦U+0301⟧.txt','café⟦U+00E9⟧.txt','config.ini','cо⟦U+043E⟧nfig.ini']){
        assert(await list.getByRole('link',{name:path,exact:true}).isVisible());
        assert(await files.getByRole('heading',{name:path,exact:true}).isVisible());
      }
      assert(await files.getByText('decomposed',{exact:true}).isVisible());
      assert(await files.getByText('precomposed',{exact:true}).isVisible());
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      assert.equal(answers.length,0);
      console.log('Look-alike filenames stay distinguishable in links and headings.');
    }
  }finally{await ctx?.close();close();await clean(dir)}
}
