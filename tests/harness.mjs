import {spawn} from 'node:child_process';
import assert from 'node:assert/strict';
import {mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {resolve, join} from 'node:path';
import {once} from 'node:events';
import {setTimeout as delay} from 'node:timers/promises';
import {generateKeyPairSync, sign, verify, createPublicKey, randomBytes} from 'node:crypto';

export const hostBinary=resolve(process.env.SHH_HOST||'build/shh-host');
export const origin='http://127.0.0.1:49518';
export const hosts=new Set();
export const read=(dir,file)=>readFileSync(join(dir,file),'utf8').trim();
export const write=(dir,file,text)=>writeFileSync(join(dir,file),text,{mode:0o600});
export const exists=(dir,file)=>existsSync(join(dir,file));
export async function until(fn, timeout=10000){
  const end=Date.now()+timeout;
  do { if(await fn())return; await delay(50) }while(Date.now()<end);
  throw Error('Condition did not become true');
}
export async function launch(dir,args=['--fixture'],publicRoot=resolve('public')){
  assert(process.env.SHH_BWRAP&&process.env.SHH_DROID);
  const p=spawn(hostBinary,args,{
    cwd:dir,stdio:['ignore','ignore','inherit'],env:{...process.env,SHH_DATA:dir,SHH_PUBLIC:publicRoot},
  });
  hosts.add(p);
  p.once('exit',()=>hosts.delete(p));
  await until(async()=>{
    if(p.exitCode!==null)throw Error('Host exited early');
    try{return (await fetch(origin,{signal:AbortSignal.timeout(200)})).ok}catch{return false}
  });
  return p;
}
export async function stop(p){
  if(!hosts.has(p))return;
  const exited=once(p,'exit');
  p.kill('SIGKILL');
  await exited;
  await delay(250);
}
export function fixture(){return mkdtempSync(join(tmpdir(),'shh-case-'))}
export async function clean(dir){
  for(const p of hosts)await stop(p);
  rmSync(dir,{recursive:true,force:true});
}
export function device(){
  const {publicKey,privateKey}=generateKeyPairSync('ed25519');
  const key=publicKey.export({format:'der',type:'spki'}).subarray(-32).toString('hex');
  return {key,sign:text=>`${text}~${sign(null,Buffer.from(text),privateKey).toString('hex')}`};
}
export function verified(dir,envelope){
  const [text,sig,extra]=envelope.split('~');
  const pub=createPublicKey({type:'spki',format:'der',key:Buffer.from('302a300506032b6570032100'+read(dir,'identity'),'hex')});
  if(extra!==undefined||!sig||!verify(null,Buffer.from(text),pub,Buffer.from(sig,'hex')))throw Error('Bad host proof');
  return text;
}
export async function post(dir,body,expected=200){
  const r=await fetch(origin+'/api',{method:'POST',headers:{'X-SHH':'1'},body,signal:AbortSignal.timeout(35000)});
  assert.equal(r.status,expected);
  if(r.ok)return verified(dir,await r.text());
}
export async function pair(dir,d,slot='invite'){
  const nonce=randomBytes(16).toString('hex');
  const snapshot=(await post(dir,d.sign(`P1!${d.key}!${read(dir,slot)}!${nonce}`))).split('!');
  assert(snapshot[0]==='V1'&&snapshot[1]===nonce);
  return snapshot[2];
}
