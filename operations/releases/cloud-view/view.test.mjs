import test from 'node:test';import assert from 'node:assert/strict';import {summarize,TTL} from './view.mjs';
const now=Date.now(),observedAt=new Date(now-1000).toISOString();
const domain=()=>({sync:{synced:2,drifted:0,failed:0,unknown:0},health:{healthy:1,unhealthy:0,unknown:0},observation:{status:'current'},operations:{status:'succeeded'}});
const snapshot=()=>({schema:2,complete:true,observedAt,domains:[domain(),domain()]});
test('summarizes the existing public snapshot',()=>{const result=summarize(snapshot(),now);assert.equal(result.state,'healthy');assert.equal(result.healthy,2);assert.equal(result.synced,4);assert.equal(result.attention,0);});
test('failed synchronization or unhealthy runtime raises the banner',()=>{const input=snapshot();input.domains[0].sync.failed=1;input.domains[0].health.unhealthy=1;const result=summarize(input,now);assert.equal(result.state,'critical');assert.equal(result.attention,2);});
test('unknown observation degrades and stale snapshots become unavailable',()=>{const input=snapshot();input.domains[0].observation.status='unavailable';assert.equal(summarize(input,now).state,'degraded');input.observedAt=new Date(now-TTL).toISOString();assert.equal(summarize(input,now).state,'unknown');});
