import {createServer} from 'node:http';
import {networkInterfaces} from 'node:os';
import {mkdirSync} from 'node:fs';
import {once} from 'node:events';
import assert from 'node:assert/strict';
import {write} from './harness.mjs';

export const command='cp notes.txt release.txt';
export const notes='Checkout v2.4\nFix cart totals on mobile.\n';

export async function model(dir, action=command) {
  assert.deepEqual(Object.keys(networkInterfaces()), ['lo'], 'Run inside a fresh network namespace');
  mkdirSync(`${dir}/work`, {mode:0o700});
  write(dir,'work/notes.txt',notes);
  const actions=Array.isArray(action)?action:[action];
  let index=0,resumed=false;
  const server=createServer(async (req,res)=>{
    const chunks=[];
    for await(const part of req)chunks.push(part);
    const {messages,tools}=JSON.parse(Buffer.concat(chunks));
    const last=messages.at(-1);
    res.writeHead(200,{'Content-Type':'text/event-stream'});
    const send=(delta,finish_reason=null)=>res.write('data: '+JSON.stringify({
      id:'chatcmpl-demo',model:'fixture',created:1,object:'chat.completion.chunk',
      choices:[{index:0,delta,finish_reason}],
    })+'\n\n');
    send({role:'assistant'});
    const step=actions[index];
    const expected=index===0?'Record isolated marker':'Continue the isolated work';
    if(tools?.length && step && last.role==='user' && JSON.stringify(last.content).includes(expected)){
      if(index===1){
        const history=JSON.stringify(messages.slice(0,-1));
        const priorCall=messages.some(m=>m.role==='assistant'&&m.tool_calls?.some(c=>JSON.parse(c.function.arguments).command===actions[0]));
        resumed=history.includes('Record isolated marker')&&priorCall&&messages.some(m=>m.role==='tool');
      }
      const id=index++===0?'call_demo':'call_follow';
      const args={command:step,timeout:20,riskLevel:'medium',summary:'Copy release notes'};
      send({tool_calls:[{index:0,id,type:'function',function:{name:'Execute',arguments:JSON.stringify(args)}}]});
      send({},'tool_calls');
    }else{
      send({content:'Acknowledged.'});send({},'stop');
    }
    res.end('data: [DONE]\n\n');
  });
  server.listen(5114,'127.0.0.1');
  await once(server,'listening');
  return Object.assign(()=>{server.close();server.closeAllConnections()},{resumed:()=>resumed});
}
