import {spawnSync} from 'node:child_process';
import assert from 'node:assert/strict';
import {mkdirSync,readFileSync,unlinkSync} from 'node:fs';
import {join} from 'node:path';
import {once} from 'node:events';
import {createServer} from 'node:net';
import {device,read,write,fixture,launch,stop,clean,pair,post,hostBinary,until,exists} from './harness.mjs';
import {model} from './model.mjs';

export const utfCase={
  'café.txt':['Menu du café\n','Menu du café : crème brûlée\n'],
  'cafe\u0301.txt':['Café fermé\n','Café ouvert\n'],
  'සටහන්.txt':['පැරණි සටහන්\n','නව සටහන්\n'],
  'العربية.txt':['مرحبا\n','مرحبا بالعالم\n'],
  'config.ini':['profile = tests\n','profile = local\n'],
  'c\u043enfig.ini':['profile = demo\n','profile = safe\n'],
  'example.js':['// Show a harmless example\n','// Direction marker \u202eexample\u202c\n'],
  'labels.txt':['Version one\n','Version\u200b one\n'],
  'multi\r\nline.txt':['before\n','after\n'],
  'spaces.txt':['one two\n','one\u00a0two\n'],
  'start.ini':['name=local\ncount=2\n','name=local\r\ncount=2\r\n'],
  'status.md':['Pending\n','Ready 🧪\n'],
};
export async function setup(kind){
  const job=fixture(),store=join(job,'managed');
  mkdirSync(store,{mode:0o700});
  const channels=new Set();
  let actions=0;
  const listener=createServer(socket=>{
    channels.add(socket);
    actions++;
    socket.on('close',()=>channels.delete(socket));
  });
  listener.listen(0,'127.0.0.1');
  await once(listener,'listening');
  const real=kind==='unicode'?'# vérification 🧪\r\npython3 step.py':'python3 step.py';
  const command=kind==='binary'?'printf "\\0" > blob':kind==='large'?'truncate -s 49153 blob':
    kind==='invalid'?'printf "\\377" > broken.txt':kind==='invisible'?'printf "\\033" > hidden':kind==='long'?'printf "%200s" hello > wide':real;
  const close=await model(job,[command,real]);
  const source=join(job,'work');
  if(kind==='unicode')for(const [path,[before]] of Object.entries(utfCase))write(source,path,before);
  if(kind==='multi'){
    write(source,'config.ini','[worker]\nqueue = tests\nworkers = 2\nretry = off\n');
    write(source,'obsolete.txt','Old steps\n');
  }
  if(kind==='many'){
    for(let i=1;i<20;i++)write(source,'file-'+String(i).padStart(2,'0')+'.txt','before\n');
  }
  if(kind==='many-lines')write(source,'notes.txt','old\n'.repeat(300));
  if(kind==='complex')write(source,'notes.txt','old\n'.repeat(520));
  write(source,'step.py',`import socket,os,time
from pathlib import Path
s=socket.create_connection(('127.0.0.1',${listener.address().port}))
${kind==='unicode'?['from base64 import b64decode',...Object.entries(utfCase).map(([name,[,text]])=>
    `Path(b64decode('${Buffer.from(name).toString('base64')}').decode()).write_bytes(b64decode('${Buffer.from(text).toString('base64')}'))`)].join('\n'):''}
${kind==='oversize'?"if 'step' in Path('notes.txt').read_text(): open('full','wb').truncate(1073741825)":''}
${kind==='multi'?`Path('config.ini').write_text('[worker]\\nqueue = tests\\nworkers = 4\\nretry = off\\n')
Path('notes.txt').chmod(0o700)
Path('obsolete.txt').unlink(missing_ok=True)`:''}
${kind==='many'?"for f in Path('.').glob('file-*.txt'): f.write_text('after\\n')":''}
${kind==='many-lines'?"Path('notes.txt').write_text('new\\n' * 300)":''}
${kind==='complex'?"Path('notes.txt').write_text('new\\n' * 520)":''}
${kind==='unchanged'?'':"with Path('notes.txt').open('a') as f: f.write('step\\n')"}
if not os.fork():
    for fd in [0,1,2]: os.close(fd)
    time.sleep(20)
`);
  const cli=(...args)=>{
    const call=spawnSync(hostBinary,args,{cwd:store,encoding:'utf8'});
    assert.equal(call.status,0);
    return call.stdout.trim();
  };
  const expected=cli('--import',source).split(' ')[1];
  const args=['--session',store,expected];
  const host=await launch(job,args);
  return {job,source,expected,cli,host,args,command,real,close,actions:()=>actions,alive:()=>channels.size,
    async finish(){close();for(const socket of channels)socket.destroy();listener.close();await clean(job)}};
}
const decode=hex=>Buffer.from(hex,'hex').toString();
async function exercise(kind){
  const t=await setup(kind);
  const {job,source,expected,cli,host,args,command,real,close}=t;
  try{
    const dev=device();
    const first=await pair(job,dev);
    const original=readFileSync(join(source,'notes.txt'),'utf8');
    assert.equal(decode(first.split('|')[3]),command);
    const a=dev.sign(`A1!${dev.key}!approve!${first}`);
    const receipt=await post(job,a);
    assert(receipt.startsWith('R1!applied!'));
    await until(()=>exists(job,'next/question'));
    const snapshot=(await post(job,dev.sign(`S1!${dev.key}!nonce!all`))).split('!');
    assert(snapshot[2]===first&&snapshot[3]==='applied'&&snapshot[11]==='pending');
    const second=snapshot[12];
    assert(close.resumed(),'Expected history of the first command and tool result in the next model input');
    const prior=decode(first.split('|')[4]).split('\n')[0].split('\t');
    const [header,proof,...files]=decode(second.split('|')[4]).split('\n');
    const now=header.split('\t');
    assert(prior[5]===now[5]&&prior[6]!==now[6]&&prior[7]!==now[7]);
    assert(prior[3]==='1'&&now[3]==='2');
    assert.equal(decode(second.split('|')[3]),real);
    assert.equal(t.alive(),0);
    assert.equal(t.actions(),command===real?1:0);
    const [tag,base,hash,rev,reason]=proof.split('\t');
    assert(base===expected&&hash!==expected&&rev===first.split('|')[1]);
    const v2=cli('--current');
    assert(v2.startsWith('2 '));
    assert(!exists(job,'next/decision')&&!exists(job,'next/accepted'));
    assert.equal(await post(job,a),receipt);
    assert.equal(t.actions(),command===real?1:0);
    if(kind==='invisible'){
      assert.equal(tag,'B2');
      assert.deepEqual(files,['M\t\t0600\t68696464656e\t\t1b','']);
      assert((await post(job,dev.sign(`A1!${dev.key}!deny!${second}`))).startsWith('R1!applied!'));
      assert.equal(t.actions(),0);
      console.log(kind,'valid control byte signed exactly');
      return;
    }
    if(command!==real){
      assert.equal(tag,'X2');
      assert.equal(reason,kind==='binary'?'binary':kind==='invalid'?'utf8':'bounds');
      assert.deepEqual(files,['']);
      const response=await post(job,dev.sign(`A1!${dev.key}!approve!${second}`));
      assert(response.startsWith('R1!unavailable!'));
      assert(!exists(job,'next/decision'));
      assert.equal(t.actions(),0);
      console.log(kind,'read only');
      return;
    }
    assert.equal(tag,'B2');
    assert.equal(files.length,2);
    const [type,mode1,mode2,name,old,fresh]=files[0].split('\t');
    assert(type==='M'&&mode1==='0600'&&mode2==='0600');
    assert.equal(decode(name),'notes.txt');
    assert.equal(decode(old),original);
    assert.equal(decode(fresh),original+'step\n');
    const alternate=device();
    await pair(job,alternate,'second');
    const blocked=await post(job,alternate.sign(`A1!${alternate.key}!approve!${second}`));
    assert(blocked.startsWith('R1!conflict!'));
    assert(!exists(job,'next/decision')&&t.actions()===1);
    if(kind==='change'){
      const other=join(job,'other');
      mkdirSync(other,{mode:0o700});
      write(other,'notes.txt','New work');
      assert.equal(cli('--update','2',other),'ok 3');
    }
    const choice=kind==='deny'?'deny':'approve';
    const b=dev.sign(`A1!${dev.key}!${choice}!${second}`);
    const result=await post(job,b);
    if(kind==='oversize'){
      assert(result.startsWith('R1!held!'));
      assert.equal(read(job,'next/reason'),'size');
      assert.equal(cli('--current'),v2);
      assert.equal(t.actions(),2);
      assert.equal(await post(job,b),result);
      assert.equal(t.actions(),2);
      console.log('oversize second result held explicitly; no repeated action');
      return;
    }
    const status=kind==='change'?'stale':'applied';
    assert(result.startsWith(`R1!${status}!`));
    const n=kind==='approve'?2:1;
    assert.equal(t.actions(),n);
    assert.equal(t.alive(),0);
    assert.equal(await post(job,a),receipt);
    assert.equal(await post(job,b),result);
    assert.equal(t.actions(),n);
    assert.equal(readFileSync(join(source,'notes.txt'),'utf8'),original);
    assert.equal(readFileSync(join(v2.slice(2),'notes.txt'),'utf8'),original+'step\n');
    const live=cli('--current');
    if(kind==='approve'){
      assert(live.startsWith('3 '));
      assert.equal(readFileSync(join(live.slice(2),'notes.txt'),'utf8'),original+'step\nstep\n');
    }else if(kind==='deny'){
      assert.equal(live,v2);
      assert.equal(read(job,'next/outcome'),'denied');
    }else assert.equal(read(live.slice(2),'notes.txt'),'New work');
    await stop(host);
    if(kind==='approve'){
      assert.equal(cli('--undo','3'),'ok 4');
      // Keep the durable switch plan but lose the transient result at both boundaries.
      unlinkSync(join(job,'result'));
      unlinkSync(join(job,'next/result'));
    }
    const restarted=await launch(job,args);
    const check=async()=>post(job,dev.sign(`S1!${dev.key}!check!all`));
    const observed=(await check()).split('!');
    assert.equal(observed[3],status);
    if(kind==='approve'){
      assert.equal(observed[8],'changes');
      assert(cli('--current').startsWith('4 '));
    }
    assert.equal(await post(job,a),receipt);
    assert.equal(await post(job,b),result);
    assert.equal(t.actions(),n);
    if(kind==='approve'){
      // Inconsistent records are not proof that the action never started.
      await stop(restarted);
      unlinkSync(join(job,'next/result'));
      unlinkSync(join(job,'next/decision'));
      await launch(job,args);
      assert.equal((await check()).split('!')[3],'unknown');
      assert((await post(job,b)).startsWith('R1!unknown!'));
      assert.equal(t.actions(),n);
    }
    console.log(kind,'same session, new IDs, no inherited permission, actions',n);
  }finally{await t.finish()}
}
if(import.meta.url===new URL('file://'+process.argv[1]).href){
  for(const kind of process.argv.length>2?process.argv.slice(2):['approve','change','deny','binary','invalid','large','invisible','long','oversize'])await exercise(kind);
}
