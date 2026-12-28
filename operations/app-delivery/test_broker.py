import unittest, json
from unittest.mock import patch
from broker import APPS, installation, targets

class Broker(unittest.TestCase):
    row={'repo':'fixture','pin':'f'*40,'id':345}
    def test_config(self):
        self.assertEqual(targets(json.dumps([self.row])),[self.row])
        for value in [[],[self.row,self.row],[dict(self.row,repo='../x')],
                      [dict(self.row,pin='')],[dict(self.row,id=False)],
                      [dict(self.row,repo='a'+str(i),id=20+i) for i in range(4)]]:
            with self.assertRaises(ValueError):targets(json.dumps(value))

    def mock_mint(self,role,bad):
        calls=[]
        appid,rights=APPS[role]
        def call(path,data=None,method=None):
            calls.append((path,method))
            if path.endswith('/installation'):
                return dict(id=1,app_id=appid,target_type='Organization',account={'login':'re8ch'},
                            suspended_at=None,permissions=rights)
            if path.endswith('/access_tokens'):
                self.assertEqual(data,dict(repository_ids=[345],permissions=rights))
                return dict(token='mock',permissions=dict(rights,metadata='read',**bad))
            if path.startswith('/installation/repositories'):
                return dict(total_count=1,repositories=[dict(id=345,full_name='re8ch/fixture')])
            self.assertEqual((path,method),('/installation/token','DELETE'))
        with patch('broker.api',return_value=call),patch('broker.jwt',return_value='jwt'):
            try:
                with installation(role,'fixture',self.row) as session:
                    self.assertIs(session,call)
            finally:
                self.assertEqual(calls[-1],('/installation/token','DELETE'))

    def test_narrow_and_revoke(self):
        for role in APPS:self.mock_mint(role,{})

    def test_unexpected_permission_revoked(self):
        with self.assertRaises(ValueError):self.mock_mint('DELIVERY',{'secrets':'write'})

    def test_no_private_error_output(self):
        import contextlib,io,os
        from broker import main
        env={'GITHUB_REPOSITORY_ID':'1367237854','GITHUB_REF':'refs/heads/main',
             'GITHUB_REF_PROTECTED':'true','GITHUB_EVENT_NAME':'schedule',
             'CENTRAL_DRAFT_TARGETS':json.dumps([self.row]),'DELIVERY_KEY':'not-a-key',
             'COLLABORATION_KEY':'not-a-key'}
        output=io.StringIO()
        with patch.dict(os.environ,env,clear=True),patch('broker.installation',side_effect=ValueError('private details')),contextlib.redirect_stdout(output),contextlib.redirect_stderr(output):
            self.assertEqual(main(),1)
        self.assertEqual(output.getvalue(),'')

    def test_configuration_is_mandatory(self):
        import os
        from broker import main
        env={'GITHUB_REPOSITORY_ID':'1367237854','GITHUB_REF':'refs/heads/main',
             'GITHUB_REF_PROTECTED':'true','GITHUB_EVENT_NAME':'schedule','CENTRAL_DRAFT_TARGETS':'[]'}
        with patch.dict(os.environ,env,clear=True),patch('broker.installation') as mint:
            with self.assertRaises(ValueError):main()
            mint.assert_not_called()

class WakeTest(unittest.TestCase):
    def test_only_unedited_bot_signal_on_fixed_issue(self):
        from broker import trusted_wake
        from copy import deepcopy
        bot=dict(id=368531144,login='8i-agent[bot]',type='Bot')
        event=dict(action='created',repository=dict(id=1367237854),sender=bot.copy(),
                   issue=dict(number=6019,id=7320394400),
                   comment=dict(user=bot.copy(),body='8i-delivery-wake-v1',created_at='t',updated_at='t'))
        self.assertTrue(trusted_wake(event))
        for path,value in [('action','edited'),('repository.id',1),('issue.number',1),
                           ('issue.id',1),('issue.pull_request',{}),('sender.id',1),
                           ('comment.user.type','User'),('comment.user.login','other'),
                           ('comment.updated_at','x'),('comment.body','8i-delivery-wake-v1 extra')]:
            modified=deepcopy(event)
            target=modified
            *fields,key=path.split('.')
            for field in fields:
                target=target[field]
            target[key]=value
            self.assertFalse(trusted_wake(modified),path)
