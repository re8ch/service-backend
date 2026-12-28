import unittest, json, time, hashlib
from central import process,FLOW,BOT,scan,HTTPError
class Test(unittest.TestCase):
    def setUp(self):
        self.posts=[]
        self.head='a'*40
        self.base='b'*40
        self.pin='c'*40
        repo={'id':999}
        self.run=dict(id=55,repository=repo,head_repository=repo,path=FLOW,head_branch='main',head_sha=self.base,status='completed',conclusion='success',event='schedule',run_attempt=1)
        self.receipt=dict(run_id=55,run_attempt=1,name=f'8i-receipt-v1 287 {self.head} '+('d'*64)+' '+('e'*32),conclusion='success')
        self.commit=dict(sha=self.head,author=dict(id=41898282,login='github-actions[bot]'),commit=dict(verification=dict(verified=True),message='8i solaris repair for #287\n\nReviewed patch SHA256 '+'d'*64),parents=[dict(sha=self.base)])
        self.prs=[]
        self.issue=dict(number=287,id=100,user=dict(id=1,type='User',login='owner'),state='open',updated_at='today',labels=[dict(name='agent:working')],title='A',body='B',locked=False,assignees=[])
        order=dict(issue=287,handoff=dict(head=self.head,digest='d'*64,attempt='1'),approval='100',url='https://github.com/re8ch/fixture/issues/287',agent='solaris',revision=self.base,fence='e'*32,multi=True,
                   task_sha256=hashlib.sha256(b'A\n\nB').hexdigest(),run='55',state='unconfirmed',consumed='f'*64,consumed_at=int(time.time()))
        self.order=dict(sha='9'*40,message='8i owner queue v1\n'+json.dumps(order))
        self.db={'/installation/repositories?per_page=2':dict(total_count=1,repositories=[repo]),
          '/actions/runs/55':self.run,'/contents/'+FLOW+'?ref='+self.base:dict(sha=self.pin),
          '/actions/runs/55/attempts/1/jobs?per_page=100':dict(total_count=1,jobs=[self.receipt]),
          '/commits/'+self.head:self.commit,'/pulls?state=all&head=re8ch:8i/repair-287&per_page=100':self.prs,
          '/pulls?state=open&per_page=100':[], '/issues/287':self.issue,'/issues/287/timeline?per_page=100':[],
          '/collaborators/owner/permission':dict(role_name='admin',user=dict(id=1)),'/git/ref/heads/8i-claims/issue-287':dict(object=dict(sha='9'*40)), '/git/commits/'+'9'*40:self.order,
          '/git/ref/heads/main':dict(object=dict(sha=self.base)),'/git/ref/heads/8i/repair-287':dict(object=dict(sha=self.head))}
    def call(self,path,data=None):
        key=path.removeprefix('/repos/re8ch/fixture')
        if data is None:return self.db[key.removesuffix('&page=1')]
        self.assertEqual(key,'/pulls')
        self.assertTrue(data['draft'])
        self.posts.append(data)
        pr=dict(data,number=291,state='open',user=dict(login=BOT,id=354557845))
        for k,sha in [('head',self.head),('base',self.base)]:
            pr[k]=dict(ref=data[k],sha=sha,repo=self.run['repository'])
        self.db['/pulls/291']=pr
        self.prs.append(pr)
        if getattr(self,'race',False):raise HTTPError('',422,'',{},None)
        return pr
    def execute(self):return process(dict(repo='fixture',id=999,pin=self.pin),287,self.call,self.call)
    def test_draft_replay(self):
        self.assertEqual(self.execute(),291)
        self.assertEqual(self.execute(),291)
        self.assertEqual(len(self.posts),1)
    def test_race(self):
        self.race=True
        self.assertEqual(self.execute(),291)
        self.assertEqual(len(self.posts),1)
    def test_missing_receipt(self):
        self.receipt['conclusion']='skipped'
        with self.assertRaises(ValueError):self.execute()
        self.assertFalse(self.posts)
    def test_invalid_inputs(self):
        for mutate in [
          lambda:self.run.update(head_branch='dev'),lambda:self.run.update(conclusion='failure'),
          lambda:self.commit['commit']['verification'].update(verified=False),
          lambda:self.commit['author'].update(id=42),
          lambda:self.commit['commit'].update(message='other'),
          lambda:self.issue.update(state='closed'),
          lambda:self.db['/issues/287/timeline?per_page=100'].append(dict(event='reopened')),
          lambda:self.db['/issues/287/timeline?per_page=100'].append(dict(event='cross-referenced',source=dict(issue=dict(pull_request={})))),
          lambda:self.db['/collaborators/owner/permission'].update(role_name='read'),
          lambda:self.order.update(message='forged'),lambda:self.issue.update(body='changed'),
          lambda:self.issue.update(assignees=[1]),lambda:self.issue.update(labels=[]),
          lambda:self.receipt.update(run_attempt=2),
          lambda:self.db['/git/ref/heads/main']['object'].update(sha='0'*40),
          lambda:self.db['/git/ref/heads/8i/repair-287']['object'].update(sha='0'*40),

          lambda:self.db['/pulls?state=open&per_page=100'].append(dict(title='other',body='fixes #287')),
          lambda:self.receipt.update(name=self.receipt['name'][:-1]+'0'),
          lambda:setattr(self,'pin','a'*40),lambda:setattr(self,'pin','')]:
            self.setUp()
            mutate()
            with self.assertRaises(ValueError):self.execute()
            self.assertFalse(self.posts)
    def test_foreign(self):
        with self.assertRaises(ValueError):process(dict(repo='fixture',id=998,pin=self.pin),287,self.call,self.call)
    def test_closed_never_reopen(self):
        self.execute()
        self.prs[0]['state']='closed'
        with self.assertRaises(ValueError):self.execute()
        self.assertEqual(len(self.posts),1)

    def test_legacy_completed_and_pending(self):
        raw=json.loads(self.order['message'].split('\n',1)[1])
        for changed in [dict(raw,state='complete'),{k:v for k,v in raw.items() if k!='handoff'}]:
            self.order['message']='8i owner queue v1\n'+json.dumps(changed)
            self.assertEqual(self.execute(),'not eligible')
        self.order['message']='8i owner queue v1\n'+json.dumps(raw)
        self.run.update(status='in_progress',conclusion=None)
        self.assertEqual(self.execute(),'pending')
        self.assertFalse(self.posts)

    def test_exact_handoff(self):
        raw=json.loads(self.order['message'].split('\n',1)[1])
        for diff in [dict(head='0'*40),dict(digest='0'*64),dict(attempt=1),dict(attempt='01'),
                     dict(attempt='2'),dict(extra=True)]:
            changed=dict(raw,handoff=dict(raw['handoff'],**diff))
            self.order['message']='8i owner queue v1\n'+json.dumps(changed)
            with self.assertRaises(ValueError):self.execute()
        self.assertFalse(self.posts)

    def test_paginated_scan(self):
        prefix='/issues?state=open&labels=agent%3Aworking&sort=created&direction=asc&per_page=100'
        self.db[prefix]=[dict(id=i,pull_request={}) for i in range(100)]
        self.db[prefix+'&page=2']=[self.issue]
        path='/actions/runs/55/attempts/1/jobs?per_page=100'
        self.db[path]=dict(total_count=101,jobs=[dict(id=i,name='other') for i in range(100)])
        self.db[path+'&page=2']=dict(total_count=101,jobs=[self.receipt])
        scan(dict(repo='fixture',id=999,pin=self.pin),self.call,self.call)
        self.assertEqual(len(self.posts),1)

    def test_conflict_page_two(self):
        for path,normal,conflict in [
             ('/issues/287/timeline?per_page=100',dict(event='labeled'),dict(event='reopened')),
             ('/pulls?state=open&per_page=100',dict(title='other',body=''),dict(title='fix #287',body=''))]:
            self.setUp()
            self.db[path]=[dict(normal,id=i) for i in range(100)]
            self.db[path+'&page=2']=[conflict]
            with self.assertRaises(ValueError):self.execute()
            self.assertFalse(self.posts)

    def test_truncated_jobs(self):
        self.db['/actions/runs/55/attempts/1/jobs?per_page=100']['total_count']=2
        with self.assertRaises(ValueError):self.execute()
        self.assertFalse(self.posts)

    def test_ready_replay_keeps_reviewers_decision(self):
        self.execute()
        self.prs[0]['draft']=False
        self.assertEqual(self.execute(),291)
        self.assertIs(self.prs[0]['draft'],False)
        self.assertEqual(len(self.posts),1)
        self.prs[0]['user']['id']=42
        with self.assertRaises(ValueError):self.execute()

    def renewed(self,age=2100,delay=1900,prior=None):
        prefix='8i owner queue v1\n'
        current=json.loads(self.order['message'][len(prefix):])
        current.update(consumed_at=int(time.time())-age,transition='a'*32)
        old=dict(current)
        old.update(prior or {})
        parent='7'*40
        self.db['/git/commits/'+parent]=dict(sha=parent,tree=dict(sha=self.base),message=prefix+json.dumps(old))
        current.update(reconfirmed_at=current['consumed_at']+delay,transition='b'*32)
        self.order.update(tree=dict(sha=self.base),parents=[dict(sha=parent)],message=prefix+json.dumps(current))

    def test_one_reconfirmation(self):
        self.renewed()
        self.assertEqual(self.execute(),291)
        self.assertEqual(self.execute(),291)
        self.assertEqual(len(self.posts),1)

    def test_refuse_invalid_reconfirmation(self):
        for params in [dict(age=4000),dict(delay=1799),dict(delay=4000),
                       dict(age=5600,delay=5400),dict(prior=dict(reconfirmed_at=1)),
                       dict(prior=dict(fence='9'*32)),dict(prior=dict(run='56')),
                       dict(prior=dict(consumed_at=1)),dict(prior=dict(transition='b'*32))]:
            self.setUp()
            self.renewed(**params)
            with self.assertRaises(ValueError):self.execute()
            self.assertFalse(self.posts)

    def test_old_receipt_alone_is_not_enough(self):
        prefix='8i owner queue v1\n'
        state=json.loads(self.order['message'][len(prefix):])
        state['consumed_at']=int(time.time())-1801
        self.order['message']=prefix+json.dumps(state)
        with self.assertRaises(ValueError):self.execute()
        self.assertFalse(self.posts)
