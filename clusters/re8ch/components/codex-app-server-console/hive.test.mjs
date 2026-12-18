import test from 'node:test';
import assert from 'node:assert/strict';
import {organizationIdentity, scopedThread, threadGrants} from './app/hive.mjs';

const user = {sub: 'user', groups: ['re8ch:member', 're8ch:codex:thread:A:observe', 're8ch:codex:thread:B:interrupt']};
const rpc = async (method, {threadId}) => ({thread: {id: threadId, path: '/private',
  turns: [{id:'current', status:'inProgress', items:['private']}]}});

test('missing principal and foreign organization cannot observe', () => {
  assert.equal(threadGrants({groups:user.groups}).size, 0);
  assert.equal(threadGrants({sub:'u', groups:['admin:codex:thread:A:observe']}).size, 0);
});

test('ungranted target, action or method fails before transport', async () => {
  for (const body of [{threadId:'C', action:'observe'}, {threadId:'A', action:'interrupt'},
    {threadId:'B', action:'turn/start'}]) {
    assert.equal((await scopedThread(user, body, assert.fail))[0], 403);
  }
});

test('observe omits thread details and item contents', async () => {
  assert.deepEqual(await scopedThread(user, {action:'observe', threadId:'A'}, rpc),
    [200, {threadId:'A', active:'current', turns:[{id:'current', status:'inProgress'}]}]);
});

test('interrupt pinned to active turn', async () => {
  const body = {threadId:'B', action:'interrupt', turnId:'old'};
  assert.equal((await scopedThread(user, body, rpc))[0], 409);
  const calls = [];
  const result = await scopedThread(user, {...body, turnId:'current', cwd:'/private'}, (method, params) => {
    calls.push([method, params]);
    return rpc(method, params);
  });
  assert.equal(result[0], 200);
  assert.deepEqual(calls[1], ['turn/interrupt', {threadId:'B', turnId:'current'}]);
});

const grant = action => ({sub: 'member', groups: ['re8ch:member', 're8ch:codex:thread:A:' + action]});
const msg = {threadId:'A', text:'hello', turnId:'current', subject:'fake', cwd:'/root'};
test('history projects conversation text only', async () => {
  const read = async () => ({thread:{id:'A', turns:[{id:'1', status:'completed', items:[
    {type:'userMessage', content:[{type:'text', text:'ask'}, {type:'image', url:'hidden'}]},
    {type:'agentMessage', text:'answer'}, {type:'reasoning', text:'hidden'},
    {type:'commandExecution', text:'hidden'}
  ]}]}});
  const [, data] = await scopedThread(grant('history'), {...msg, action:'observe'}, read);
  assert.deepEqual(data.turns[0].messages,[{role:'User', text:'ask'}, {role:'Agent', text:'answer'}]);
  assert.equal((await scopedThread(grant('history'), {...msg, action:'send'}, assert.fail))[0],403);
});

test('steer is separate from sending and bound to server-side principal and live turn', async () => {
  const body = {...msg, action:'steer'};
  assert.equal((await scopedThread(grant('send'), body, assert.fail))[0],403);
  assert.equal((await scopedThread(grant('steer'), {...body,turnId:'old'}, rpc))[0],409);
  assert.equal((await scopedThread(grant('steer'),body, async () => ({thread:{id:'B'}})))[0],409);
  const calls = [];
  await scopedThread(grant('steer'), body, (method, params) => {
    calls.push([method, params]);
    return rpc(method, params);
  });
  assert.deepEqual(calls[1],['turn/steer', {threadId:'A', expectedTurnId:'current',
    input:[{type:'text', text:'[Hive "member"]\nhello'}]}]);
});

test('send starts an idle thread only', async () => {
  const body = {...msg, action:'send'};
  assert.equal((await scopedThread(grant('send'), body, rpc))[0],409);
  const calls = [];
  await scopedThread(grant('send'),body, async (method, params) => {
    calls.push([method, params]);
    return {thread:{id:'A',status:{type:'idle'},turns:[]}};
  });
  assert.deepEqual(calls[1],['turn/start',{threadId:'A',input:[{type:'text',text:'[Hive "member"]\nhello'}]}]);
});

import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
test('switching threads clears draft, transcript and control privileges', async () => {
  const html = readFileSync(new URL('./app/index.html', import.meta.url), 'utf8');
  const script = html.split('<script>')[1].split('</script>')[0];
  const elements = Object.fromEntries([...html.matchAll(/ id="(\w+)"/g)].map(m =>
    [m[1], {replaceChildren(){}, addEventListener(){}}]));
  const context = {document:{getElementById:id => elements[id]}, Option: class {},
    fetch: async () => ({ok:true, json:async () => ({active:'current', turns:[{id:'1',
      status:'inProgress', messages:[{role:'User', text:elements.thread.value}]}]})})};
  runInNewContext(script.replace('    authenticate();',''),context);
  Object.assign(elements.thread,{value:'A',selectedIndex:0});
  context.setupHive([{id:'A', actions:['interrupt','steer']},{id:'B',actions:['observe']}]);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(elements.interrupt.hidden,false);
  assert.equal(elements.compose.hidden,false);
  elements.message.value = 'private';
  Object.assign(elements.thread,{value:'B',selectedIndex:1});
  await elements.thread.onchange();
  assert.equal(elements.message.value,'');
  assert.equal(elements.interrupt.hidden,true);
  assert.equal(elements.compose.hidden,true);
  assert.ok(!elements.turns.textContent.includes('User · A'));
});

test('organization removal revokes retained thread grants and unscoped operator roles', () => {
  const roles = new Set(['re8ch:admin', 'platform:admin', 'service:codex:operator']);
  assert.equal(organizationIdentity(user, roles), user);
  const stale = {...user, groups: user.groups.filter(g => g !== 're8ch:member')};
  assert.equal(organizationIdentity(stale, roles), null);
  assert.equal(organizationIdentity({...stale, groups:[...stale.groups, 'platform:admin']}, roles), null);
  const admin = {sub:'op', groups:['re8ch:admin']};
  assert.equal(organizationIdentity(admin, roles), admin);
  assert.equal(organizationIdentity({groups:admin.groups}, roles), null);
});
