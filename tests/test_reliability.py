import asyncio
import copy
import sqlite3
import tempfile
import threading
import time
import unittest
import uuid
from datetime import date
from pathlib import Path

from evipick_agent.core.agent import EviPickAgent
from evipick_agent.core.conversation import (
    ConversationManager,
    SessionNotFoundError,
    SessionAccessDeniedError,
)
from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.runtime.chat_jobs import (
    ChatJobs,
    JobConflictError,
    JobCapacityError,
)
from evipick_agent.core.models import (
    Answer,
    Goal,
    Intent,
    AgentResponse,
)
from evipick_agent.price.history import PriceHistoryStore
from evipick_agent.price.monitor import PriceMonitorStore, check_active_monitors
from evipick_agent.tools import build_mock_registry
from evipick_agent.core.deterministic_verifier import Verifier


class MemorySessions:
    def __init__(self): self.records = {}
    def initialize(self): pass
    def save(self, record): self.records[record['session_id']] = copy.deepcopy(record)
    def load(self, sid): return copy.deepcopy(self.records.get(sid))
    def delete(self, sid): return self.records.pop(sid, None) is not None


class AcceptingProvider:
    provider_name, model = 'mock', 'test'
    def __init__(self, rewrite=None): self.rewrite = rewrite
    async def complete_json(self, *args, **kwargs):
        return {'verification_decision':'rewrite' if self.rewrite else 'accept','reason':'ok','issues':[], 'revised_answer':self.rewrite}


def products():
    evidence = EvidenceStore()
    evidence.add('search','commerce_search',{'items':[
        {'sku_id':'a','title':'Product A','current_price_cents':10000,'currency':'USD'},
        {'sku_id':'b','title':'Product B','current_price_cents':20000,'currency':'USD'}]})
    return evidence


class EvidenceRegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_product_price_swaps_are_rejected(self):
        verdict = Verifier().check(Answer('Product A: USD 200.00; Product B: USD 100.00'),products())
        self.assertEqual({issue.code for issue in verdict.issues}, {'PRODUCT_PRICE_MISMATCH'})

    def test_suffix_currency_and_thousands_are_checked(self):
        for answer in ['Product A: 999美元','Product A: 999 USD','Product A: USD 1,000.00','Product A: 999元']:
            with self.subTest(answer=answer): self.assertFalse(Verifier().check(Answer(answer),products()).passed)
        self.assertTrue(Verifier().check(Answer('Product A: 100美元; Product B: USD 200.00'),products()).passed)

    async def test_llm_acceptance_cannot_bypass_price_gate(self):
        agent = EviPickAgent(build_mock_registry(),llm_provider=AcceptingProvider())
        _, verdict, trace = await agent._verify_response(Goal('报价',Intent.PRICE_COMPARE),products(),Answer('Product A: USD 999.00'),'r','final')
        self.assertFalse(verdict.passed)
        self.assertEqual(trace['decision'],'reject')

    async def test_llm_rewrite_is_checked_again(self):
        agent = EviPickAgent(build_mock_registry(),llm_provider=AcceptingProvider('Product A: 999美元'))
        _, verdict, _ = await agent._verify_response(Goal('报价',Intent.PRICE_COMPARE),products(),Answer('Product A: USD 100.00'),'r','final')
        self.assertFalse(verdict.passed)

    def test_shipping_keeps_its_own_currency(self):
        e = products()
        e.add('quotes','commerce_offer_details',{'prices':{'a':{'currency':'USD','current_price_cents':10000,'shipping_cost_cents':1200,'shipping_currency':'CAD'}}})
        self.assertTrue(Verifier().check(Answer('Product A: USD 100.00，运费 CAD 12.00'),e).passed)
        self.assertFalse(Verifier().check(Answer('Product A: USD 100.00，运费 USD 12.00'),e).passed)


class PriceContextRegressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name)/'price.sqlite')
    def tearDown(self): self.temp.cleanup()

    def test_currencies_and_markets_are_never_aggregated(self):
        store = PriceHistoryStore(self.path)
        stamp = date.today().isoformat()+'T10:00:00+08:00'
        for currency, market, price in [('USD','EBAY_US',10000),('EUR','EBAY_DE',8000),('USD','EBAY_CA',9000)]:
            store.record_items([{'sku_id':'same','current_price_cents':price,'currency':currency}],stamp,'ebay_browse_api',marketplace_id=market)
        with self.assertRaisesRegex(ValueError,'multiple price contexts'): store.history('same')
        scoped = store.history('same',currency='USD',marketplace_id='EBAY_US')
        self.assertEqual(scoped['points'][0]['last_price_cents'],10000)
        self.assertEqual(scoped['points'][0]['sample_count'],1)
        self.assertEqual(scoped['currency'],'USD')
        self.assertEqual(store.summaries({'same':10000})['same']['history_quality'],'ambiguous_scope')

    def test_legacy_ebay_currency_is_unknown(self):
        with sqlite3.connect(self.path) as con:
            con.execute('CREATE TABLE price_snapshots (sku_id TEXT, observed_at TEXT,price_cents INTEGER,title TEXT,source TEXT,PRIMARY KEY(sku_id,observed_at))')
            con.execute('INSERT INTO price_snapshots VALUES (?,?,?,?,?)',('a',date.today().isoformat(),10000,'a','ebay_browse_api'))
        store = PriceHistoryStore(self.path)
        self.assertEqual(store.history('a')['currency'],'')
        self.assertEqual(store.history('a',currency='USD')['points'],[])

    def test_monitors_are_scoped_by_user_currency_and_market(self):
        store=PriceMonitorStore(self.path)
        tasks=[store.create('a','Item',5000,10000,currency=currency,platform='ebay',marketplace_id=market,user_id=user)
               for user,currency,market in [('alice','USD','EBAY_US'),('bob','USD','EBAY_US'),('alice','EUR','EBAY_DE')]]
        self.assertEqual(len({task['monitor_id'] for task in tasks}),3)
        self.assertEqual(len(store.list(user_id='alice')),2)
        self.assertIsNone(store.get(tasks[0]['monitor_id'],user_id='bob'))
        self.assertFalse(store.cancel(tasks[0]['monitor_id'],user_id='bob'))
        for value in [True,-1,1.5]:
            with self.assertRaises(ValueError): store.create('b','bad',value,10000)

    async def test_currency_changes_cannot_trigger_monitor(self):
        store=PriceMonitorStore(self.path)
        task=store.create('a','Item',5000,10000,currency='USD',platform='ebay',marketplace_id='EBAY_US',price_scope='listing_price_excludes_shipping_and_checkout_adjustments')
        async def search(**kwargs):
            return {'source':'ebay_browse_api','items':[{'sku_id':'a','current_price_cents':100,'currency':'EUR','marketplace_id':'EBAY_DE'}]}
        result=await check_active_monitors(store,search)
        self.assertEqual(result['triggered'],0)
        self.assertEqual(store.get(task['monitor_id'])['status'],'active')
        self.assertEqual(store.notifications(),[])

    def test_trigger_notifications_survive_restart_and_are_idempotent(self):
        store=PriceMonitorStore(self.path)
        task=store.create('a','Item',5000,10000,user_id='alice')
        store.record_check(task['monitor_id'],4900)
        store.record_check(task['monitor_id'],4800)
        restarted=PriceMonitorStore(self.path)
        events=restarted.notifications('alice')
        self.assertEqual(len(events),1)
        self.assertEqual(restarted.notifications('bob'),[])
        self.assertFalse(restarted.acknowledge(events[0]['notification_id'],'bob'))
        self.assertTrue(restarted.acknowledge(events[0]['notification_id'],'alice'))
        self.assertEqual(restarted.notifications('alice'),[])
        store.create('a','Item',5000,4900,user_id='alice')
        self.assertEqual(restarted.notifications('alice'),[])

    async def test_ebay_monitor_fetches_exact_listing_instead_of_keyword_search(self):
        from evipick_agent.tools.ebay_browse import (
            EbayBrowseConfig,
            EbayBrowseClient,
            EbayBrowseTools,
        )
        calls=[]
        def transport(method,url,headers,body,timeout):
            calls.append(url)
            if url.endswith('/oauth2/token'):
                return {'access_token':'fixture','expires_in':3600},{}
            return {'itemId':'v1|123|0','title':'Headphones','price':{'value':'49.00','currency':'USD'},
                    'itemWebUrl':'https://www.ebay.com/itm/123'},{}
        config=EbayBrowseConfig('fixture-id','fixture-secret',history_db_path=self.path)
        adapter=EbayBrowseTools(EbayBrowseClient(config,transport=transport),config)
        store=PriceMonitorStore(self.path)
        store.create('v1|123|0','Headphones',5000,10000,currency='USD',platform='ebay',marketplace_id='EBAY_US',price_scope='listing_price_excludes_shipping_and_checkout_adjustments')
        result=await check_active_monitors(store,adapter.search)
        self.assertEqual(result['triggered'],1)
        self.assertTrue(any('/item/v1%7C123%7C0' in url for url in calls))
        self.assertFalse(any('item_summary/search' in url for url in calls))

    def test_legacy_monitor_is_paused_instead_of_assuming_currency(self):
        with sqlite3.connect(self.path) as con:
            con.execute('CREATE TABLE price_monitors (monitor_id TEXT PRIMARY KEY,sku_id TEXT,title TEXT,material_url TEXT,target_price_cents INTEGER,current_price_cents INTEGER,status TEXT,created_at TEXT,updated_at TEXT,last_checked_at TEXT,triggered_at TEXT,last_error TEXT)')
            con.execute("INSERT INTO price_monitors VALUES ('old','a','old',NULL,50,100,'active','now','now',NULL,NULL,NULL)")
        task=PriceMonitorStore(self.path).get('old')
        self.assertEqual(task['status'],'cancelled')
        self.assertIn('unknown price context',task['last_error'])


class SessionDeletionRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_delete_during_turn_cannot_resurrect_persisted_session(self):
        repo=MemorySessions()
        agent=EviPickAgent(build_mock_registry())
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow(*args,**kwargs):
            entered.set(); await release.wait()
            return AgentResponse('r',Intent.OPEN_ENDED,'hello',True,[],{})
        agent.run=slow
        manager=ConversationManager(agent,repository=repo)
        session=manager.create_session()
        task=asyncio.create_task(manager.chat('hello',session.session_id))
        await entered.wait()
        self.assertTrue(manager.delete_session(session.session_id))
        release.set()
        with self.assertRaises(SessionNotFoundError): await task
        self.assertNotIn(session.session_id,repo.records)
        with self.assertRaises(SessionNotFoundError): manager.get_session(session.session_id)

    async def test_budget_change_preserves_product_and_replaces_old_constraint(self):
        with tempfile.TemporaryDirectory() as temp:
            manager=ConversationManager(EviPickAgent(build_mock_registry(monitor_db_path=temp+'/p.sqlite'),data_source='mock_ebay'))
            first=await manager.chat('预算1000，推荐降噪蓝牙耳机')
            await manager.chat('预算改成500元',first.session_id)
            context=manager.session_summary(first.session_id)['context']
            self.assertIn('耳机',context['category'])
            self.assertEqual(context['budget_max_cents'],50000)

    def test_followup_keeps_foreign_budget_currency(self):
        manager=ConversationManager(EviPickAgent(build_mock_registry()))
        session=manager.create_session()
        from evipick_agent.core.conversation import ConversationTurn
        session.turns=[ConversationTurn(1,'headphones','ok','product_recommend','now')]
        session.category=session.keyword='headphones'
        session.currency='USD'
        session.budget_max_cents=10050
        effective=manager._with_context('再看看',session)
        from evipick_agent.core.router import extract_currency, extract_budget
        self.assertEqual(extract_currency(effective),'USD')
        self.assertEqual(extract_budget(effective)[1],10050)

    def test_anonymous_session_cannot_be_claimed_by_authenticated_user(self):
        manager=ConversationManager(EviPickAgent(build_mock_registry()))
        session=manager.create_session()
        with self.assertRaises(SessionAccessDeniedError): manager.get_session(session.session_id,str(uuid.uuid4()))


class ChatJobsRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.repo=MemorySessions()
        self.manager=ConversationManager(EviPickAgent(build_mock_registry()),repository=self.repo)
        self.jobs=ChatJobs(self.manager,str(Path(self.temp.name)/'jobs.sqlite'),timeout_seconds=0.5)
    def tearDown(self): self.jobs.close(); self.temp.cleanup()
    def wait(self,job):
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            value=self.jobs.get(job['job_id'])
            if value['status'] in {'complete','failed'}: return value
            time.sleep(0.005)
        self.fail('job did not terminate')

    def test_repeated_submit_returns_one_job_and_one_turn(self):
        job=self.jobs.submit('你好',None,'request-0000000001')
        again=self.jobs.submit('你好',None,'request-0000000001')
        self.assertEqual(job['job_id'],again['job_id'])
        self.assertEqual(self.wait(job)['status'],'complete')
        self.assertEqual(len(self.manager.get_session(job['session_id']).turns),1)
        with self.assertRaises(JobConflictError): self.jobs.submit('different',None,'request-0000000001')

    def test_owner_is_required_for_read_and_request_ids_are_per_user(self):
        alice,bob=str(uuid.uuid4()),str(uuid.uuid4())
        a=self.jobs.submit('你好',None,'request-0000000002',alice)
        b=self.jobs.submit('你好',None,'request-0000000002',bob)
        self.assertNotEqual(a['job_id'],b['job_id'])
        self.assertIsNone(self.jobs.get(a['job_id'],bob))
        self.assertIsNone(self.jobs.get(a['job_id']))

    def test_deadline_stops_turn_and_allows_next_request(self):
        async def slow(*args,**kwargs): await asyncio.Event().wait()
        self.manager.agent.run=slow
        job=self.jobs.submit('wait',None,'request-0000000003')
        value=self.wait(job)
        self.assertEqual(value['error']['code'],'JOB_TIMEOUT')
        self.assertFalse(self.manager.get_session(job['session_id']).lock.locked())
        self.assertEqual(self.manager.get_session(job['session_id']).turns,[])

    def test_queue_is_bounded_and_concurrent_session_turn_is_rejected(self):
        entered, release=threading.Event(),threading.Event()
        async def slow(*args,**kwargs):
            entered.set()
            while not release.is_set(): await asyncio.sleep(0.005)
            return AgentResponse('r',Intent.OPEN_ENDED,'ok',True,[],{})
        self.manager.agent.run=slow
        try:
            job=self.jobs.submit('wait',None,'request-0000000004')
            self.assertTrue(entered.wait(1))
            with self.assertRaises(JobConflictError): self.jobs.submit('next',job['session_id'],'request-0000000005')
            self.jobs.capacity=1
            with self.assertRaises(JobCapacityError): self.jobs.submit('other',None,'request-0000000006')
        finally: release.set()
        self.wait(job)

    def test_deleted_session_revokes_completed_job_result(self):
        job=self.jobs.submit('你好',None,'request-0000000007')
        self.wait(job)
        self.manager.delete_session(job['session_id'])
        self.jobs.delete_session(job['session_id'])
        with self.assertRaises(SessionNotFoundError): self.jobs.get(job['job_id'])
        with self.assertRaises(SessionNotFoundError): self.jobs.submit('你好',None,'request-0000000007')

    def test_deadline_is_visible_while_cancelled_network_thread_finishes(self):
        release=threading.Event()
        async def external_io(*args,**kwargs):
            await asyncio.to_thread(release.wait)
        self.manager.agent.run=external_io
        try:
            job=self.jobs.submit('wait',None,'request-0000000009')
            value=self.wait(job)
            self.assertEqual(value['error']['code'],'JOB_TIMEOUT')
            self.assertFalse(release.is_set())
        finally:
            release.set()

    def test_restart_marks_inflight_jobs_ambiguous_instead_of_replaying(self):
        path=str(Path(self.temp.name)/'restart.sqlite')
        original=ChatJobs(self.manager,path)
        with original._connect() as connection:
            connection.execute("INSERT INTO chat_jobs VALUES ('job','', 'request-0000000008','fingerprint','session','running','researching','input',NULL,NULL,'now','now')")
        original.close()
        restarted=ChatJobs(self.manager,path)
        try:
            with restarted._connect() as connection:
                row=connection.execute("SELECT * FROM chat_jobs WHERE job_id='job'").fetchone()
            self.assertEqual(row['status'],'failed')
            self.assertEqual(row['error_code'],'JOB_INTERRUPTED')
            self.assertIsNone(row['message'])
        finally: restarted.close()
