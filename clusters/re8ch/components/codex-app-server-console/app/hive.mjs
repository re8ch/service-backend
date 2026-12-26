// A stale thread grant must never preserve access after organization removal.
export function organizationIdentity(user, operatorGroups) {
  if (!(user?.subject || user?.sub) || !Array.isArray(user.groups)) return null;
  return user.groups.some(group => group === 're8ch:member' ||
    (typeof group === 'string' && group.startsWith('re8ch:') && operatorGroups.has(group))) ? user : null;
}

// Grants are scoped to this console's single configured App Server.
export function threadGrants(identity) {
  const groups = Array.isArray(identity?.groups) ? identity.groups : [];
  const grants = new Map();
  if (!(identity?.sub || identity?.subject)) return grants;
  for (const group of groups) {
    if (typeof group !== 'string') continue;
    const match = /^re8ch:codex:thread:([a-zA-Z0-9_-]{1,128}):(observe|history|send|steer|interrupt)$/.exec(group);
    if (!match) continue;
    const [, id, action] = match;
    if (!grants.has(id)) grants.set(id, new Set(['observe']));
    grants.get(id).add(action);
  }
  return grants;
}

export async function scopedThread(identity, body, rpc) {
  const {threadId, action, turnId} = body || {};
  const grants = threadGrants(identity).get(threadId);
  if (!grants?.has(action) || action === 'history') return [403, {error: 'thread_forbidden'}];
  const {thread} = await rpc('thread/read', {threadId, includeTurns: true});
  if (thread?.id !== threadId) return [409, {error: 'thread_changed'}];
  const latest = thread.turns?.at(-1);
  const active = latest?.status === 'inProgress' ? latest.id : null;
  if (action === 'observe') {
    const turns = (thread.turns || []).slice(-20).map(({id, status, items}) => {
      const turn = {id, status};
      if (grants.has('history')) {
        turn.messages = (items || []).flatMap(item => {
          if (item.type === 'agentMessage' && typeof item.text === 'string')
            return [{role: 'Agent', text: item.text}];
          if (item.type !== 'userMessage') return [];
          return (item.content || []).filter(c => c.type === 'text' && typeof c.text === 'string')
            .map(c => ({role: 'User', text: c.text}));
        });
      }
      return turn;
    });
    return [200, {threadId, active, turns}];
  }
  if (action === 'send') {
    if (active || thread.archived || thread.status?.type !== 'idle')
      return [409, {error: 'thread_not_idle'}];
  } else if (!active || active !== turnId) {
    return [409, {error: 'turn_changed'}];
  }
  if (action === 'interrupt') {
    await rpc('turn/interrupt', {threadId, turnId});
  } else {
    if (typeof body.text !== 'string' || !body.text.trim() || body.text.length > 8192)
      return [400, {error: 'invalid_message'}];
    const actor = identity.subject || identity.sub;
    const input = [{type:'text', text:'[Hive ' + JSON.stringify(actor) + ']\n' + body.text}];
    if (action === 'steer') await rpc('turn/steer', {threadId, expectedTurnId: active, input});
    else await rpc('turn/start', {threadId, input});
  }
  return [200, {requested: true}];
}
