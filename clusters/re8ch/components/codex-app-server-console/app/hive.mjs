// Grants are scoped to this console's single configured App Server.
export function threadGrants(identity) {
  const groups = Array.isArray(identity?.groups) ? identity.groups : [];
  const grants = new Map();
  if (!(identity?.sub || identity?.subject)) return grants;
  for (const group of groups) {
    if (typeof group !== 'string') continue;
    const match = /^re8ch:codex:thread:([a-zA-Z0-9_-]{1,128}):(observe|interrupt)$/.exec(group);
    if (!match) continue;
    const [, id, action] = match;
    grants.set(id, grants.get(id) === true || action === 'interrupt');
  }
  return grants;
}

export async function scopedThread(identity, body, rpc) {
  const {threadId, action, turnId} = body || {};
  const grants = threadGrants(identity);
  if (!grants.has(threadId) || !['observe', 'interrupt'].includes(action) ||
      (action === 'interrupt' && !grants.get(threadId))) {
    return [403, {error: 'thread_forbidden'}];
  }
  const {thread} = await rpc('thread/read', {threadId, includeTurns: true});
  if (thread?.id !== threadId) return [409, {error: 'thread_changed'}];
  const latest = thread.turns?.at(-1);
  const active = latest?.status === 'inProgress' ? latest.id : null;
  if (action === 'interrupt') {
    if (!active || turnId !== active) return [409, {error: 'turn_changed'}];
    await rpc('turn/interrupt', {threadId, turnId});
    return [200, {requested: true}];
  }
  // Observation never exposes raw items, prompts, paths or model reasoning.
  return [200, {threadId, active, turns: (thread.turns || []).slice(-20)
    .map(({id, status}) => ({id, status}))}];
}
