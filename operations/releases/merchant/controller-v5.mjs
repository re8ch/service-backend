import {listenCloud} from './cloud.mjs';
import http from 'node:http';
import {readFileSync} from 'node:fs';
import {fork} from 'node:child_process';
import {randomUUID,randomBytes,createPublicKey,verify} from 'node:crypto';

const api = 'http://127.0.0.1:3000/v1/sessions';
const merchant = 'https://mms.pinduoduo.com/';
const label = process.env.WORKSPACE;
if (!['A','B'].includes(label)) throw Error('workspace required');
const home = 'data:text/html;charset=utf-8,' + encodeURIComponent('<!doctype html><html lang="zh"><meta charset=utf-8><title>RE8CH</title><body style="background:#10263b;color:white;font:30px sans-serif;text-align:center;padding-top:180px">RE8CH · '+label+'<p>商家工作空间</p><button style="font:24px sans-serif;padding:14px" onclick="document.title=\'Continue\'">打开拼多多商家后台</button></body></html>');

if (process.argv[2] === 'agent') {
  const {Stagehand} = await import('@browserbasehq/stagehand');
  const agent = new Stagehand({
    env:'LOCAL',disableAPI:true,verbose:0,disablePino:true,
    localBrowserLaunchOptions:{cdpUrl:process.argv[3],connectTimeoutMs:10000}
  });
  await agent.init();
  const page=agent.context.activePage();
  const url=await page.url();
  const action=process.argv[4];
  const local=url===home;
  const login=!local && new URL(url).origin==='https://mms.pinduoduo.com' && new URL(url).pathname.startsWith('/login');
  if(action==='open' && local){
    const button=page.locator('button');
    if(await button.innerText()!=='打开拼多多商家后台' || await page.url()!==home) process.exit(1);
    await button.click();
    process.exit(0);
  }
  if(action==='observe'){
    const ready=await page.evaluate(()=>document.readyState);
    const result={workspace:label,ready,page:local?'launcher':login?'merchant-login':'private',
      actions:local?['open']:login?['home']:[]};
    if(local && await page.locator('button').innerText()==='打开拼多多商家后台') result.button='打开拼多多商家后台';
    if(login) result.titleVerified=await page.evaluate(()=>document.title.includes('拼多多'));
    process.send(result,()=>process.exit(0));
  } else process.exit(1);
}

// The two containers start independently. Wait only for the local Steel API.
let response;
for(let i=0;i<30;i++){
  response=await fetch(api,{signal:AbortSignal.timeout(1500)}).catch(()=>null);
  if(response?.ok) break;
  await new Promise(resolve=>setTimeout(resolve,1000));
}
if(!response?.ok) throw Error('Steel unavailable');
const current=(await response.json()).sessions.find(s=>s.status==='live');
const session=current ?? await (await fetch(api,{method:'POST',headers:{'content-type':'application/json'},
  body:JSON.stringify({persist:true,timezone:'Asia/Shanghai',dimensions:{width:1366,height:768}})})).json();
if (!session.id) throw Error('no Steel session');
const wsURL=api.replace('http:', 'ws:')+'/'+encodeURIComponent(session.id)+'/cdp';
const socket=new WebSocket(wsURL);
const pending=new Map();
let seq=0, attached, worker, stopping=false, busy=false, notice='人工控制';
socket.onclose=()=>process.exit(1);
await new Promise((ok,no)=>{socket.onopen=ok;socket.onerror=no});
socket.onmessage=({data})=>{
  const msg=JSON.parse(data);
  const request=pending.get(msg.id);
  if (!request) return;
  pending.delete(msg.id);
  clearTimeout(request.timer);
  if(msg.error) request.no(Error('browser command failed'));
  else request.ok(msg.result);
};
function send(method,params={},sessionId=attached){
  return new Promise((ok,no)=>{
    const id=++seq;
    const timer=setTimeout(()=>{pending.delete(id);no(Error('timeout'))},12000);
    pending.set(id,{ok,no,timer});
    socket.send(JSON.stringify({id,method,params,sessionId:sessionId||undefined}));
  });
}
const tabs=async()=> (await send('Target.getTargets',{},null)).targetInfos.filter(t=>t.type==='page');
const page=(await tabs())[0];
if(!page) throw Error('no browser page');
attached=(await send('Target.attachToTarget',{targetId:page.targetId,flatten:true},null)).sessionId;
await send('Network.enable');
await send('Network.setBlockedURLs',{urls:['*://localhost:*','*://127.*','*://[::1]*','file:*']});
const go=url=>send('Page.navigate',{url});
const state=async()=> (await send('Runtime.evaluate',{expression:'[location.href,document.title,document.readyState,innerWidth,innerHeight]',returnByValue:true})).result.value;
if (!current || page.url==='about:blank') await go(process.env.OPEN_MERCHANT==='yes' ? merchant : home);
const size=await state();
if (!size[3] || !size[4]) throw Error('no viewport');
console.log('CDP attached to workspace '+label);
setTimeout(async()=>{
  const [url,title,ready]=await state().catch(()=>[]);
  console.log('merchant login ready:',!!url && new URL(url).hostname==='mms.pinduoduo.com' &&
    new URL(url).pathname.startsWith('/login') && title.includes('拼多多') && ready==='complete');
},15000);

