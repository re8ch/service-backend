import {createHash} from 'node:crypto';
import {readFileSync,writeFileSync,lstatSync} from 'node:fs';
import {spawnSync} from 'node:child_process';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
const repositories=new Set(['re8ch/service-backend','strata-silica/storage-gitops','siren-observer/observability-gitops']);
const agents=new Set('aurora eclipse magnetar nebula pulsar quasar redshift solaris supernova zenith'.split(' ').map(x=>'centurion-'+x));
export function validateTask(input){
 const repository=input.repository||'re8ch/service-backend', revision=input.revision||input.callerRevision;
 if(!repositories.has(repository)||!agents.has(input.agent))throw Error('unreviewed task owner');
 if(!/^[a-f0-9]{40}$/.test(revision||''))throw Error('immutable source revision required');
 if(repository!=='re8ch/service-backend'&&!input.revision)throw Error('foreign source revision required');
 const mode=input.mode||'assess';if(!['assess','patch'].includes(mode))throw Error('unsupported task mode');
 const context=input.context||'';if(Buffer.byteLength(context)>32768||context.includes('\0'))throw Error('task context exceeds boundary');
 const url=new URL(input.sourceUrl);if(url.protocol!=='https:'||url.hostname!=='github.com'||url.username||url.password||url.search||!url.pathname.startsWith('/'+repository+'/issues/'))throw Error('source issue must belong to exact repository');
 if(!new RegExp('^/'+repository.replaceAll('.','\\.')+'/issues/[1-9][0-9]*$').test(url.pathname)|| (url.hash&&!/^#issuecomment-[0-9]+$/.test(url.hash)))throw Error('unsupported source issue URL');
 return {repository,revision,agent:input.agent,mode,sourceUrl:url.href,contextSHA256:createHash('sha256').update(context).digest('hex')};
}
function git(root,args){const p=spawnSync('git',['-C',root,...args],{encoding:'utf8',maxBuffer:2*1024*1024});if(p.status!==0)throw Error('fixed source check failed');return p.stdout;}
export function collectPatch(root){
 const untracked=git(root,['ls-files','--others','--exclude-standard','-z']).split('\0').filter(Boolean);
 if(untracked.length>64)throw Error('too many new task files');
 for(const name of untracked){if(!lstatSync(resolve(root,name)).isFile()||/(^|\/)(\.env(?:\.|$)|[^/]*\.(?:pem|key)$)/i.test(name))throw Error('unreviewed task file');}
 if(untracked.length)git(root,['add','-N','--',...untracked]);
 git(root,['diff','--check']);const patch=git(root,['diff','--binary','HEAD','--']);
 if(Buffer.byteLength(patch)>512*1024||/-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|\bsk-[a-zA-Z0-9_-]{24,}/.test(patch))throw Error('patch exceeds artifact privacy boundary');
 return patch;
}
if(process.argv[1]&&import.meta.url===pathToFileURL(resolve(process.argv[1])).href){
 const action=process.argv[2];
 if(action==='prepare'){
  const context=process.env.AGENT_TASK_CONTEXT||'';
  const value=validateTask({repository:process.env.AGENT_SOURCE_REPOSITORY,revision:process.env.AGENT_SOURCE_REVISION,callerRevision:process.env.GITHUB_SHA,agent:process.env.FEDERATION_AGENT_REF,mode:process.env.AGENT_TASK_MODE,sourceUrl:process.env.FEDERATION_SOURCE_URL,context});
  writeFileSync('agent-task-context.md',context,{mode:0o600});writeFileSync('agent-task-source.json',JSON.stringify(value,null,2));
  if(process.env.GITHUB_OUTPUT)writeFileSync(process.env.GITHUB_OUTPUT,`repository=${value.repository}\nrevision=${value.revision}\nmode=${value.mode}\n`,{flag:'a'});
 }else if(action==='collect'){
  const source=JSON.parse(readFileSync('agent-task-source.json','utf8')),root=resolve('task-source');
  if(git(root,['rev-parse','HEAD']).trim()!==source.revision)throw Error('task source revision changed');
  const patch=collectPatch(root);if(source.mode==='assess'&&patch)throw Error('read-only task modified source');
  writeFileSync('agent-task.patch',patch);writeFileSync('agent-task-receipt.json',JSON.stringify({...source,patchSHA256:createHash('sha256').update(patch).digest('hex'),hasChanges:!!patch,fixedPythonChecks:process.env.AGENT_FIXED_CHECKS||'not-run',publication:'not-published',runtimeAcceptance:'not-performed'},null,2));
 }else throw Error('unsupported fixed supervisor action');
}
