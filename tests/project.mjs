import {spawnSync,spawn} from 'node:child_process';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdirSync,statSync,openSync,closeSync,writeSync,symlinkSync,existsSync,lstatSync,readdirSync,unlinkSync,readFileSync,readlinkSync,watch} from 'node:fs';
import {join} from 'node:path';
import {model} from './model.mjs';
import {device,read,write,fixture,launch,stop,clean,pair,post,hostBinary,until} from './harness.mjs';

function run(dir,...args){
  const cmd=spawnSync(hostBinary,args,{cwd:dir,encoding:'utf8',timeout:60000});
  if(cmd.status!==0)throw Error(`CLI ${args[0]} failed: ${cmd.stderr?.slice(0,200)}`);
  return cmd.stdout.trim();
}
async function independentHash(path) {
  const cmd=spawn('/usr/bin/tar',['--format=gnu','--numeric-owner','--hard-dereference','--sort=name','--mtime=@0','--no-acls','--no-xattrs','-C',path,'-cf','-','.'],{stdio:['ignore','pipe','inherit'],env:{PATH:'/usr/bin:/bin',LC_ALL:'C'}});
  const result=new Promise(resolve=>cmd.once('exit',resolve));
  const sha=createHash('sha256');
  for await (const bytes of cmd.stdout)sha.update(bytes);
  assert.equal(await result,0);
  return sha.digest('hex');
}
const sha=bytes=>createHash('sha256').update(bytes).digest('hex');
function files(root) {
  const entries=new Map();
  function visit(path){
    const full=join(root,path);
    const st=lstatSync(full);
    const data={mode:st.mode&0o7777,uid:st.uid,gid:st.gid};
    if(st.isDirectory()){
      entries.set(path,{...data,type:'directory'});
      for(const name of readdirSync(full).sort())visit(join(path,name));
    }else if(st.isFile()){
      const raw=readFileSync(full);
      entries.set(path,{...data,type:'file',size:raw.length,sha:sha(raw)});
    }else if(st.isSymbolicLink()){
      entries.set(path,{...data,type:'link',target:readlinkSync(full)});
    }else throw Error('Unsupported file');
  }
  visit('');
  return entries;
}
function compare(actual,expected){
  assert.equal(actual.size,expected.size);
  for(const [path,value] of expected)assert.deepEqual(actual.get(path),value,`Unexpected file: ${path}`);
}
function outputTree(input){
  const out=new Map(input);
  const old=input.get('README.md');
  out.set('release.txt',{...old,mode:0o600});
  out.set('README.md',{...old,size:7,sha:sha('changed')});
  out.set('moved.txt',input.get('LICENSE.txt'));
  out.delete('LICENSE.txt');
  out.delete('package.json');
  return out;
}
const disk=dir=>Number(spawnSync('/usr/bin/du',['-sB1',dir],{encoding:'utf8'}).stdout.split('\t')[0]);
const dir=fixture(),project=join(dir,'managed');
mkdirSync(project,{mode:0o700});
const source=process.env.SHH_TEST_TREE||join(dir,'source');
const giant=!!process.env.SHH_TEST_TREE;
if(!giant){
  mkdirSync(source,{mode:0o700});
  for(let n=0;n<100;n++)write(source,`item-${n}`,`row ${n}\n`+'-'.repeat(4096));
  write(source,'README.md','Reviewed source\n');
  write(source,'LICENSE.txt','Trial\n');
  write(source,'package.json','{}\n');
  symlinkSync('LICENSE.txt',join(source,'license-link'));
}
const original=read(source,'README.md');
const first=performance.now();
const input=files(source);
const regular=[...input.values()].filter(x=>x.type==='file');
const beforeTar=performance.now();
const expected=await independentHash(source);
console.log('reader ms',Math.round(beforeTar-first),'tar check ms',Math.round(performance.now()-beforeTar),
  'regular files',regular.length,'bytes',regular.reduce((n,x)=>n+x.size,0),'entries inc root',input.size);
