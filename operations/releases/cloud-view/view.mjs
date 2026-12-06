const ENDPOINT='https://flux-status.re8ch.com/latest.json';
export const TTL=15*60*1000;
export function summarize(snapshot,now=Date.now()) {
  const observed=Date.parse(snapshot?.observedAt);
  if(snapshot?.schema!==2||snapshot.complete!==true||!Array.isArray(snapshot.domains)||!Number.isFinite(observed)||observed>now||now-observed>=TTL)
    return {state:'unknown',title:'状态暂不可用',message:'现有快照缺失或已经过期',observedAt:null,healthy:0,unhealthy:0,synced:0,attention:0};
  const totals={healthy:0,unhealthy:0,synced:0,attention:0};let degraded=false,critical=false;
  for(const domain of snapshot.domains) {
    const sync=domain?.sync||{},health=domain?.health||{};
    totals.healthy+=health.healthy||0;totals.unhealthy+=health.unhealthy||0;totals.synced+=sync.synced||0;
    totals.attention+=(health.unhealthy||0)+(health.unknown||0)+(sync.failed||0)+(sync.drifted||0)+(sync.unknown||0);
    critical ||= (health.unhealthy||0)>0||(sync.failed||0)>0;
    degraded ||= domain?.observation?.status!=='current'||domain?.operations?.status!=='succeeded'||(health.unknown||0)>0||(sync.drifted||0)>0||(sync.unknown||0)>0;
  }
  const state=critical?'critical':degraded?'degraded':'healthy';
  return {...totals,state,observedAt:snapshot.observedAt,title:state==='healthy'?'所有受观测服务运行正常':state==='critical'?'部分服务出现异常':'部分状态需要关注',message:state==='healthy'?'交付同步与运行健康均未发现异常':state==='critical'?'已从现有状态源发现失败或不健康项':'存在未知、漂移或观测不完整项'};
}
function render(summary) {
  document.querySelector('#banner').className=`banner ${summary.state}`;
  document.querySelector('#title').textContent=summary.title;document.querySelector('#message').textContent=summary.message;
  document.querySelector('#updated').textContent=summary.observedAt?`更新于 ${new Date(summary.observedAt).toLocaleString('zh-CN')}`:'尚无新鲜观测';
  for(const key of ['healthy','unhealthy','synced','attention'])document.querySelector(`#${key}`).textContent=summary[key];
}
async function refresh() {try {const response=await fetch(ENDPOINT,{cache:'no-store',signal:AbortSignal.timeout(10000)});if(!response.ok)throw new Error();render(summarize(await response.json()));}catch{render(summarize(null));}}
if(typeof document!=='undefined'){refresh();setInterval(refresh,15000);}
