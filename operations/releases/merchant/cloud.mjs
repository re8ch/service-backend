import http from 'node:http';
import {chmodSync,lstatSync,unlinkSync} from 'node:fs';

// Only the controller and the per-account identity verifier mount this emptyDir.
export function listenCloud(handler, path='/run/merchant/stagehand.sock') {
  const previous=lstatSync(path,{throwIfNoEntry:false});
  if(previous){
    if(!previous.isSocket() || previous.uid!==process.getuid()) throw Error('unexpected socket owner');
    unlinkSync(path);
  }
  const server=http.createServer({maxHeaderSize:4096,requestTimeout:5000},async(req,res)=>{
    res.setHeader('Cache-Control','no-store');
    res.setHeader('Content-Type','application/json');
    const reject=code=>{res.writeHead(code,{Connection:'close'});res.end('{}')};
    const route=/^\/agent\/(observe|home|open)$/.exec(req.url);
    if(req.method!=='POST' || !route || req.headers.origin || req.headers.authorization ||
       req.headers.cookie || req.headers['transfer-encoding'] ||
       !['0','2'].includes(req.headers['content-length']??'0')) return reject(400);
    try {
      let body='';
      for await(const chunk of req) body+=chunk;
      if(body!=='' && body!=='{}') return reject(400);
      await handler(route[1],res);
    } catch {
      if(!res.headersSent)reject(502);
      else res.destroy();
    }
  });
  server.listen(path,()=>chmodSync(path,0o660));
  return server;
}
