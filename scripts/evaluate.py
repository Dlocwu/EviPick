"""Deterministic shopping regressions. No network, dotenv or real user data."""
import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evipick_agent.core.agent import EviPickAgent
from evipick_agent.core.conversation import ConversationManager
from evipick_agent.core.evidence import EvidenceStore
from evipick_agent.core.models import (
    AgentResponse,
    Answer,
    Goal,
    Intent,
)
from evipick_agent.persona.flow import PersonaFlow
from evipick_agent.persona.metrics import PersonaMetricsStore
from evipick_agent.core.relevance import filter_search_result
from evipick_agent.tools import build_mock_registry
from evipick_agent.core.deterministic_verifier import Verifier

_PERSONA_STUB_RECOMMENDATIONS = [
    {
        "rank": 1, "sku_id": "a", "title": "iPhone 15 256GB",
        "current_price_cents": 79999, "currency": "USD", "condition": "New",
        "brand": "Apple", "color": "Black",
        "aspects": {"Model": "iPhone 15", "Storage Capacity": "256GB"},
    },
    {
        "rank": 2, "sku_id": "b", "title": "iPhone 14 128GB",
        "current_price_cents": 52999, "currency": "USD", "condition": "New",
        "brand": "Apple", "color": "Midnight",
        "aspects": {"Model": "iPhone 14", "Storage Capacity": "128GB"},
    },
    {
        "rank": 3, "sku_id": "c", "title": "iPhone 13 128GB",
        "current_price_cents": 49999, "currency": "USD", "condition": "New",
        "brand": "Apple", "color": "Midnight",
        "aspects": {"Model": "iPhone 13", "Storage Capacity": "128GB"},
    },
]


class _PersonaStubRouter:
    def route(self, message):
        return SimpleNamespace(intent=Intent.PRODUCT_RECOMMEND)


class _PersonaStubAgent:
    data_source = "mock_ebay"

    def __init__(self, answer_source=None):
        self.router = _PersonaStubRouter()
        self.answer_source = answer_source
        self.calls = []

    async def run(self, message, conversation_context=None):
        self.calls.append(message)
        trace = {
            "recommendations": [dict(item) for item in _PERSONA_STUB_RECOMMENDATIONS],
            "goal": {"category": "手机"},
        }
        if self.answer_source:
            trace["llm"] = {"answer_source": self.answer_source}
        return AgentResponse(
            run_id="persona-eval",
            intent=Intent.PRODUCT_RECOMMEND,
            answer="原回答",
            verified=True,
            issues=[],
            trace=trace,
        )