const html=readFileSync(new URL('./console.html',import.meta.url),'utf8').replaceAll('ACCOUNT_LABEL',label);
const pub=Buffer.from(process.env.OPERATOR_PUBLIC_KEY,'base64');
if(pub.length!==65||pub[0]!==4) throw Error('missing operator enrollment');
const key=createPublicKey({format:'jwk',key:{kty:'EC',crv:'P-256',x:pub.subarray(1,33).toString('base64url'),y:pub.subarray(33).toString('base64url')}});
let challenge, expires=0, sessionUntil=0, csrf;
const cookieName='merchant'+label;
const authenticated=req=>csrf && Date.now()<sessionUntil && (req.headers.cookie??'').split('; ').includes(cookieName+'='+csrf);

const host=/^127\.0\.0\.1:(?:18761|18762)$/;
function reply(res,code,obj){
  res.writeHead(code,{'Content-Type':'application/json'});
  res.end(JSON.stringify(obj));
}
function stop(){
  if(worker){stopping=true;worker.kill('SIGKILL');notice='正在交还控制权'}
}
let paused=false, ticket;
async function dispatch(action,res){
  const pages=await tabs();
  if(paused || pages.length!==1) return reply(res,409,{});
  const url=(await state())[0];
  if(paused) return reply(res,409,{});
  if(action==='home'){
    if(new URL(url).origin!==new URL(merchant).origin || !new URL(url).pathname.startsWith('/login')) return reply(res,409,{});
    await go(home);
    return reply(res,200,{page:'launcher'});
  }
  if(action==='open' && url!==home) return reply(res,409,{});
  stopping=false;
  notice='Agent 正在操作';
  worker=fork(new URL(import.meta.url),['agent',wsURL,action],{stdio:['ignore','ignore','ignore','ipc']});
  const timer=setTimeout(stop,18000);
  let result;
  worker.once('message',value=>{result=value});
  try{
    const code=await new Promise(resolve=>worker.once('exit',resolve));
    if(stopping || paused || code!==0) return reply(res,409,{});
    if(action==='open'){
      const [current,title]=await state();
      if(stopping || paused || current!==home || title!=='Continue') return reply(res,409,{});
      await go(merchant);
      result={opened:'mms.pinduoduo.com'};
    }
    reply(res,result?200:502,result??{});
  } finally {
    clearTimeout(timer);
    worker=null;
    notice=paused?'已接管':'Agent 待命';
  }
}
async function runAgent(action,res){
  if(busy || paused || worker) return reply(res,409,{});
  busy=true;
  try {return await dispatch(action,res)} finally {busy=false}
}
listenCloud(runAgent);
const server=http.createServer(async(req,res)=>{
  res.setHeader('Cache-Control','no-store');
  res.setHeader('Content-Security-Policy',"default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'");
  res.setHeader('Referrer-Policy','no-referrer');
  res.setHeader('X-Content-Type-Options','nosniff');
  if(!host.test(req.headers.host) || req.headers.host!=='127.0.0.1:'+process.env.LOCAL_PORT) return reply(res,403,{});
  const route=/^\/agent\/(observe|home|open)$/.exec(req.url);
  if(route && req.method==='GET' && !req.headers.origin){
    ticket={action:route[1],challenge:'merchant-v1:'+label+':'+randomBytes(32).toString('hex'),until:Date.now()+30000};
    return reply(res,200,{challenge:ticket.challenge});
  }
  if(req.method==='GET' && req.url==='/challenge' && !req.headers.origin){
    challenge='merchant-v1:'+label+':'+randomBytes(32).toString('hex');
    expires=Date.now()+30000;
    return reply(res,200,{challenge});
  }
  if(req.method==='GET' && req.url==='/' && ['none','same-origin',undefined].includes(req.headers['sec-fetch-site'])){
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});
    return res.end(`<!doctype html><meta charset=utf-8><p>请从本机商家工作台重新登录。</p>
    <script>
    const proof=location.hash.slice(1);history.replaceState(null,'','/');
    if(proof)fetch('/login',{method:'POST',headers:{'x-proof':proof}}).then(r=>{if(r.ok)location.replace('/desk')});
    else location.replace('/desk');
    </script>`);
  }
  if(req.method==='GET' && req.url==='/desk' && authenticated(req)){
    res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});
    return res.end(html.replace('REQUEST_ID',csrf));
  }
  if(req.method!=='POST'||req.headers.origin!=='http://'+req.headers.host) return reply(res,403,{});
  try{
    if(route){
      const once=ticket;
      ticket=null;
      if(!once || once.action!==route[1] || Date.now()>=once.until ||
         !verify('sha256',Buffer.from(once.challenge),key,Buffer.from(req.headers['x-proof']||'','base64'))) return reply(res,403,{});
      return await runAgent(route[1],res);
    }
    if(req.url==='/login' && challenge && Date.now()<expires){
      const proof=Buffer.from(req.headers['x-proof']||'','base64');
      if(!verify('sha256',Buffer.from(challenge),key,proof))return reply(res,403,{});
      challenge=null;csrf=randomUUID();sessionUntil=Date.now()+3600000;
      res.setHeader('Set-Cookie',cookieName+'='+csrf+'; HttpOnly; Path=/; SameSite=Strict; Max-Age=3600');
      return reply(res,200,{});
    }
    if(!authenticated(req)||req.headers['x-workspace']!==csrf) return reply(res,403,{});
    if(req.url==='/logout'){
      paused=true;ticket=null;stop();csrf=null;sessionUntil=0;
      res.setHeader('Set-Cookie',cookieName+'=; HttpOnly; Path=/; SameSite=Strict; Max-Age=0');
      return reply(res,200,{});
    }
    if(req.url==='/view'){
      const [url,title,ready,w,h]=await state();
      const {data}=await send('Page.captureScreenshot',{format:'jpeg',quality:72});
      return reply(res,200,{data,w,h,site:url===home?'起始页':new URL(url).hostname,manual:!worker,notice,ready});
    }
    if(req.url==='/take'){paused=true;ticket=null;stop();notice='已接管';return reply(res,200,{})}
    if(worker||busy) return reply(res,409,{});
    busy=true;
    try{
      let raw='';
      for await(const chunk of req){raw+=chunk;if(raw.length>4096)throw Error('oversize')}
      const q=JSON.parse(raw||'{}');
      if(req.url==='/ai'){paused=false;notice='Agent 待命'}
      else if(req.url==='/open') {await go(merchant);notice='人工控制'}
      else if(req.url==='/home') {await go(home);notice='人工控制'}
      else if(req.url==='/click'){
        const {x,y}=q;
        if(!Number.isFinite(x)||!Number.isFinite(y))throw Error();
        for(const type of ['mousePressed','mouseReleased'])await send('Input.dispatchMouseEvent',{type,x,y,button:'left',clickCount:1});
        const [url,title]=await state();
        if(url===home && title==='Continue') await go(merchant);
      }else if(req.url==='/scroll')await send('Input.dispatchMouseEvent',{type:'mouseWheel',x:q.x,y:q.y,deltaX:0,deltaY:q.dy});
      else if(req.url==='/text' && typeof q.text==='string') await send('Input.insertText',{text:q.text});
      else if(req.url==='/key' && ['Backspace','Enter','Tab','ArrowLeft','ArrowRight','Escape','Delete'].includes(q.key)){
        for(const type of ['keyDown','keyUp']) await send('Input.dispatchKeyEvent',{type,key:q.key,code:q.key,windowsVirtualKeyCode:{Enter:13,Tab:9,Backspace:8,ArrowLeft:37,ArrowRight:39,Escape:27,Delete:46}[q.key]});
      }else return reply(res,400,{});
    }finally{busy=false}
    reply(res,200,{});
  }catch{reply(res,502,{})}
});
server.listen(8765,'127.0.0.1');
process.on('SIGTERM',()=>{stop();process.exit(0)});
