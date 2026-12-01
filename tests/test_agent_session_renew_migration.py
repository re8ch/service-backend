import hashlib
from pathlib import Path
import yaml
ROOT=Path(__file__).resolve().parents[1]

def test_renew_migration_has_exact_single_owner_fixed_source_and_metadata_readback():
 cm,job=list(yaml.safe_load_all((ROOT/'operations/supabase-identity/agent-session-renew.yaml').read_text()))
 data=cm['data'];source=data['identity-owner.sql'];digest=hashlib.sha256((source+data['readback.sql']).encode()).hexdigest()
 assert hashlib.sha256(source.encode()).hexdigest()=='1817073f425bc18d173119ce06d05b579c5693d23234793dd9e969eff86077d8'
 assert cm['immutable'] is True
 assert set(data)=={'identity-owner.sql','readback.sql'}
 for obj in (cm,job):
  assert obj['metadata']['namespace']=='supabase-identity'
  assert obj['metadata']['name']=='supabase-agent-session-072-'+digest[:10]
  assert obj['metadata']['annotations']['delivery.re8ch.com/sql-sha256']==digest
  assert obj['metadata']['annotations']['delivery.re8ch.com/source-ref'].endswith('/e8fde9bf3ccf4fc197d5ee8f48dff587feec0798')
 pod=job['spec']['template']['spec'];container=pod['containers'][0]
 assert not pod.get('initContainers') and len(pod['containers'])==1
 assert pod['automountServiceAccountToken'] is False and pod['restartPolicy']=='Never'
 assert job['spec']['backoffLimit']==0 and job['spec']['activeDeadlineSeconds']==180
 assert '@sha256:' in container['image']
 env={e['name']:e for e in container['env']}
 assert env['PGDATABASE']['value']=='re8ch_identity'
 assert env['PGUSER']['valueFrom']['secretKeyRef']['key']=='POSTGRES_USER_READ_WRITE'
 assert env['PGPASSWORD']['valueFrom']['secretKeyRef']=={'name':'supabase-identity-secrets','key':'POSTGRES_PASSWORD'}
 command=container['args'][0]
 assert command.index("current_user='supabase_admin'")<command.index('/sql/identity-owner.sql')
 assert 'readback.sql' in command
 assert 'credentialColumns' in data['readback.sql'] and 'rowSecurity' in data['readback.sql']
 assert 'FROM core.agent_session_renewals' not in data['readback.sql']
