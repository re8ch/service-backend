import https from 'node:https';
import {readFileSync} from 'node:fs';
import {Stagehand} from '@browserbasehq/stagehand';
import {profile,gate} from './profile.mjs';
const {platform,workspace,address,classify}=profile(process.env.PLATFORM,process.env.ACCOUNT);
const api='http://127.0.0.1:3000/v1/sessions';
let sessions;
for(let i=0;i<35;i++){
  const res=await fetch(api,{signal:AbortSignal.timeout(3000)}).catch(()=>null);
  if(res?.ok){sessions=await res.json();break}
  await new Promise(resolve=>setTimeout(resolve,1000));
}
if(!sessions)throw Error('Steel unavailable');
const session=sessions.sessions.find(s=>s.status==='live')??await (await fetch(api,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({persist:true,timezone:'Asia/Shanghai',dimensions:{width:1366,height:768}})})).json();
if(!session.id)throw Error('Steel unavailable');
const endpoint=api.replace('http:','ws:')+'/'+encodeURIComponent(session.id)+'/cdp';
const agent=new Stagehand({env:'LOCAL',disableAPI:true,verbose:0,disablePino:true,localBrowserLaunchOptions:{cdpUrl:endpoint,connectTimeoutMs:10000}});
await agent.init();
const page=agent.context.activePage();
const socket=new WebSocket(endpoint);
await new Promise((resolve,reject)=>{socket.onopen=resolve;socket.onerror=reject});
socket.onclose=()=>process.exit(1);
const pending=new Map();
let seq=0,sid;
socket.onmessage=({data})=>{
  const m=JSON.parse(data),p=pending.get(m.id);
  if(!p)return;
  pending.delete(m.id);clearTimeout(p.timer);
  if(m.error)p.reject(Error('CDP failed'));else p.resolve(m.result);
};
function send(method,params={}){
  return new Promise((resolve,reject)=>{
    const id=++seq;
    const timer=setTimeout(()=>{pending.delete(id);reject(Error('timeout'))},12000);
    pending.set(id,{resolve,reject,timer});
    socket.send(JSON.stringify({id,method,params,sessionId:sid}));
  });
}
const targets=(await send('Target.getTargets')).targetInfos.filter(t=>t.type==='page');
if(targets.length!==1)throw Error('expected one active page');
sid=(await send('Target.attachToTarget',{targetId:targets[0].targetId,flatten:true})).sessionId;
await send('Network.enable');
await send('Network.setBlockedURLs',{urls:['*://localhost:*','*://127.*','*://[::1]*','file:*']});
if(targets[0].url==='about:blank')await send('Page.navigate',{url:address()}).catch(()=>{});
const gated=gate();
async function state(){
  const {href,ready}=await page.evaluate(()=>({href:location.href,ready:document.readyState}));
  return {platform,workspace,page:classify(href),ready};
}
async function task(user,action,q){
  if(action==='observe')return state();
  if(action==='open'||action==='home'){
    const url=action==='home'?'about:blank':address(q.page);
    const result=await send('Page.navigate',{url});
    if(result.errorText)throw Error('navigation failed');
    return {platform,workspace,page:classify(url),ready:'loading'};
  }
  if(!user)throw Error('operator required');
  if(action==='view'){
    const {w,h,site}=await page.evaluate(()=>({w:innerWidth,h:innerHeight,site:location.hostname}));
    const {data}=await send('Page.captureScreenshot',{format:'jpeg',quality:70});
    return {data,w,h,site,manual:true};
  }
  const {x,y,dy,text,key}=q;
  if(action==='click'||action==='scroll'){
    if(![x,y].every(n=>Number.isFinite(n)&&n>=0&&n<4096))throw Error();
    if(action==='click'){
      for(const type of ['mousePressed','mouseReleased'])await send('Input.dispatchMouseEvent',{type,x,y,button:'left',clickCount:1});
    }else{
      if(!Number.isFinite(dy)||Math.abs(dy)>4000)throw Error();
      await send('Input.dispatchMouseEvent',{type:'mouseWheel',x,y,deltaX:0,deltaY:dy});
    }
  }else if(action==='text'&&typeof text==='string'&&text.length<=2048)await send('Input.insertText',{text});
  else if(action==='key'&&['Backspace','Enter','Tab','ArrowLeft','ArrowRight','Escape','Delete'].includes(key)){
    for(const type of ['keyDown','keyUp'])await send('Input.dispatchKeyEvent',{type,key,code:key,windowsVirtualKeyCode:{Enter:13,Tab:9,Backspace:8,ArrowLeft:37,ArrowRight:39,Escape:27,Delete:46}[key]});
  }else throw Error();
  return {};
}
function credentials(){const read=name=>readFileSync('/run/tls/'+name);return {key:read('tls.key'),cert:read('tls.crt'),ca:read('ca.crt')}}
const server=https.createServer({...credentials(),requestCert:true,rejectUnauthorized:true,requestTimeout:15000},async(req,res)=>{
  const reply=(code,body={})=>{res.writeHead(code,{'Content-Type':'application/json','Cache-Control':'no-store'});res.end(JSON.stringify(body))};
  if(!req.socket.authorized||req.socket.getPeerCertificate().subject.CN!=='merchant-portal')return reply(403);
  const m=/^\/(agent\/(?:observe|home|open)|operator\/(?:take|resume|view|click|scroll|text|key|open))$/.exec(req.url);
  if(req.method!=='POST'||!m)return reply(404);
  try{
    let raw='';req.setEncoding('utf8');
    for await(const part of req){raw+=part;if(raw.length>8192)return reply(413)}
    const q=JSON.parse(raw||'{}'),[role,action]=m[1].split('/');
    if(!q||typeof q!=='object'||Array.isArray(q))return reply(400);
    if(role==='agent'&&Object.keys(q).some(k=>action!=='open'||k!=='page'))return reply(400);
    if(action==='open')address(q.page);
    const result=await gated(['take','resume'].includes(action)?action:m[1],()=>task(role==='operator',action,q));
    return result===409?reply(409):reply(200,result);
  }catch{return reply(400)}
});
server.listen(8787);
setInterval(()=>server.setSecureContext(credentials()),3600000).unref();
