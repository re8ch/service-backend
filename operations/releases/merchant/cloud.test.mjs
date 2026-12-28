import assert from 'node:assert/strict';
import {test} from 'node:test';
import {request} from 'node:http';
import {once} from 'node:events';
import {mkdtempSync,rmSync,statSync} from 'node:fs';
import {listenCloud} from './cloud.mjs';

test('dedicated socket accepts only exact actions and no caller inputs',async t=>{
  const dir=mkdtempSync('/tmp/merchant-');
  const socketPath=dir+'/sock';
  const calls=[];
  const server=listenCloud(async(action,res)=>{calls.push(action);res.end('{}')},socketPath);
  t.after(()=>{server.close();rmSync(dir,{recursive:true,force:true})});
  await once(server,'listening');
  assert.equal(statSync(socketPath).mode&0o777,0o660);
  const send=(path,body='',headers={},method='POST')=>new Promise((resolve,reject)=>{
    const req=request({socketPath,path,method,headers,agent:false},res=>{res.resume();resolve(res.statusCode)});
    req.on('error',reject);
    req.end(body);
  });
  for(const name of ['observe','open','home']) assert.equal(await send('/agent/'+name),200);
  assert.equal(await send('/agent/observe','{}'),200);
  for(const path of ['/agent/observe?account=B','/agent/take','/agent/login','/view','/agent/../open'])
    assert.equal(await send(path),400);
  assert.equal(await send('/agent/open','{"url":"x"}'),400);
  assert.equal(await send('/agent/open','',{authorization:'Bearer test'}),400);
  assert.equal(await send('/agent/open','',{},'GET'),400);
  assert.deepEqual(calls,['observe','open','home','observe']);
});
