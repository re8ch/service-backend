"""Start a private per-user operator session. No cluster writes."""
from pathlib import Path
from urllib.request import build_opener, ProxyHandler
import json
import shutil
import subprocess
import sys

base = Path(__file__).resolve().parent
account = sys.argv[1]
port = {'A':18761,'B':18762}[account]
url = 'http://127.0.0.1:'+str(port)
deployment = 'merchant-'+account.lower()
client = shutil.which('kubectl') or '/opt/homebrew/bin/kubectl'
opener = build_opener(ProxyHandler({}))
with subprocess.Popen([client,'--context','r640-k3s-ssh','-n','ai-operations','port-forward',
                       'deployment/'+deployment,'--address=127.0.0.1',f'{port}:8765'],
                      stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True) as forward:
    try:
        for line in forward.stdout:
            if line.startswith(f'Forwarding from 127.0.0.1:{port} '):
                break
        else:
            raise SystemExit('未能连接。请检查工作空间状态或关闭已打开的转发窗口。')
        if forward.poll() is not None:
            raise SystemExit('连接已关闭')
        challenge = json.load(opener.open(url+'/challenge',timeout=8))['challenge']
        if not challenge.startswith('merchant-v1:'+account+':'):
            raise SystemExit('账号不匹配')
        signature = subprocess.run([base/'merchant-sign'],input=challenge+'\n',text=True,check=True,
                                   capture_output=True).stdout.strip()
        print(f'商家工作台 {account} 已连接。按 Control+C 结束转发。',flush=True)
        subprocess.run(['open','-a','Google Chrome',url+'/#'+signature],check=True)
        for line in forward.stdout:
            if 'error' in line.lower():
                print('连接已中断。请重新启动。',flush=True)
                break
    except KeyboardInterrupt:
        pass
    finally:
        forward.terminate()
