import json
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.core.conversation import ConversationManager
from evipick_agent.runtime.memory import MemoryRecord
from evipick_agent.price.history import PriceHistoryStore
from evipick_agent.entrypoints.server import create_server
from evipick_agent.tools import build_mock_registry


class Memories:
    def __init__(self,rows): self.rows=rows
    def initialize(self): pass
    def list_relevant(self,user_id,category=None,limit=20):
        return [row for row in self.rows if row.user_id==user_id and row.status=='active'][:limit]
    def set_status(self,user_id,memory_id,status):
        for row in self.rows:
            if row.user_id==user_id and row.memory_id==memory_id:
                row.status=status
                return True
        return False


class AuthenticatedHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.alice,self.bob=str(uuid.uuid4()),str(uuid.uuid4())
        self.alice_memory=MemoryRecord(self.alice,'preference','喜欢轻薄电脑')
        self.bob_memory=MemoryRecord(self.bob,'preference','喜欢相机')
        self.memories=Memories([self.alice_memory,self.bob_memory])
        path=str(Path(self.temp.name)/'prices.sqlite')
        self.agent=EviPickAgent(build_mock_registry(monitor_db_path=path),data_source='mock_ebay',memory_repository=self.memories)
        self.agent.price_history_store=PriceHistoryStore(path)
        self.manager=ConversationManager(self.agent)
        self.server=create_server(self.manager,port=0,api_key='service-key',user_tokens={'a'*40:self.alice,'b'*40:self.bob},jobs_path=str(Path(self.temp.name)/'jobs.sqlite'))
        self.thread=threading.Thread(target=lambda:self.server.serve_forever(poll_interval=.01),daemon=True)
        self.thread.start()
        self.base='http://127.0.0.1:%d'%self.server.server_address[1]
    def tearDown(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(1); self.temp.cleanup()
    def request(self,path,method='GET',body=None,user='a',headers=None):
        values={'Content-Type':'application/json','X-EviPick-API-Key':'service-key'}
        if user: values['Authorization']='Bearer '+user*40
        values.update(headers or {})
        request=Request(self.base+path,data=json.dumps(body).encode() if body is not None else None,headers=values,method=method)
        with urlopen(request,timeout=3) as response: return json.load(response)
    def assert_error(self,code,*args,**kwargs):
        with self.assertRaises(HTTPError) as result: self.request(*args,**kwargs)
        self.assertEqual(result.exception.code,code)
        return json.load(result.exception)

    def test_identity_endpoint_returns_only_the_authenticated_subject(self):
        self.assertEqual(self.request('/v1/me'), {'user_id':self.alice,'authenticated':True})
        self.assertEqual(self.request('/v1/me',user='b')['user_id'],self.bob)
        self.assert_error(401,'/v1/me',user=None)

    def test_service_key_does_not_substitute_for_user_identity(self):
        self.assert_error(401,'/v1/monitors',user=None)
        self.assert_error(401,'/v1/monitors',user='c',headers={'X-EviPick-User-ID':self.alice})
        self.assert_error(401,'/v1/monitors',headers={'X-EviPick-API-Key':'wrong'})

    def test_session_ownership_applies_to_chat_read_and_delete(self):
        reply=self.request('/v1/chat','POST',{'message':'你好','user_id':self.bob})
        sid=reply['session_id']
        self.assertEqual(self.manager.get_session(sid).user_id,self.alice)
        self.assert_error(404,'/v1/sessions/'+sid,user='b')
        self.assert_error(404,'/v1/sessions/'+sid,'DELETE',user='b')
        self.assert_error(404,'/v1/chat','POST',{'message':'继续','session_id':sid},user='b')
        self.assertEqual(self.request('/v1/sessions/'+sid)['user_id'],self.alice)

    def test_job_retry_and_read_are_isolated_by_owner(self):
        body={'message':'你好','request_id':'http-request-000001'}
        job=self.request('/v1/chat/jobs','POST',body)
        repeated=self.request('/v1/chat/jobs','POST',body)
        self.assertEqual(job['job_id'],repeated['job_id'])
        self.assert_error(404,'/v1/jobs/'+job['job_id'],user='b')
        self.assert_error(409,'/v1/chat/jobs','POST',{**body,'message':'different'})
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            state=self.request('/v1/jobs/'+job['job_id'])
            if state['status']=='complete': break
            time.sleep(.005)
        self.assertEqual(state['result']['session_id'],job['session_id'])
        self.assertEqual(len(self.request('/v1/sessions/'+job['session_id'])['turns']),1)
        self.request('/v1/sessions/'+job['session_id'],'DELETE')
        self.assert_error(404,'/v1/jobs/'+job['job_id'])

    def test_monitor_creation_and_notifications_follow_authenticated_user(self):
        reply=self.request('/v1/chat','POST',{'message':'机械键盘降到600元提醒我','user_id':self.bob})
        self.assertTrue(reply['verified'])
        monitors=self.request('/v1/monitors')['monitors']
        self.assertEqual(len(monitors),1)
        monitor=monitors[0]
        self.assertEqual(monitor['currency'],'CNY')
        self.assertEqual(monitor['user_id'],self.alice)
        self.assertEqual(self.request('/v1/monitors',user='b')['monitors'],[])
        self.assert_error(404,'/v1/monitors/'+monitor['monitor_id'],user='b')
        self.assert_error(404,'/v1/monitors/'+monitor['monitor_id'],'DELETE',user='b')
        self.agent.monitor_store.record_check(monitor['monitor_id'],50000)
        event=self.request('/v1/notifications')['notifications'][0]
        self.assertEqual(self.request('/v1/notifications',user='b')['notifications'],[])
        self.assert_error(404,'/v1/notifications/'+event['notification_id']+'/read','POST',user='b')
        self.request('/v1/notifications/'+event['notification_id']+'/read','POST')
        self.assertEqual(self.request('/v1/notifications')['notifications'],[])

    def test_memory_listing_and_deletion_are_scoped(self):
        records=self.request('/v1/memories')['memories']
        self.assertEqual([row['memory_id'] for row in records],[self.alice_memory.memory_id])
        self.assert_error(404,'/v1/memories/'+self.bob_memory.memory_id,'DELETE')
        self.request('/v1/memories/'+self.alice_memory.memory_id,'DELETE')
        self.assertEqual(self.request('/v1/memories')['memories'],[])
        self.assertEqual(len(self.request('/v1/memories',user='b')['memories']),1)
