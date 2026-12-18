import test from 'node:test';
import assert from 'node:assert/strict';
import {scopedThread, threadGrants} from './app/hive.mjs';

const user = {sub: 'user', groups: ['re8ch:codex:thread:A:observe', 're8ch:codex:thread:B:interrupt']};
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
