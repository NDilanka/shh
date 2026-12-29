import {spawnSync} from 'node:child_process';
import {mkdirSync,statSync} from 'node:fs';
import {fixture,hostBinary,launch,device,post,pair,read,write,clean,exists,stop,until} from './harness.mjs';
import {model,command,notes} from './model.mjs';
import assert from 'node:assert/strict';
import {createHash,randomBytes} from 'node:crypto';

const hex=text=>Buffer.from(text).toString('hex');
const hash=text=>createHash('sha256').update(text).digest('hex');
const cases={
  approve: command,
  stale: command,
  deny: command,
  delete:'rm notes.txt',
  rename:'mv notes.txt release.txt',
  tooLarge:'truncate -s 1073741825 full',
  expanded:'truncate -s 49153 expanded.bin',
  permission:'cp notes.txt private.txt && chmod 000 private.txt',
  unavailable:'ln -s notes.txt link.txt',
  managed:'cp notes.txt release.txt && sleep 0.6',
  revert:command,
  held:'cp notes.txt release.txt && sleep 0.5',
  unknown:'cp notes.txt release.txt && sleep 3',
  long:'echo Run >> release.txt && sleep 12',
};
const row=name=>`F\t0600\t${hex(name)}\t${hex(notes)}\n`;
for(const [kind,action] of Object.entries(cases)){
  const dir=fixture();
  const close=await model(dir,action);
  try{
    const host=await launch(dir);
    const cli=(...args)=>spawnSync(hostBinary,args,{cwd:dir,encoding:'utf8'});
    function current() {
      const x=cli('--current');
      assert(!x.status);
      const [,number,path]=x.stdout.trim().match(/^(\d+) (.+)$/);
      return [Number(number),path];
    }
    const [n,input]=current();
    assert.equal(n,1);
    assert.equal(read(input,'notes.txt'),notes.trim());
    if(kind==='managed' || kind==='revert'){
      mkdirSync(`${dir}/new`,{mode:0o700});
      write(dir,'new/notes.txt','New work');
      if(kind==='revert'){
        assert.equal(cli('--update','1',`${dir}/new`).stdout,'ok 2\n');
        assert.equal(cli('--update','2',input).stdout,'ok 3\n');
      }
    }
    const dev=device();
    const q=await pair(dir,dev);
    const [tag,rev,id,cmd,tree,cwd,grant]=q.split('|');
    const [header,file,end]=Buffer.from(tree,'hex').toString().split('\n');
    assert.equal(tag,'Q1');
    assert.equal(rev,hash([id,cmd,tree,cwd,grant].join('|')));
    assert.equal(id,hash(header+'\n'));
    assert.equal(cmd,hex(action));
    assert.equal(cwd,hex('.'));
    assert.equal(grant,hex('one run, write workspace'));
    assert.match(header,/^E1\t01\tlocal\t1\tdroid\t[0-9a-f]+\t[0-9a-f]+\t[0-9a-f]+$/);
    assert.equal(file,`F\t0600\t${hex('notes.txt')}\t${hex(notes)}`);
    assert.equal(end,'');
    assert(!exists(dir,'output/release.txt'));
    if(kind==='stale')write(dir,'work/notes.txt','New work');
    const text=`A1!${dev.key}!${kind==='deny'?'deny':'approve'}!${q}`;
    const answer=dev.sign(text);
    if(kind==='long'){
      const durable=await post(dir,answer);
      assert(durable===`R1!unknown!${q}!${text}`);
      await until(()=>exists(dir,'result'));
      const final=await post(dir,answer);
      assert(final===`R1!applied!${q}!${text}`);
      assert.equal(read(dir,'output/release.txt'),'Run');
      console.log('long: no redelivery; unknown resolved to applied');
      continue;
    }
    const status=['stale','revert'].includes(kind)?'stale':['held','managed','unavailable','tooLarge','permission'].includes(kind)?'held':kind==='unknown'?'unknown':'applied';
    const inFlight=post(dir,answer);
    let receipt;
    if(['held','managed','unknown'].includes(kind)){
      const observed=inFlight.catch(()=>null);
      await until(()=>exists(dir,'output/release.txt'));
      if(kind==='managed'){
        assert.equal(cli('--update','1',dir+'/new').stdout,'ok 2\n');
        assert.equal(cli('--update','1',input).status,3);
      }else if(kind==='held')write(dir,'work/notes.txt','New work');
      else{
        await stop(host);
        assert.equal(await observed,null);
        await launch(dir);
      }
    }
    receipt=kind==='unknown'?await post(dir,answer):await inFlight;
    console.log(kind,receipt.split('!')[1]);
    assert(receipt===`R1!${status}!${q}!${text}`);
    assert((await post(dir,answer))===receipt);
    const nonce=randomBytes(16).toString('hex');
    const snapshot=(await post(dir,dev.sign(`S1!${dev.key}!${nonce}!01`))).split('!');
    assert(snapshot[1]===nonce && snapshot[2]===q && snapshot[3]===status);
    if(['approve','rename','held','unknown','managed'].includes(kind))assert.equal(read(dir,'output/release.txt'),notes.trim());
    else assert(!exists(dir,'output/release.txt'));
    const limits={unavailable:'type',tooLarge:'size',permission:'permission',managed:'changed',held:'changed',unknown:'accepted',deny:'none',expanded:'summary'};
    const available=limits[kind]||(status==='stale'?'changed':'complete');
    assert.equal(snapshot[8],available);
    if(kind==='tooLarge')assert.equal(statSync(`${dir}/output/full`).size,1073741825);
    if(kind==='permission')assert(exists(dir,'output/private.txt'));
    if(kind==='expanded'){
      const [version,tree]=current();
      assert.equal(version,2);
      assert.equal(statSync(`${tree}/expanded.bin`).size,49153);
      continue;
    }
    const expected=status==='stale'?kind==='revert'?row('notes.txt'):`F\t0600\t${hex('notes.txt')}\t${hex('New work')}\n`:available!=='complete'||kind==='delete'?'':(kind==='rename'?'':row('notes.txt'))+row('release.txt');
    assert.equal(snapshot[7],hex(expected));
    if(['rename','delete'].includes(kind))assert(!exists(dir,'output/notes.txt'));
    assert.equal(read(dir,'work/notes.txt'),kind==='held'||kind==='stale'?'New work':notes.trim());
    assert(!exists(dir,'work/release.txt'));
    const [published,path]=current();
    if(['approve','rename','delete'].includes(kind)){
      assert.equal(published,2);
      assert.equal(exists(path,'notes.txt'),kind==='approve');
      assert.equal(exists(path,'release.txt'),kind!=='delete');
      if(kind!=='delete')assert.equal(read(path,'release.txt'),notes.trim());
    } else if(kind==='managed'){
      assert.equal(published,2);
      assert.equal(read(path,'notes.txt'),'New work');
      assert(!exists(path,'release.txt'));
    } else if(kind==='revert'){
      assert.equal(published,3);
      assert.equal(read(path,'notes.txt'),notes.trim());
    } else assert.equal(published,1);
    assert.equal(read(input,'notes.txt'),notes.trim());
    assert(!exists(input,'release.txt'));
    if(kind!=='unknown'){
      await stop(host);
      await launch(dir);
      assert((await post(dir,answer))===receipt);
    }
  }finally{close();await clean(dir)}
}
