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
  try {
    const {Stagehand} = await import('@browserbasehq/stagehand');
    const agent = new Stagehand({
      env:'LOCAL', disableAPI:true, verbose:0, disablePino:true,
      model:{modelName:process.env.STAGEHAND_MODEL, apiKey:process.env.LITELLM_API_KEY, baseURL:process.env.LITELLM_BASE_URL},
      localBrowserLaunchOptions:{cdpUrl:process.argv[3],connectTimeoutMs:15000}
    });
    await agent.init();
    const page = agent.context.activePage();
    if (await page.url() !== home) process.exit(1);
    const button = page.locator('button');
    const label = await button.innerText();
    if (label !== '打开拼多多商家后台') process.exit(1);
    const response = await fetch(process.env.LITELLM_BASE_URL+'/chat/completions', {
      method:'POST', signal:AbortSignal.timeout(26000),
      headers:{'Content-Type':'application/json',Authorization:'Bearer '+process.env.LITELLM_API_KEY},
      body:JSON.stringify({model:process.env.STAGEHAND_MODEL.replace(/^openai\//,''),
        messages:[{role:'user',content:'目标是打开拼多多商家后台登录页。当前唯一按钮为“'+label+'”。若该按钮与目标一致，仅回复 OPEN，否则仅回复 STOP。'}]})
    });
    if(!response.ok) {
      process.send({status:response.status},()=>process.exit(1));
    } else {
      const decision=(await response.json()).choices?.[0]?.message?.content?.trim();
      if (decision!=='OPEN' || await page.url()!==home) process.exit(1);
      await button.click();
      process.exit(0);
    }
  } catch {
    process.exit(2);
  }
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
async function start(){
  const pages=await tabs();
  if(pages.length!==1 || pages[0].url!==home || (await state())[0]!==home) throw Error('not home');
  stopping=false;
  notice='AI 正在操作起始页';
  worker=fork(new URL(import.meta.url),['agent',wsURL],{stdio:['ignore','ignore','ignore','ipc']});
  worker.once('message',({status})=>{
    if(Number.isInteger(status) && status>=400 && status<600) console.log('gateway HTTP',status);
  });
  const timer=setTimeout(stop,45000);
  worker.once('exit',async code=>{
    clearTimeout(timer);
    if (!stopping && code!==0) console.log('agent failed',code);
    try{
      const [url,title]=await state();
      if(!stopping && code===0 && url===home && title==='Continue'){
        await go(merchant);
        notice='AI 已完成，登录由你操作';
      }else notice=stopping?'已接管':'AI 未完成，请手动打开';
    }catch{notice='浏览器连接异常'}
    finally{worker=null;stopping=false}
  });
}
const server=http.createServer(async(req,res)=>{
  res.setHeader('Cache-Control','no-store');
  res.setHeader('Content-Security-Policy',"default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'");
  res.setHeader('Referrer-Policy','no-referrer');
  res.setHeader('X-Content-Type-Options','nosniff');
  if(!host.test(req.headers.host) || req.headers.host!=='127.0.0.1:'+process.env.LOCAL_PORT) return reply(res,403,{});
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
    if(req.url==='/login' && challenge && Date.now()<expires){
      const proof=Buffer.from(req.headers['x-proof']||'','base64');
      if(!verify('sha256',Buffer.from(challenge),key,proof))return reply(res,403,{});
      challenge=null;csrf=randomUUID();sessionUntil=Date.now()+3600000;
      res.setHeader('Set-Cookie',cookieName+'='+csrf+'; HttpOnly; Path=/; SameSite=Strict; Max-Age=3600');
      return reply(res,200,{});
    }
    if(!authenticated(req)||req.headers['x-workspace']!==csrf) return reply(res,403,{});
    if(req.url==='/logout'){
      stop();csrf=null;sessionUntil=0;
      res.setHeader('Set-Cookie',cookieName+'=; HttpOnly; Path=/; SameSite=Strict; Max-Age=0');
      return reply(res,200,{});
    }
    if(req.url==='/view'){
      const [url,title,ready,w,h]=await state();
      const {data}=await send('Page.captureScreenshot',{format:'jpeg',quality:72});
      return reply(res,200,{data,w,h,site:url===home?'起始页':new URL(url).hostname,manual:!worker,notice,ready});
    }
    if(req.url==='/take'){stop();return reply(res,200,{})}
    if(worker||busy) return reply(res,409,{});
    busy=true;
    try{
      let raw='';
      for await(const chunk of req){raw+=chunk;if(raw.length>4096)throw Error('oversize')}
      const q=JSON.parse(raw||'{}');
      if(req.url==='/ai') await start();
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
