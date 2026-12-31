import {spawnSync} from 'node:child_process';
import {join} from 'node:path';
import {mkdirSync,statfsSync,statSync,writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {randomBytes} from 'node:crypto';
import assert from 'node:assert/strict';
import {fixture,hostBinary,launch,device,post,pair,clean,exists} from './harness.mjs';
import {model} from './model.mjs';

const fs=statfsSync(tmpdir());
assert(fs.type===0x01021994 && fs.bsize*fs.blocks===4194304,
  'Requires an isolated private 4 MiB tmpfs as TMPDIR');
const project=fixture();
try{
  mkdirSync(join(project,'source'),{mode:0o700});
  mkdirSync(join(project,'state'),{mode:0o700});
  writeFileSync(join(project,'source/input'),'trial');
  const input=spawnSync(hostBinary,['--import',join(project,'source')],{cwd:join(project,'state')});
  assert.notEqual(input.status,0);
  assert(!exists(project,'state/workspace')&&!exists(project,'state/question'));
  console.log('low space refused before project import');
}finally{await clean(project)}
const before=fixture();
const fill=await model(before);
try{
  const path=before+'/fill';
  const space=statfsSync(before);
  writeFileSync(path,Buffer.alloc((space.bavail-24)*space.bsize));
  await assert.rejects(launch(before),/Host exited early/);
  assert(!exists(before,'question'));
  assert(!exists(before,'decision'));
  assert(!exists(before,'output/release.txt'));
  console.log('low space refused before permission');
}finally{fill();await clean(before)}
const dir=fixture();
const close=await model(dir,'dd if=/dev/zero of=partial bs=4096 count=1200');
try{
  await launch(dir);
  const dev=device();
  const q=await pair(dir,dev);
  const answer=dev.sign(`A1!${dev.key}!approve!${q}`);
  const result=await post(dir,answer);
  const nonce=randomBytes(16).toString('hex');
  const snapshot=(await post(dir,dev.sign(`S1!${dev.key}!${nonce}!01`))).split('!');
  const partial=statSync(dir+'/output/partial').size;
  console.log('actual bytes',partial,'result',result.split('!')[1],snapshot[6],snapshot[8]);
  assert(partial>0&&partial<4194304);
  assert(result.startsWith('R1!held!'));
  assert.equal(snapshot[8],'disk');
  assert(!exists(dir,'workspace/ref-2'));
  assert(!exists(dir,'work/partial'));
  assert.equal(await post(dir,answer),result);
}finally{close();await clean(dir)}
