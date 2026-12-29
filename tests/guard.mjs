import {spawn} from 'node:child_process';
import {chmodSync, mkdirSync, symlinkSync} from 'node:fs';
import {join,resolve} from 'node:path';
import {networkInterfaces} from 'node:os';
import assert from 'node:assert/strict';
import {fixture,launch,device,post,pair,read,write,clean,exists,until,hosts} from './harness.mjs';
import {model} from './model.mjs';

async function malformed(){
  const dir=fixture(),close=await model(dir);
  try{
    await launch(dir);
    const d=device();
    const wrong=[`P1!${d.key}`,`P1!${d.key}!short`,`P1!${d.key}!extra!1!2`];
    for(const text of wrong)await post(dir,d.sign(text),403);
    assert(!exists(dir,'phone'));
    const q=await pair(dir,d);
    for(const text of [...wrong,`S1!${d.key}!short`,`A1!${d.key}!approve`,`A1!${d.key}!approve!${q}!extra`]){
      await post(dir,d.sign(text),403);
    }
    assert(!exists(dir,'decision')&&!exists(dir,'output/release.txt'));
    const signed=d.sign(`A1!${d.key}!deny!${q}`);
    assert((await post(dir,signed)).startsWith('R1!applied!'));
    console.log('Malformed field counts refused before and after pairing, host still usable');
  } finally { close();await clean(dir); }
}

async function executable(configured){
  assert.deepEqual(Object.keys(networkInterfaces()), ['lo']);
  const root=fixture();
  const tap=join(root,'tap');
  const actual=resolve(process.env.SHH_BWRAP);
  const preferred=join(root,'preferred');
  try{
    symlinkSync(actual,join(root,'bwrap'));
    symlinkSync(actual,preferred);
    write(root,'tap',`#!/bin/sh\nprintf '%s' "$4" > "called-$1"\nexit 1\n`);
    chmodSync(tap,0o700);
    const env={...process.env,PATH:`${root}:/usr/bin:/bin`,SHH_TAP:tap};
    if(configured==='absent')env.SHH_BWRAP=join(root,'absent');
    else if(configured==='relative')env.SHH_BWRAP='bwrap';
    else if(configured)env.SHH_BWRAP=preferred;
    else delete env.SHH_BWRAP;
    const judge=spawn(resolve(process.env.SHH_JUDGE||'build/shh-judge'),[root],{
      env,cwd:root,stdio:['ignore','ignore','inherit'],
    });
    hosts.add(judge);
    judge.once('exit',()=>hosts.delete(judge));
    await until(()=>exists(root,'ready'));
    for(const slot of ['01','02'])mkdirSync(join(root,'jobs',slot),{recursive:true,mode:0o700});
    mkdirSync(join(root,'jobs/01/work'),{mode:0o700});
    mkdirSync(join(root,'jobs/01/audit'),{mode:0o700});
    write(root,'jobs/01/request.json',JSON.stringify({request:'sample',adapter:'droid',command:'true',cwd:'.',permission:'one run, write workspace'}));
    write(root,'jobs/02/idle','idle');
    await until(()=>exists(root,'jobs/01/rejected')&&exists(root,'jobs/02/idle-error'));
    for(const slot of ['01','02']){
      if(configured===true)assert(read(root,`called-${slot}`)===preferred,`slot ${slot} ignored SHH_BWRAP`);
      else assert(!exists(root,`called-${slot}`),`slot ${slot} used PATH instead`);
    }
    console.log(configured===true?'Both Droid launches used the designated executable':'Both launches refused missing or invalid SHH_BWRAP');
  } finally {await clean(root)}
}
if(process.argv[2]!=='launch')await malformed();
if(process.argv[2]!=='pair'){await executable(true);await executable(false);await executable("absent");await executable("relative")}