try{
  const start=performance.now();
  const imported=run(project,'--import',source);
  assert(imported===`1 ${expected}`);
  console.log('import verified ms',Math.round(performance.now()-start));
  const baseline=run(project,'--current').slice(2);
  if(!giant){
    assert.throws(()=>run(dir,'--project',project,'0'.repeat(64)));
    assert.throws(()=>run(dir,'--project',project));
    assert(!existsSync(join(dir,'question')));
    const bad=join(dir,'bad');
    mkdirSync(bad,{mode:0o700});
    symlinkSync('../outside',join(source,'external'));
    assert.throws(()=>run(bad,'--import',source));
    unlinkSync(join(source,'external'));
    assert(!existsSync(join(bad,'workspace')));
  }
  if(giant)console.log('managed bytes after import',disk(project));
  const old=giant?null:openSync(join(source,'README.md'),'r+');
  for(const kind of giant?['commit']:['missing','dirty','deny','stale','links','late','commit']){
    const state=join(dir,kind);
    mkdirSync(state,{mode:0o700});
    let watcher;
    const action=kind==='links'?'ln README.md duplicate':kind==='late'?'cp README.md release.txt && sleep 1':
      'cp README.md release.txt && chmod 600 release.txt && printf changed > README.md && mv LICENSE.txt moved.txt && rm package.json';
    const close=await model(state,action);
    try{
      const started=performance.now();
      const events={};
      watcher=watch(state,(_,file)=>{
        if(['question','decision','accepted','outcome','switch','result','cleaned'].includes(file)
            &&existsSync(join(state,file)))events[file]??=Math.round(performance.now()-started);
      });
      const p=await launch(state,['--project',project,expected]);
      const ready=performance.now();
      const signer=device();
      const q=await pair(state,signer);
      const rows=Buffer.from(q.split('|')[4],'hex').toString().split('\n');
      assert.equal(rows[1],`B1\t${expected}`);
      assert.equal(rows.length,3);
      assert(read(state,'invite').endsWith('.'+expected));
      if(!giant){
        const unpinned=device();
        const token=read(state,'second').split('.')[0];
        const snapshot=await post(state,unpinned.sign(`P1!${unpinned.key}!${token}!nonce`));
        assert(snapshot.split('!')[2]===q);
        assert.equal(await pair(state,unpinned,'second'),q);
        await post(state,unpinned.sign(`A1!${unpinned.key}!approve!${q}`),403);
        assert(!existsSync(join(state,'decision')));
        assert.throws(()=>run(state,'--project',project,'1'.repeat(64)));
      }
      if(kind==='missing')unlinkSync(join(state,'selected'));
      if(kind==='dirty')write(state,'upper/extra','not reviewed');
      if(kind==='stale')writeSync(old,'Different source',0,'utf8');
      const body=signer.sign(`A1!${signer.key}!${kind==='deny'?'deny':'approve'}!${q}`);
      const sent=performance.now();
      const receipt=post(state,body);
      if(kind==='late'){
        await until(()=>existsSync(join(state,'upper/release.txt')));
        write(source,'README.md','Local edit during run\n');
      }
      const result=await receipt;
      const status=result.split('!')[1];
      console.log(kind,status,'ready ms',Math.round(sent-started),'answer ms',Math.round(performance.now()-sent));
      if(kind==='missing'||kind==='dirty'||kind==='stale'){
        assert.equal(status,'stale');
        assert.equal(read(baseline,'README.md'),original);
        assert.equal(run(project,'--current').slice(0,2),'1 ');
        assert(!existsSync(join(state,'accepted')));
        if(kind==='stale'){
          writeSync(old,'Reviewed source\n',0,'utf8');
          closeSync(old);
        }
      }else if(kind==='deny'){
        assert.equal(status,'applied');
        assert.equal(read(state,'outcome'),'denied');
        assert.equal(run(project,'--current').slice(0,2),'1 ');
      }else if(kind==='late'||kind==='links'){
        assert.equal(status,'held');
        assert.equal(run(project,'--current').slice(0,2),'1 ');
        assert(existsSync(join(state,'upper')));
        assert.equal(read(state,'reason'),kind==='late'?'changed':'type');
        if(kind==='late'){
          assert.equal(read(source,'README.md'),'Local edit during run');
          assert.equal(read(state,'output/release.txt'),original);
          write(source,'README.md','Reviewed source\n');
        }
      }else{
        assert.equal(status,'applied');
        const received=performance.now();
        const snapshot=(await post(state,signer.sign(`S1!${signer.key}!reply!all`))).split('!');
        const now=performance.now();
        assert(snapshot[1]==='reply'&&snapshot[2]===q&&snapshot[3]==='applied'&&snapshot[6]==='completed');
        assert.equal(snapshot[8],'changes');
        const changes=Buffer.from(snapshot[7],'hex').toString().trim().split('\n').map(line=>{
          const [change,,,hex]=line.split('\t');
          return [change,Buffer.from(hex,'hex').toString()];
        });
        assert.deepEqual(changes,[['Removed','LICENSE.txt'],['Changed','README.md'],['Added','moved.txt'],['Removed','package.json'],['Added','release.txt']]);
        assert.equal(await post(state,body),result);
        console.log('ms relative to launch',JSON.stringify({...events,ready:Math.round(ready-started),
          sent:Math.round(sent-started),receipt:Math.round(received-started),snapshot:Math.round(now-started),
          replay:Math.round(performance.now()-started)}),'signed question bytes',q.length);
        const verifyStart=performance.now();
        const current=run(project,'--current');
        assert(current.startsWith('2 '));
        const latest=current.slice(2);
        assert.equal(read(latest,'README.md'),'changed');
        assert.equal(read(latest,'release.txt'),original);
        assert.equal(read(baseline,'README.md'),original);
        assert(existsSync(join(latest,'moved.txt'))&&!existsSync(join(latest,'LICENSE.txt')));
        assert(!existsSync(join(latest,'package.json')));
        assert.equal(await independentHash(source),expected);
        const expectedFiles=outputTree(input);
        compare(files(latest),expectedFiles);
        compare(files(baseline),input);
        compare(files(source),input);
        console.log('all entries checked: result, managed baseline and original ms',Math.round(performance.now()-verifyStart));
        const unchanged=giant?'.gitignore':'item-4';
        assert.equal(statSync(join(baseline,unchanged)).ino,statSync(join(latest,unchanged)).ino);
        if(!giant){
          assert.throws(()=>run(project,'--export','source'));
          assert.equal(read(source,'README.md'),original);
          const publish=()=>new Promise(resolve=>{
            const child=spawn(hostBinary,['--export','review-copy'],{cwd:project,stdio:'ignore'});
            child.once('exit',resolve);
          });
          const exits=await Promise.all([publish(),publish()]);
          assert.equal(exits.filter(code=>code===0).length,1);
          assert(!readdirSync(dir).some(f=>f.startsWith('.shh-export-')));
          assert.throws(()=>run(project,'--export','review-copy'));
          assert(lstatSync(join(dir,'review-copy')).isDirectory());
          assert.equal(read(dir,'review-copy/README.md'),'changed');
          compare(files(join(dir,'review-copy')),expectedFiles);
          write(dir,'review-copy/item-4','edited locally');
          assert.notEqual(read(latest,'item-4'),'edited locally');
          assert.equal(run(project,'--undo','2'),'ok 3');
          assert.throws(()=>run(project,'--undo','2'));
          assert.equal(run(project,'--current'),`3 ${baseline}`);
        }
      }
      if(!['missing','late','links'].includes(kind)){
        await until(()=>existsSync(join(state,'cleaned')));
        assert(!existsSync(join(state,'upper'))&&!existsSync(join(state,'scratch')));
        assert.equal(read(state,'retired'),expected);
      }
      if(giant)console.log('managed bytes after cleanup',disk(project),'job bytes',disk(state));
      await stop(p);
    }finally{watcher?.close();close()}
  }
}finally{await clean(dir)}
