import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {join} from 'node:path';
import {mkdirSync,statSync} from 'node:fs';
import {fixture,launch,read,write,clean,origin,exists,hostBinary,until} from './harness.mjs';
import {model} from './model.mjs';

const {chromium}=createRequire(import.meta.url)('playwright-core');
const evidence=process.env.SHH_EVIDENCE;
const profile=fixture();
const browser=await chromium.launch({
  headless:true,executablePath:process.env.CHROMIUM || '/usr/bin/chromium',
  env:{...process.env,HOME:profile,XDG_CONFIG_HOME:join(profile,'config'),XDG_CACHE_HOME:join(profile,'cache')},
});

async function shot(page,name){
  await page.evaluate(()=>document.fonts.ready);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  if(evidence)await page.screenshot({path:join(evidence,name+'.png'),fullPage:true});
}
async function review(dir,invitation){
  const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true,colorScheme:'dark'});
  const page=await ctx.newPage();
  page.setDefaultTimeout(7500);
  try{await page.goto(origin+'/#'+read(dir,'identity')+'.'+invitation)}
  catch{throw Error('Could not open private invitation')}
  await page.locator('[data-action=question]').click();
  await page.getByText('Exact command',{exact:false}).first().waitFor();
  return {page,ctx};
}

try{
  for(const name of ['project','deletion','zero','large','slow']){
    const dir=fixture();
    const action=name==='large'?'truncate -s 49153 report':
      name==='slow'?'echo run >> runs && sleep 13':name==='zero'?"python3 -c 'import unittest as u; u.TextTestRunner().run(u.TestSuite())'":
      'rm cart_test.py && chmod u+x app.sh && echo update >> notes.txt';
    const close=await model(dir,action);
    const path=join(dir,'work');
    try{
      if(name==='project'||name==='deletion'){
        write(path,'cart_test.py','def test_total(): assert total() == 5\n');
        write(path,'app.sh','echo checked\n');
      }else if(name==='zero'){
        const oracle=spawnSync('/usr/bin/python3',['-c',
          `import unittest as u; assert u.TextTestRunner().run(u.TestSuite()).testsRun==0`],{cwd:path});
        assert.equal(oracle.status,0);
      }
      let expected;
      if(name==='project'){
        const managed=join(dir,'managed');
        mkdirSync(managed,{mode:0o700});
        write(path,'asset.bin','\0'+'z'.repeat(50000));
        const imp=spawnSync(hostBinary,['--import',path],{cwd:managed,encoding:'utf8'});
        assert.equal(imp.status,0);
        expected=imp.stdout.trim().split(' ')[1];
        await launch(dir,['--project',managed,expected]);
        const unrecognized=await review(dir,read(dir,'second').split('.')[0]);
        await unrecognized.page.getByText('Read only',{exact:true}).waitFor();
        assert.equal(await unrecognized.page.locator('.actions').count(),0);
        await shot(unrecognized.page,'baseline-read-only');
        await unrecognized.ctx.close();
        assert(!exists(dir,'decision'));
      }else await launch(dir);
      const {page,ctx}=await review(dir,read(dir,'invite'));
      assert.equal(await page.locator('.command code').innerText(),action);
      if(name==='project'){
        assert(!await page.getByText(expected).isVisible());
        await page.locator('summary').click();
        assert.equal(await page.locator('details code').last().innerText(),expected);
        await page.locator('summary').click();
        await page.getByText("You chose this version on your computer. Its files aren't shown here, and the command can read all of them.",{exact:true}).waitFor();
        await shot(page,'baseline-verified');
      }
      const requests=[];
      page.on('request',req=>{
        if(req.url()===origin+'/api')requests.push(req.postData().slice(0,2));
      });
      const approve=page.locator('[data-action=approve]');
      if(await approve.isDisabled())await page.getByText('End of files',{exact:true}).scrollIntoViewIfNeeded();
      await approve.click();
      if(name==='slow'){
        await page.getByText('Outcome unknown',{exact:true}).waitFor({timeout:14000});
        await until(()=>exists(dir,'result'));
        const count=requests.length;
        await page.locator('[data-action=status]').click();
        await page.getByText('Signed host update',{exact:true}).waitFor();
        assert(requests.length>count&&requests.slice(count).every(type=>type==='S1'));
        assert.equal(requests.filter(type=>type==='A1').length,1);
        assert.equal(read(dir,'output/runs'),'run');
      }
      await page.getByText('Command completed',{exact:true}).waitFor();
      await page.getByText(/Test counts not verified/).waitFor();
      assert.equal(read(dir,'outcome'),'completed');
      if(name==='large'){
        await page.getByText(/exceeds the 48 KiB text preview limit/).waitFor();
        assert.equal(statSync(join(dir,'output/report')).size,49153);
      }else if(name==='project'||name==='deletion'){
        const result=await page.locator('.result-card').innerText();
        assert(result.includes('Removed')&&result.includes('cart_test.py'));
        assert(result.includes('app.sh')&&result.includes('0600 → 0700'));
        assert(result.includes('notes.txt'));
        assert(!exists(dir,'output/cart_test.py')&&exists(path,'cart_test.py'));
        assert(statSync(join(dir,'output/app.sh')).mode&0o100);
        assert(read(dir,'output/notes.txt').endsWith('update'));
      }else if(name==='zero'){
        await page.getByText('No file changes observed.',{exact:true}).waitFor();
      }
      await shot(page,name+'-result');
      console.log(name,'verified');
      await ctx.close();
    }finally{close();await clean(dir)}
  }
}finally{await browser.close();await clean(profile)}
