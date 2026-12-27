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