async def evaluate(cases):
    results=[]
    persona_summary={}
    with tempfile.TemporaryDirectory(prefix='evipick-evaluation-') as temp:
        persona_metrics=PersonaMetricsStore(str(Path(temp)/'persona_metrics.sqlite3'))
        for case in cases:
            started=time.perf_counter()
            passed=False
            error=None
            tool_calls=0
            try:
                if case['kind']=='relevance':
                    goal=Goal(case['query'],Intent.PRODUCT_RECOMMEND,category=case['query'])
                    filtered=filter_search_result({'items':case['items']},goal)
                    assert [item['sku_id'] for item in filtered['items']]==case['expected_ids']
                elif case['kind']=='verification':
                    e=EvidenceStore()
                    e.add('search','commerce_search',{'items':[
                        {'sku_id':'a','title':'Product A','current_price_cents':10000,'currency':'USD'},
                        {'sku_id':'b','title':'Product B','current_price_cents':20000,'currency':'USD'}]})
                    assert Verifier().check(Answer(case['answer']),e).passed==case['accept']
                elif case['kind']=='failure':
                    registry=build_mock_registry(monitor_db_path=str(Path(temp)/(case['id']+'.sqlite')))
                    class SourceFailure(RuntimeError):
                        retryable=False
                    async def unavailable(**kwargs): raise SourceFailure('fixture source unavailable')
                    registry.get('commerce_search').handler=unavailable
                    response=await EviPickAgent(registry,data_source='mock_ebay').run(case['message'])
                    assert not response.verified and response.trace['execution_errors']
                    assert not response.trace['recommendations']
                    assert not any(marker in response.answer for marker in ('¥','USD','销量第一'))
                    tool_calls=len(response.trace.get('execution',{}).get('executed_steps',[]))
                elif case['kind']=='conversation':
                    agent=EviPickAgent(build_mock_registry(monitor_db_path=str(Path(temp)/(case['id']+'.sqlite'))),data_source='mock_ebay')
                    manager=ConversationManager(agent)
                    sid=None
                    for message in case['messages']:
                        response=await manager.chat(message,sid)
                        sid=response.session_id
                        assert response.response.verified
                        tool_calls+=len(response.response.trace.get('execution',{}).get('executed_steps',[]))
                    summary=manager.session_summary(sid)
                    assert bool(response.response.trace.get('tools'))==case['tools']
                    if 'budget' in case:
                        assert summary['context']['budget_max_cents']==case['budget']
                        for item in summary['context']['last_recommendations']:
                            price=item.get('current_price_cents')
                            assert price is None or price <= case['budget']
                    if 'category_contains' in case:
                        assert case['category_contains'] in summary['context']['category']
                elif case['kind']=='persona':
                    before_counts=persona_metrics.counts()
                    agent=_PersonaStubAgent(case.get('answer_source'))
                    flow=PersonaFlow(ConversationManager(agent), metrics=persona_metrics)
                    sid=None
                    result=None
                    for message in case['messages']:
                        result=await flow.chat(message, sid)
                        sid=result.session_id
                    if case.get('trust_score') is not None:
                        flow.rate_trust(sid, float(case['trust_score']))
                    expect=case.get('expect') or {}
                    trace=result.response.trace or {}
                    answer=result.response.answer
                    if 'stage' in expect:
                        assert trace.get('workflow_stage')==expect['stage'], trace.get('workflow_stage')
                    if 'agent_calls' in expect:
                        assert len(agent.calls)==expect['agent_calls'], len(agent.calls)
                    if 'persona_id' in expect:
                        persona_id=(trace.get('persona') or {}).get('persona_id')
                        assert persona_id==expect['persona_id'], persona_id
                    if expect.get('has_persona'):
                        assert (trace.get('persona') or {}).get('persona_id')
                    if 'last_agent_message' in expect:
                        assert agent.calls and agent.calls[-1]==expect['last_agent_message'], agent.calls
                    if 'max_recommendations' in expect:
                        recs=trace.get('recommendations') or []
                        assert 1<=len(recs)<=expect['max_recommendations'], len(recs)
                    for text in expect.get('answer_contains', []):
                        assert text in answer, text
                    if 'answer_equals' in expect:
                        assert answer==expect['answer_equals'], answer
                    after_counts=persona_metrics.counts()
                    for event_type, expected_count in (expect.get('metrics_counts') or {}).items():
                        delta=after_counts.get(event_type,0)-before_counts.get(event_type,0)
                        assert delta==expected_count, (event_type, delta, expected_count)
                    tool_calls=len(agent.calls)
                else:
                    raise ValueError('unknown evaluation kind')
                passed=True
            except Exception as exc:
                error=type(exc).__name__+': '+str(exc)
            results.append({'id':case['id'],'kind':case['kind'],'passed':passed,'error':error,
                            'latency_ms':round((time.perf_counter()-started)*1000,2),'tool_calls':tool_calls})
        persona_summary=persona_metrics.summary()
        persona_metrics.close()
    def rate(kind):
        selected=[row for row in results if row['kind']==kind]
        return round(sum(row['passed'] for row in selected)/len(selected),4) if selected else None
    times=sorted(row['latency_ms'] for row in results)
    return {'mode':'offline_mock_regression','cases':len(results),'passed':sum(row['passed'] for row in results),
            'metrics':{'relevance_accuracy':rate('relevance'),'fact_gate_accuracy':rate('verification'),'safe_failure_rate':rate('failure'),
                       'conversation_completion_rate':rate('conversation'),'persona_flow_pass_rate':rate('persona'),
                       'latency_p50_ms':statistics.median(times),
                       'latency_p95_ms':times[min(len(times)-1,int(len(times)*.95))],
                       'tool_calls':sum(row['tool_calls'] for row in results),'external_calls':0},
            'persona_metrics':persona_summary,
            'results':results}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    cases=json.loads((ROOT/'evaluations/shopping_cases.json').read_text(encoding='utf-8'))
    persona_cases=ROOT/'evaluations/persona_cases.json'
    if persona_cases.exists():
        cases+=json.loads(persona_cases.read_text(encoding='utf-8'))
    report=asyncio.run(evaluate(cases))
    rendered=json.dumps(report,ensure_ascii=False,indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(rendered+'\n', encoding='utf-8')
    print(rendered)
    return 0 if report['passed']==report['cases'] else 1

if __name__=='__main__':
    raise SystemExit(main())
