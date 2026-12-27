import {readFileSync} from 'node:fs';
const destinations=JSON.parse(readFileSync(new URL('./destinations.json',import.meta.url)));
export function profile(platform,account){
  if(!Object.hasOwn(destinations,platform)||!/^[a-z][a-z0-9-]{0,15}$/.test(account??''))throw Error('invalid profile');
  const pages=destinations[platform];
  const address=(key='home')=>{
    if(typeof key!=='string'||!Object.hasOwn(pages,key))throw Error('unknown page');
    return new URL(pages[key]).href;
  };
  function classify(href){
    if(href==='about:blank')return 'launcher';
    const u=new URL(href);
    if(u.protocol!=='https:'||u.username||u.password)return 'private';
    for(const key of Object.keys(pages)){
      const p=new URL(address(key));
      if(p.origin===u.origin&&p.pathname===u.pathname)return key;
    }
    return 'private';
  }
  return {platform,workspace:account.toUpperCase(),address,classify};
}
export function gate(){
  let manual=true,busy=false;
  return async(action,fn)=>{
    if(action==='take')manual=true;
    if(busy)return 409;
    if(action==='take'||action==='resume'){manual=action==='take';return {}}
    const operator=action.startsWith('operator/');
    if(operator!==manual)return 409;
    busy=true;
    try{
      const result=await fn();
      return operator===manual?result:409;
    }finally{busy=false}
  };
}
