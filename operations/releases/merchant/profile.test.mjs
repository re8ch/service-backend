import test from 'node:test';
import assert from 'node:assert/strict';
import {profile,gate} from './profile.mjs';
import {readFileSync} from 'node:fs';
test('exact reviewed destinations',()=>{
 const routes=JSON.parse(readFileSync(new URL('./destinations.json',import.meta.url)));
 assert.equal(Object.keys(routes).length,18);
 assert.equal(Object.values(routes).flatMap(Object.keys).length,21);
 for(const [id,targets] of Object.entries(routes)){
   const p=profile(id,'a');
   for(const name of Object.keys(targets))assert.equal(p.classify(p.address(name)),name);
   for(const name of ['__proto__','constructor','https://example.org',null,[]])assert.throws(()=>p.address(name));
   assert.equal(p.classify('https://other.example/?code=x'),'private');
 }
 assert.throws(()=>profile('constructor','a'));
 assert.throws(()=>profile('wed2c','../../'));
});
test('default manual, take blocks concurrent automation and masks in-flight results',async()=>{
 const run=gate(),fn=()=>200;
 assert.equal(await run('agent/observe',fn),409);
 await run('resume');
 assert.equal(await run('operator/view',fn),409);
 let done;
 const active=run('agent/open',()=>new Promise(resolve=>done=resolve));
 assert.equal(await run('take'),409);
 done(200);
 assert.equal(await active,409);
 assert.equal(await run('agent/open',fn),409);
 assert.equal(await run('operator/view',fn),200);
});
